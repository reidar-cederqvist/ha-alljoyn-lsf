"""Minimal AllJoyn routing node for thin-client Lighting Service Framework (LSF) lamps.

LSF lamps run the AllJoyn thin client: they broadcast a WHO-HAS for
"org.alljoyn.BusNode*" on udp/9956, connect to whoever answers, and then every
call to the lamp travels over that TCP connection. This module answers the
discovery, accepts the connection, plays the routing-node side of the bus
protocol and exposes each lamp as a `Lamp` object. No Home Assistant imports.
"""
from __future__ import annotations

import asyncio
import logging
import random
import socket
import struct
from collections.abc import Callable

from .wire import CALL, ERROR, REPLY, SIGNAL, Msg, Variant, decode, msg_size

_LOGGER = logging.getLogger(__name__)

NS_PORT = 9956
BUS_PORT = 9955
GUID = "686173732d616c6c6a6f796e2d6c7366"
DBUS = "org.freedesktop.DBus"
AJBUS = "org.alljoyn.Bus"
PROPS = "org.freedesktop.DBus.Properties"
LAMP_PATH = "/org/allseen/LSF/Lamp"
LSF = "org.allseen.LSF."
JOINER = ":hass.1"
U32 = 0xFFFFFFFF
# LSF scales colour temperature over 1000 K .. 20000 K
CT_MIN, CT_SPAN = 1000, 19000
CALL_TIMEOUT = 8
# A lamp that loses power just goes silent, so it is polled: it is marked
# unavailable at most POLL_INTERVAL + POLL_TIMEOUT seconds after it disappears.
POLL_INTERVAL = 10
POLL_TIMEOUT = 4


def kelvin_to_lsf(kelvin: float) -> int:
    return max(0, min(U32, round((kelvin - CT_MIN) / CT_SPAN * U32)))


def lsf_to_kelvin(value: int) -> int:
    return round(CT_MIN + value / U32 * CT_SPAN)


def _is_at(ip: str, port: int) -> bytes:
    name = b"org.alljoyn.BusNode.hass"
    ans = bytes([0x40 | 0x20 | 0x10 | 0x08, 1]) + struct.pack(">H", 0x0004)
    ans += socket.inet_aton(ip) + struct.pack(">H", port)
    ans += bytes([len(GUID)]) + GUID.encode() + bytes([len(name)]) + name
    return bytes([0x11, 0, 1, 120]) + ans


def _local_ip_for(peer_ip: str) -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((peer_ip, 9))
        return s.getsockname()[0]
    finally:
        s.close()


class _Discovery(asyncio.DatagramProtocol):
    def __init__(self, router: Router) -> None:
        self.router = router
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr) -> None:
        # NS v1 header, one question, WHO-HAS for the bus node prefix
        if len(data) < 6 or data[0] & 0x0F != 1 or not data[4] & 0x80:
            return
        if b"org.alljoyn.BusNode" not in data:
            return
        # A lamp that is searching has no router: any connection we still hold
        # from that address is stale (lamp was power-cycled), so drop it now.
        self.router.drop_stale(addr[0])
        try:
            reply = _is_at(self.router.advertise_ip or _local_ip_for(addr[0]), self.router.port)
        except OSError:
            return
        _LOGGER.debug("WHO-HAS from %s, answering", addr)
        self.transport.sendto(reply, addr)


class Lamp:
    """One connected lamp."""

    def __init__(self, router: Router, reader, writer, unique_name: str) -> None:
        self.router = router
        self._reader, self._writer = reader, writer
        self.name = unique_name
        self.ip = writer.get_extra_info("peername")[0]
        self._serial = 100
        self._pending: dict[int, asyncio.Future] = {}
        self.session_id = random.randint(1, 0x7FFFFFFF)
        self.about: dict = {}
        self.details: dict = {}
        self.state: dict = {}
        self.lamp_id: str | None = None
        self.available = False
        self._setting_up = False
        self.listeners: list[Callable[[], None]] = []

    # -- transport ---------------------------------------------------------
    def _send(self, m: Msg) -> int:
        self._serial += 1
        m.serial = self._serial
        _LOGGER.debug("%s -> %r", self.ip, m)
        self._writer.write(m.encode())
        return m.serial

    async def _recv(self) -> Msg | None:
        hdr = await self._reader.readexactly(16)
        raw = hdr + await self._reader.readexactly(msg_size(hdr) - 16)
        try:
            m = decode(raw)
        except Exception:  # noqa: BLE001 - malformed message, skip it
            _LOGGER.debug("undecodable message from %s: %s", self.ip, raw.hex())
            return None
        _LOGGER.debug("%s <- %r", self.ip, m)
        return m

    async def call(self, path, iface, member, sig="", body=(), sender=JOINER, session=True,
                   timeout=CALL_TIMEOUT) -> Msg:
        fut = asyncio.get_running_loop().create_future()
        serial = self._send(Msg(CALL, 0, body=body, path=path, iface=iface, member=member,
                                dest=self.name, sender=sender, sig=sig or None,
                                session=self.session_id if session else None))
        self._pending[serial] = fut
        try:
            async with asyncio.timeout(timeout):
                reply = await fut
        finally:
            self._pending.pop(serial, None)
        if reply.type == ERROR:
            raise RuntimeError(f"{member}: {reply.error}")
        return reply

    # -- routing-node side of the bus --------------------------------------
    def _reply(self, call: Msg, sender: str, sig: str = "", body=()) -> None:
        self._send(Msg(REPLY, 0, body=body, reply_serial=call.serial, dest=self.name,
                       sender=sender, sig=sig or None))

    def _route(self, m: Msg) -> None:
        if m.type in (REPLY, ERROR):
            fut = self._pending.get(m.reply_serial)
            if fut and not fut.done():
                fut.set_result(m)
            return
        if m.type == SIGNAL:
            if m.member == "Announce" and m.iface == "org.alljoyn.About":
                self.router.loop.create_task(self._on_announce(m))
            elif m.member == "LampStateChanged":
                self.router.loop.create_task(self.refresh())
            elif m.member == "ProbeReq":
                self._send(Msg(SIGNAL, 0, path="/", iface="org.alljoyn.Daemon", member="ProbeAck",
                               sender=AJBUS))
            return
        key = (m.iface, m.member)
        if key == (DBUS, "Hello"):
            self._reply(m, DBUS, "s", [self.name])
        elif key in ((DBUS, "RequestName"), (DBUS, "ReleaseName")):
            self._reply(m, DBUS, "u", [1])
        elif key in ((DBUS, "AddMatch"), (DBUS, "RemoveMatch")):
            self._reply(m, DBUS)
        elif key == (DBUS, "NameHasOwner"):
            self._reply(m, DBUS, "b", [False])
        elif key == (AJBUS, "BindSessionPort"):
            self._reply(m, AJBUS, "uq", [1, m.body[0]])
        elif key == (AJBUS, "SetLinkTimeout"):
            self._reply(m, AJBUS, "uu", [1, m.body[1]])
        elif m.iface == AJBUS:
            self._reply(m, AJBUS, "u", [1])
        elif not m.flags & 1:
            self._send(Msg(ERROR, 0, reply_serial=m.serial, dest=self.name, sender=AJBUS,
                           error="org.alljoyn.Bus.ErStatus"))

    async def _on_announce(self, m: Msg) -> None:
        if self.available or self._setting_up:
            return
        self._setting_up = True
        try:
            port = m.body[1]
            if not any(path == LAMP_PATH for path, _ in m.body[2]):
                _LOGGER.debug("%s is not an LSF lamp, ignoring", self.ip)
                return
            self.about = {k: v.val for k, v in m.body[3].items()}
            opts = {"traf": Variant("y", 1), "multi": Variant("b", False),
                    "prox": Variant("y", 255), "trans": Variant("q", 4)}
            r = await self.call("/org/alljoyn/Bus/Peer", "org.alljoyn.Bus.Peer.Session",
                                "AcceptSession", "qusa{sv}", [port, self.session_id, JOINER, opts],
                                sender=AJBUS, session=False)
            if not r.body or not r.body[0]:
                raise RuntimeError("lamp refused the session")
            self._send(Msg(SIGNAL, 0, body=[port, self.session_id, JOINER], path="/org/alljoyn/Bus",
                           iface=AJBUS, member="SessionJoined", dest=self.name, sender=AJBUS,
                           sig="qus"))
            try:
                r = await self.call("/About", "org.alljoyn.About", "GetAboutData", "s", ["en"])
                self.about = {k: v.val for k, v in r.body[0].items()}
            except (RuntimeError, TimeoutError):
                pass
            r = await self.call(LAMP_PATH, PROPS, "GetAll", "s", [LSF + "LampDetails"])
            self.details = {k: v.val for k, v in r.body[0].items()}
            self.lamp_id = self.details.get("LampID") or self.about.get("DeviceId") or self.ip
            await self.refresh(notify=False)
            self.available = True
            self.router.lamp_ready(self)
        except (RuntimeError, TimeoutError, OSError) as err:
            _LOGGER.warning("Setting up lamp at %s failed: %s", self.ip, err)
            self._writer.close()
        finally:
            self._setting_up = False

    # -- lamp API ----------------------------------------------------------
    async def refresh(self, notify: bool = True, timeout=CALL_TIMEOUT) -> None:
        r = await self.call(LAMP_PATH, PROPS, "GetAll", "s", [LSF + "LampState"], timeout=timeout)
        self.state = {k: v.val for k, v in r.body[0].items()}
        if notify:
            self._notify()

    async def transition(self, *, on: bool | None = None, brightness: int | None = None,
                         kelvin: int | None = None, duration_ms: int = 0) -> None:
        """brightness is 0..255."""
        new: dict[str, Variant] = {}
        if on is not None:
            new["OnOff"] = Variant("b", on)
        if brightness is not None:
            new["Brightness"] = Variant("u", round(brightness / 255 * U32))
        if kelvin is not None:
            new["ColorTemp"] = Variant("u", kelvin_to_lsf(kelvin))
        r = await self.call(LAMP_PATH, LSF + "LampState", "TransitionLampState", "ta{sv}u",
                            [0, new, duration_ms])
        if r.body and r.body[0] != 0:
            raise RuntimeError(f"lamp returned response code {r.body[0]}")
        for k, v in new.items():
            self.state[k] = v.val
        self._notify()

    def _notify(self) -> None:
        for cb in list(self.listeners):
            cb()

    # -- connection lifetime -----------------------------------------------
    async def run(self) -> None:
        poll = None
        try:
            # SASL: NUL byte, AUTH ANONYMOUS, INFORM_PROTO_VERSION n, BEGIN <guid>
            async with asyncio.timeout(15):
                while True:
                    line = (await self._reader.readline()).strip(b"\r\n\0").decode("ascii", "replace")
                    if not line:
                        raise ConnectionError("closed during SASL")
                    if line.startswith("AUTH"):
                        self._writer.write(f"OK {GUID}\r\n".encode())
                    elif line.startswith("INFORM_PROTO_VERSION"):
                        self._writer.write((line + "\r\n").encode())
                    elif line.startswith("BEGIN"):
                        break
            poll = self.router.loop.create_task(self._poll())
            while True:
                m = await self._recv()
                if m is not None:
                    self._route(m)
        except (asyncio.IncompleteReadError, ConnectionError, TimeoutError, OSError) as err:
            _LOGGER.debug("Connection to %s ended: %r", self.ip, err)
        finally:
            if poll:
                poll.cancel()
            self.available = False
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ConnectionError("lamp disconnected"))
            self._writer.close()
            self._notify()

    async def _poll(self) -> None:
        """Detect silently dead connections and pick up changes made elsewhere."""
        while True:
            await asyncio.sleep(POLL_INTERVAL)
            if not self.available:
                continue
            try:
                await self.refresh(timeout=POLL_TIMEOUT)
            except (RuntimeError, TimeoutError, ConnectionError):
                _LOGGER.debug("Poll of %s failed, dropping connection", self.ip)
                self._writer.close()
                return


class Router:
    def __init__(self, on_lamp: Callable[[Lamp], None], advertise_ip: str | None = None,
                 port: int = BUS_PORT) -> None:
        self.on_lamp = on_lamp
        self.advertise_ip = advertise_ip
        self.port = port
        self.loop: asyncio.AbstractEventLoop | None = None
        self.lamps: dict[str, Lamp] = {}
        self.connections: dict[str, Lamp] = {}
        self._n = 1
        self._server: asyncio.Server | None = None
        self._udp: asyncio.DatagramTransport | None = None
        self._tasks: set[asyncio.Task] = set()

    async def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        self._server = await asyncio.start_server(self._accept, "0.0.0.0", self.port)
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.bind(("", NS_PORT))
        try:
            mreq = socket.inet_aton("224.0.0.113") + socket.inet_aton(self.advertise_ip or "0.0.0.0")
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        except OSError:
            _LOGGER.debug("Could not join the AllJoyn multicast group; broadcast discovery only")
        sock.setblocking(False)
        self._udp, _ = await self.loop.create_datagram_endpoint(lambda: _Discovery(self), sock=sock)

    async def stop(self) -> None:
        if self._udp:
            self._udp.close()
        if self._server:
            self._server.close()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _accept(self, reader, writer) -> None:
        self._n += 1
        lamp = Lamp(self, reader, writer, f":hass.{self._n}")
        task = asyncio.current_task()
        self._tasks.add(task)
        self.drop_stale(lamp.ip)
        self.connections[lamp.ip] = lamp
        _LOGGER.debug("Thin client connected from %s", lamp.ip)
        try:
            await lamp.run()
        finally:
            if self.connections.get(lamp.ip) is lamp:
                del self.connections[lamp.ip]
            self._tasks.discard(task)
            if lamp.lamp_id and self.lamps.get(lamp.lamp_id) is lamp:
                _LOGGER.info("Lamp %s (%s) disconnected", lamp.lamp_id, lamp.ip)

    def drop_stale(self, ip: str) -> None:
        old = self.connections.pop(ip, None)
        if old is not None:
            _LOGGER.debug("Dropping stale connection from %s", ip)
            old._writer.close()

    def lamp_ready(self, lamp: Lamp) -> None:
        old = self.lamps.get(lamp.lamp_id)
        if old is not None and old is not lamp:
            # same physical lamp reconnected: carry the entity listeners over
            lamp.listeners = old.listeners
            old.listeners = []
        self.lamps[lamp.lamp_id] = lamp
        _LOGGER.info("Lamp %s connected from %s", lamp.lamp_id, lamp.ip)
        self.on_lamp(lamp)
        lamp._notify()
