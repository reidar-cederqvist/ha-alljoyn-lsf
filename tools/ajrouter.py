"""Exploration tool: pose as an AllJoyn routing node for one thin-client LSF lamp.

Usage: python3 ajrouter.py <seconds> <action>...
Actions: info | state | on | off | bri=<0..1> | login[=<passcode>] | onbinfo | onboard

Two transports:
  * AJ_DIRECT=<this machine's LAN IP>: the lamp is on the same network.
  * default: the lamp is still in SoftAP mode and an Android phone joined to
    its access point relays over adb (set AJ_ADB_SERIAL if several devices):
    lamp --wifi--> phone:9955 --(nc + adb reverse)--> this script:9955,
    discovery answered through `nc -u` on the phone.

`onboard` reads the wifi SSID (line 1) and passphrase (line 2) from the file
named by AJ_WIFI_CONF (default ./wifi.conf) and must follow `login`.
"""
import socket, struct, subprocess, sys, threading, time
import ajauth
from ajwire import Msg, Variant, decode, msg_size, CALL, REPLY, ERROR, SIGNAL

import os
ADB = ["adb"] + (["-s", os.environ["AJ_ADB_SERIAL"]] if os.environ.get("AJ_ADB_SERIAL") else [])
DIRECT = os.environ.get("AJ_DIRECT")  # set to this machine's LAN IP to skip the phone relay
PHONE_IP = DIRECT or "172.16.0.2"
GUID = "0123456789abcdef0123456789abcdef"
ROUTER = ":R0uter01.1"
LAMP = ":R0uter01.2"
DURATION = float(sys.argv[1]) if len(sys.argv) > 1 else 60
T0 = time.time()
connected = threading.Event()


def log(*a):
    print(f"[{time.time() - T0:6.2f}]", *a, flush=True)


def is_at():
    name = b"org.alljoyn.BusNode.r" + GUID.encode()[:8]
    ans = bytes([0x40 | 0x20 | 0x10 | 0x08, 1]) + struct.pack(">H", 0x0004)
    ans += socket.inet_aton(PHONE_IP) + struct.pack(">H", 9955)
    ans += bytes([len(GUID)]) + GUID.encode() + bytes([len(name)]) + name
    return bytes([0x11, 0, 1, 120]) + ans


def discovery_direct():
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    u.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    u.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    u.bind(("", 9956))
    mreq = socket.inet_aton("224.0.0.113") + socket.inet_aton(DIRECT)
    u.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
    u.settimeout(1)
    seen = set()
    while time.time() - T0 < DURATION:
        try:
            d, a = u.recvfrom(2048)
        except socket.timeout:
            continue
        if b"org.alljoyn.BusNode" in d and len(d) > 4 and d[4] & 0x80 and not connected.is_set():
            log("NS rx", a, d)
            u.sendto(is_at(), a)
        elif a[0] not in seen:
            seen.add(a[0])
            log("NS other", a, d[:80])


def discovery_loop():
    if DIRECT:
        return discovery_direct()
    while not connected.is_set() and time.time() - T0 < DURATION:
        p = subprocess.Popen(ADB + ["shell", "-T", "nc -u -l -p 9956"], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            d = p.stdout.read1(2048)
            if d:
                log("NS rx", d)
                p.stdin.write(is_at())
                p.stdin.flush()
                log("NS tx IS-AT")
                time.sleep(1.5)
        finally:
            p.kill()
            subprocess.run(ADB + ["shell", "killall nc"], stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)


class Peer:
    def __init__(self, conn):
        self.c, self.buf, self.serial, self.key = conn, b"", 100, None

    def need(self, n):
        while len(self.buf) < n:
            d = self.c.recv(4096)
            if not d:
                raise EOFError
            self.buf += d

    def line(self):
        while b"\n" not in self.buf:
            self.need(len(self.buf) + 1)
        l, self.buf = self.buf.split(b"\n", 1)
        return l.strip(b"\r\0").decode()

    def recv(self):
        self.need(16)
        n = msg_size(self.buf[:16])
        self.need(n)
        raw, self.buf = self.buf[:n], self.buf[n:]
        try:
            if raw[2] & 0x80 and self.key:
                raw = ajauth.decrypt(self.key, raw)
            return decode(raw)
        except Exception as e:
            log("DECODE FAIL", e, raw.hex())
            return None

    def send(self, m):
        self.serial += 1
        m.serial = self.serial
        log("  ->", m if m.member != "ConfigureWiFi" else f"CALL ConfigureWiFi ssid={m.body[0]!r} (passphrase redacted)")
        raw = m.encode()
        if m.flags & 0x80:
            raw = ajauth.encrypt(self.key, raw)
        self.c.sendall(raw)

    def reply(self, call, sender, sig="", body=()):
        self.send(Msg(REPLY, 0, body=body, reply_serial=call.serial, dest=call.sender or LAMP,
                      sender=sender, sig=sig or None))


def handle(conn):
    p = Peer(conn)
    while True:
        l = p.line()
        log("SASL rx", repr(l))
        if l.startswith("AUTH"):
            conn.sendall(f"OK {GUID}\r\n".encode())
        elif l.startswith("INFORM_PROTO_VERSION"):
            conn.sendall((l + "\r\n").encode())
        elif l.startswith("BEGIN"):
            break
    while True:
        m = p.recv()
        if m is None:
            continue
        log("<-", m)
        route(p, m)
        if m.type == SIGNAL and m.member == "Announce":
            client(p, m.body[1])
            return


DB, AJ = "org.freedesktop.DBus", "org.alljoyn.Bus"
ME = ":R0uter01.3"
SID = 0x1234567
LAMP_PATH, LS = "/org/allseen/LSF/Lamp", "org.allseen.LSF.LampState"
PROPS = "org.freedesktop.DBus.Properties"


def route(p, m):
    if m.type != CALL:
        return
    k = (m.iface, m.member)
    if k == (DB, "Hello"):
        p.reply(m, DB, "s", [LAMP])
    elif k in ((DB, "RequestName"), (DB, "ReleaseName")):
        p.reply(m, DB, "u", [1])
    elif k in ((DB, "AddMatch"), (DB, "RemoveMatch")):
        p.reply(m, DB)
    elif k == (DB, "NameHasOwner"):
        p.reply(m, DB, "b", [False])
    elif k == (AJ, "BindSessionPort"):
        p.reply(m, AJ, "uq", [1, m.body[0]])
    elif k == (AJ, "SetLinkTimeout"):
        p.reply(m, AJ, "uu", [1, m.body[1]])
    elif m.iface == AJ:
        p.reply(m, AJ, "u", [1])
    elif not (m.flags & 1):
        p.send(Msg(ERROR, 0, reply_serial=m.serial, dest=m.sender or LAMP, sender=AJ,
                   error="org.alljoyn.Bus.ErStatus"))


def call(p, path, iface, member, sig="", body=(), sender=ME, session=SID, enc=False, noreply=False):
    p.send(Msg(CALL, (0x80 if enc else 0) | (1 if noreply else 0), body=body, path=path, iface=iface, member=member, dest=LAMP,
               sender=sender, sig=sig or None, session=session))
    want = p.serial
    if noreply:
        return None
    while True:
        m = p.recv()
        if m is None:
            continue
        log("<-", m)
        if m.type in (REPLY, ERROR) and m.reply_serial == want:
            return m
        route(p, m)


def client(p, port):
    opts = {"traf": Variant("y", 1), "multi": Variant("b", False), "prox": Variant("y", 255),
            "trans": Variant("q", 4)}
    r = call(p, "/org/alljoyn/Bus/Peer", "org.alljoyn.Bus.Peer.Session", "AcceptSession",
             "qusa{sv}", [port, SID, ME, opts], sender=AJ, session=None)
    p.send(Msg(SIGNAL, 0, body=[port, SID, ME], path="/org/alljoyn/Bus", iface=AJ,
               member="SessionJoined", dest=LAMP, sender=AJ, sig="qus"))
    for act in sys.argv[2:]:
        if act == "info":
            call(p, "/About", "org.alljoyn.About", "GetAboutData", "s", ["en"])
            call(p, LAMP_PATH, "org.freedesktop.DBus.Introspectable", "Introspect")
            for i in ("LampState", "LampDetails", "LampParameters", "LampService"):
                call(p, LAMP_PATH, PROPS, "GetAll", "s", ["org.allseen.LSF." + i])
        elif act == "state":
            call(p, LAMP_PATH, PROPS, "GetAll", "s", [LS])
        elif act.startswith("bri="):
            v = int(float(act[4:]) * 0xFFFFFFFF)
            call(p, LAMP_PATH, LS, "TransitionLampState", "ta{sv}u",
                 [0, {"Brightness": Variant("u", v)}, 500])
        elif act in ("on", "off"):
            call(p, LAMP_PATH, LS, "TransitionLampState", "ta{sv}u",
                 [0, {"OnOff": Variant("b", act == "on")}, 0])
        elif act.startswith("auth="):
            PA = "org.alljoyn.Bus.Peer.Authentication"
            call(p, "/org/alljoyn/Bus/Peer", PA, "ExchangeGuids", "su", [GUID, int(act[5:], 0)], session=None)
            call(p, "/org/alljoyn/Bus/Peer", PA, "ExchangeSuites", "au",
                 [[0x00400000, 0x00400001, 0x00400002]], session=None)
            call(p, "/org/alljoyn/Bus/Peer", "org.freedesktop.DBus.Introspectable", "Introspect", session=None)
        elif act == "mechs":
            PA = "org.alljoyn.Bus.Peer.Authentication"
            call(p, "/org/alljoyn/Bus/Peer", PA, "ExchangeGuids", "su", [GUID, 0x00020000], session=None)
            call(p, "/org/alljoyn/Bus/Peer", PROPS, "GetAll", "s", [PA], session=None)
            call(p, "/org/alljoyn/Bus/Peer", PA, "AuthChallenge", "s", ["AUTH ALLJOYN_BOGUS"], session=None)
        elif act.startswith("login"):
            PA = "org.alljoyn.Bus.Peer.Authentication"
            psk = act[6:].encode() if "=" in act else b"000000"
            hs = ajauth.Handshake(GUID, psk=psk)

            def acall(member, sig, body, enc=False):
                if enc:
                    p.key = hs.session_key
                return call(p, "/org/alljoyn/Bus/Peer", PA, member, sig, body, session=None, enc=enc)
            hs.run(acall, Variant)
            log("LOGIN OK, session key established")
        elif act == "onboard":
            ssid, pw = open(os.environ.get("AJ_WIFI_CONF", "wifi.conf")).read().split("\n")[:2]
            r = call(p, "/Onboarding", "org.alljoyn.Onboarding", "ConfigureWiFi", "ssn",
                     [ssid, pw.encode().hex(), 5], enc=True)
            if r.type != REPLY:
                raise RuntimeError(f"ConfigureWiFi failed: {r}")
            call(p, "/Onboarding", "org.alljoyn.Onboarding", "Connect", enc=True, noreply=True)
            log("ONBOARD: Connect sent, lamp should now leave its own AP and join", repr(ssid))
        elif act == "onbinfo":
            call(p, "/Onboarding", PROPS, "GetAll", "s", ["org.alljoyn.Onboarding"], enc=True)
            call(p, "/Onboarding", "org.alljoyn.Onboarding", "GetScanInfo", enc=True)
            call(p, "/Config", "org.alljoyn.Config", "GetConfigurations", "s", ["en"], enc=True)
        elif act == "onb":
            call(p, "/Onboarding", "org.freedesktop.DBus.Introspectable", "Introspect")
            call(p, "/Onboarding", PROPS, "GetAll", "s", ["org.alljoyn.Onboarding"])
            call(p, "/Config", "org.freedesktop.DBus.Introspectable", "Introspect")
    end = time.time() + 3
    p.c.settimeout(3)
    while time.time() < end:
        m = p.recv()
        log("<-", m)
        route(p, m)


def main():
    relay = None
    if not DIRECT:
        subprocess.run(ADB + ["shell", "killall nc; input keyevent KEYCODE_WAKEUP"], stderr=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL)
        subprocess.run(ADB + ["reverse", "tcp:9954", "tcp:9955"], check=True, stdout=subprocess.DEVNULL)
        relay = subprocess.Popen(ADB + ["shell", "nc -L -p 9955 nc 127.0.0.1 9954"],
                                 stdin=subprocess.DEVNULL)
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((DIRECT or "127.0.0.1", 9955))
    srv.listen(1)
    srv.settimeout(1)
    threading.Thread(target=discovery_loop, daemon=True).start()
    try:
        while time.time() - T0 < DURATION:
            try:
                conn, peer = srv.accept()
            except socket.timeout:
                continue
            log("TCP connected", peer)
            connected.set()
            conn.settimeout(max(1, DURATION - (time.time() - T0)))
            try:
                handle(conn)
            except (EOFError, socket.timeout, OSError) as e:
                log("TCP closed:", type(e).__name__, e)
            conn.close()
            break
    finally:
        if relay:
            relay.kill()
            subprocess.run(ADB + ["shell", "killall nc"], stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
            subprocess.run(ADB + ["reverse", "--remove", "tcp:9954"], stderr=subprocess.DEVNULL)


main()
