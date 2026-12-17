#!/usr/bin/env python3
"""Give an AllJoyn LSF lamp new wifi credentials.

Run this on a computer that is on the same network as the lamp:

  * lamp in setup mode: join its own access point (AJ_...) with a laptop, or
  * lamp still on the old wifi: any computer on that network. Disable the
    Home Assistant integration first, the lamp only talks to one routing node.

Then:  python3 tools/onboard.py            (asks for network name and passphrase)
       python3 tools/onboard.py --dry-run  (log in and list networks, change nothing)

The computer's firewall must allow incoming udp/9956 and tcp/9955.
Needs the `cryptography` package.
"""
import argparse
import getpass
import socket
import struct
import sys
import time

import ajauth
from ajwire import CALL, ERROR, REPLY, SIGNAL, Msg, Variant, decode, msg_size

GUID = "6f6e626f6172642d616c6c6a6f796e21"
DBUS, AJBUS = "org.freedesktop.DBus", "org.alljoyn.Bus"
LAMP, ME = ":onb.2", ":onb.3"
PEER_PATH = "/org/alljoyn/Bus/Peer"
PEER_AUTH = "org.alljoyn.Bus.Peer.Authentication"
ONB = "org.alljoyn.Onboarding"
AUTH_NAMES = {0: "open", 1: "WEP", 2: "WPA-TKIP", 3: "WPA-CCMP", 4: "WPA2-TKIP", 5: "WPA2-CCMP", 6: "WPS"}


def is_at(ip):
    name = b"org.alljoyn.BusNode.onboard"
    ans = bytes([0x78, 1]) + struct.pack(">H", 4) + socket.inet_aton(ip) + struct.pack(">H", 9955)
    ans += bytes([len(GUID)]) + GUID.encode() + bytes([len(name)]) + name
    return bytes([0x11, 0, 1, 120]) + ans


def local_ip_for(peer):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((peer, 9))
        return s.getsockname()[0]
    finally:
        s.close()


def wait_for_lamp(timeout):
    """Answer the lamp's routing-node search and return its TCP connection."""
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    udp.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    udp.bind(("", 9956))
    udp.settimeout(0.5)
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("", 9955))
    srv.listen(1)
    srv.settimeout(0.5)
    end = time.time() + timeout
    print(f"Waiting up to {timeout:.0f} s for a lamp to search for a routing node ...")
    try:
        while time.time() < end:
            try:
                data, addr = udp.recvfrom(2048)
                if len(data) > 5 and data[4] & 0x80 and b"org.alljoyn.BusNode" in data:
                    udp.sendto(is_at(local_ip_for(addr[0])), addr)
            except socket.timeout:
                pass
            try:
                conn, peer = srv.accept()
                print(f"Lamp connected from {peer[0]}")
                return conn
            except socket.timeout:
                pass
    finally:
        udp.close()
        srv.close()
    sys.exit("No lamp connected. Is it powered, on this network, and is the firewall open?")


class Bus:
    def __init__(self, conn):
        self.c, self.buf, self.serial, self.key = conn, b"", 100, None
        conn.settimeout(15)

    def _need(self, n):
        while len(self.buf) < n:
            d = self.c.recv(4096)
            if not d:
                raise ConnectionError("lamp closed the connection")
            self.buf += d

    def sasl(self):
        while True:
            while b"\n" not in self.buf:
                self._need(len(self.buf) + 1)
            line, self.buf = self.buf.split(b"\n", 1)
            line = line.strip(b"\r\0").decode()
            if line.startswith("AUTH"):
                self.c.sendall(f"OK {GUID}\r\n".encode())
            elif line.startswith("INFORM_PROTO_VERSION"):
                self.c.sendall((line + "\r\n").encode())
            elif line.startswith("BEGIN"):
                return

    def recv(self):
        self._need(16)
        n = msg_size(self.buf[:16])
        self._need(n)
        raw, self.buf = self.buf[:n], self.buf[n:]
        if raw[2] & 0x80 and self.key:
            raw = ajauth.decrypt(self.key, raw)
        return decode(raw)

    def send(self, m):
        self.serial += 1
        m.serial = self.serial
        raw = m.encode()
        if m.flags & 0x80:
            raw = ajauth.encrypt(self.key, raw)
        self.c.sendall(raw)
        return m.serial

    def route(self, m):
        """Answer what the lamp asks of its routing node. Returns Announce messages."""
        if m.type == SIGNAL:
            return m if m.member == "Announce" else None
        if m.type != CALL:
            return None

        def reply(sender, sig="", body=()):
            self.send(Msg(REPLY, 0, body=body, reply_serial=m.serial, dest=LAMP, sender=sender,
                          sig=sig or None))
        key = (m.iface, m.member)
        if key == (DBUS, "Hello"):
            reply(DBUS, "s", [LAMP])
        elif key in ((DBUS, "AddMatch"), (DBUS, "RemoveMatch")):
            reply(DBUS)
        elif key == (DBUS, "NameHasOwner"):
            reply(DBUS, "b", [False])
        elif m.iface == DBUS:
            reply(DBUS, "u", [1])
        elif key == (AJBUS, "BindSessionPort"):
            reply(AJBUS, "uq", [1, m.body[0]])
        elif key == (AJBUS, "SetLinkTimeout"):
            reply(AJBUS, "uu", [1, m.body[1]])
        elif m.iface == AJBUS:
            reply(AJBUS, "u", [1])
        elif not m.flags & 1:
            self.send(Msg(ERROR, 0, reply_serial=m.serial, dest=LAMP, sender=AJBUS,
                          error="org.alljoyn.Bus.ErStatus"))
        return None

    def call(self, path, iface, member, sig="", body=(), enc=False, noreply=False):
        want = self.send(Msg(CALL, (0x80 if enc else 0) | (1 if noreply else 0), body=body, path=path,
                             iface=iface, member=member, dest=LAMP, sender=ME, sig=sig or None))
        if noreply:
            return None
        while True:
            m = self.recv()
            if m.type in (REPLY, ERROR) and m.reply_serial == want:
                return m
            self.route(m)


def main():
    ap = argparse.ArgumentParser(description="Give an AllJoyn LSF lamp new wifi credentials.")
    ap.add_argument("--ssid", help="network name (asked for if omitted)")
    ap.add_argument("--passcode", default="000000", help="lamp passcode (default 000000)")
    ap.add_argument("--auth", type=int, help="AllJoyn auth type; default: what the lamp's scan reports, else 5 (WPA2-CCMP)")
    ap.add_argument("--timeout", type=float, default=300, help="seconds to wait for the lamp (default 300)")
    ap.add_argument("--dry-run", action="store_true", help="log in and list networks only")
    args = ap.parse_args()

    bus = Bus(wait_for_lamp(args.timeout))
    bus.sasl()
    while True:
        m = bus.recv()
        announce = bus.route(m)
        if announce is not None:
            about = {k: v.val for k, v in announce.body[3].items()}
            print(f"Lamp: {about.get('Manufacturer')} {about.get('ModelNumber')} ({about.get('DeviceName')})")
            break

    hs = ajauth.Handshake(GUID, psk=args.passcode.encode())

    def auth_call(member, sig, body, enc=False):
        if enc:
            bus.key = hs.session_key
        return bus.call(PEER_PATH, PEER_AUTH, member, sig, body, enc=enc)
    try:
        hs.run(auth_call, Variant)
    except RuntimeError as err:
        sys.exit(f"Login failed: {err}")
    print("Logged in.")

    seen = {}
    r = bus.call("/Onboarding", ONB, "GetScanInfo", enc=True)
    if r.type == REPLY:
        for ssid, auth in r.body[1]:
            if ssid:
                seen[ssid] = auth
        print("Networks the lamp sees:")
        for ssid, auth in seen.items():
            print(f"  {ssid!r}  ({AUTH_NAMES.get(auth, auth)})")
    if args.dry_run:
        print("Dry run: nothing changed.")
        return

    ssid = args.ssid or input("Network name (SSID): ").strip()
    if ssid not in seen:
        print(f"Note: the lamp's scan does not list {ssid!r}; sending it anyway.")
    auth = args.auth if args.auth is not None else seen.get(ssid, 5)
    passphrase = "" if auth == 0 else getpass.getpass("Wifi passphrase (not shown): ")
    r = bus.call("/Onboarding", ONB, "ConfigureWiFi", "ssn", [ssid, passphrase.encode().hex(), auth], enc=True)
    if r.type != REPLY:
        sys.exit(f"The lamp rejected the settings: {r.error}")
    bus.call("/Onboarding", ONB, "Connect", enc=True, noreply=True)
    time.sleep(1)
    print(f"Sent. The lamp is now leaving this network to join {ssid!r}.")
    print("Once it has joined, switch the lamp off and on at the wall: on the tested lamp the light")
    print("stopped following commands after a network change until it was power-cycled.")
    print("If the passphrase was wrong it should reopen its own AJ_... access point after a while.")


if __name__ == "__main__":
    main()
