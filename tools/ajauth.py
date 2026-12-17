"""AllJoyn 14.06 peer authentication (ECDHE_PSK) and message encryption, client side.

Derived from core-ajtcl v14.06a: aj_peer.c, aj_keyexchange.c, aj_keyauthentication.c,
aj_msg.c, aj_crypto.c.
"""
import hashlib, hmac, os, struct
from cryptography.hazmat.primitives.ciphers.aead import AESCCM

SUITE_ECDHE_NULL, SUITE_ECDHE_PSK = 0x00400001, 0x00400002
AUTH_VERSION = 0x00020000  # auth v2, keygen v0 (HMAC-SHA256 PRF)

# NIST P-256
P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
G = (0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296,
     0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5)


def _add(p, q):
    if p is None:
        return q
    if q is None:
        return p
    if p[0] == q[0]:
        if (p[1] + q[1]) % P == 0:
            return None
        l = (3 * p[0] * p[0] - 3) * pow(2 * p[1], -1, P) % P
    else:
        l = (q[1] - p[1]) * pow(q[0] - p[0], -1, P) % P
    x = (l * l - p[0] - q[0]) % P
    return x, (l * (p[0] - x) - p[1]) % P


def _mul(k, p):
    r = None
    while k:
        if k & 1:
            r = _add(r, p)
        p = _add(p, p)
        k >>= 1
    return r


def _enc_big(v):
    """bigval_t: 9 uint32 words, least significant first, each word big-endian."""
    return b"".join(struct.pack(">I", (v >> (32 * i)) & 0xFFFFFFFF) for i in range(9))


def enc_point(pt):
    return _enc_big(pt[0]) + _enc_big(pt[1]) + b"\0\0\0\0"


def dec_point(b):
    w = struct.unpack(">19I", b)
    x = sum(w[i] << (32 * i) for i in range(9))
    y = sum(w[9 + i] << (32 * i) for i in range(9))
    if (y * y - (x * x * x - 3 * x + B)) % P:
        raise ValueError("peer public key not on curve")
    return x, y


def prf(secret, *inputs, n):
    out, digest = b"", None
    while len(out) < n:
        h = hmac.new(secret, digestmod=hashlib.sha256)
        if digest:
            h.update(digest)
        for i in inputs:
            h.update(i)
        digest = h.digest()
        out += digest
    return out[:n]


class Handshake:
    """Drives ExchangeGuids..ExchangeGroupKeys through a `call(member, sig, body, encrypted)` callback."""

    def __init__(self, my_guid, psk=b"000000", hint=b"<anonymous>", suite=SUITE_ECDHE_PSK):
        self.my_guid, self.psk, self.hint, self.suite = my_guid, psk, hint, suite
        self.session_key = None
        self.group_key = os.urandom(16)
        self.peer_group_key = None

    def run(self, call, Variant):
        r = call("ExchangeGuids", "su", [self.my_guid, AUTH_VERSION])
        peer_guid, ver = r.body
        if ver != AUTH_VERSION:
            raise RuntimeError(f"peer wants auth version {ver:#x}")
        r = call("ExchangeSuites", "au", [[self.suite]])
        if self.suite not in r.body[0]:
            raise RuntimeError(f"suite not accepted: {r.body}")

        h = hashlib.sha256()
        sb = struct.pack(">I", self.suite)
        priv = int.from_bytes(os.urandom(40), "big") % (N - 1) + 1
        mypub = b"\0" + enc_point(_mul(priv, G))
        h.update(sb)
        h.update(mypub)
        r = call("KeyExchange", "uv", [self.suite, Variant("ay", mypub)])
        if r.type != 2:
            raise RuntimeError(f"KeyExchange failed: {r}")
        peerpub = r.body[1].val
        h.update(sb)
        h.update(peerpub)
        secret = enc_point(_mul(priv, dec_point(peerpub[1:])))
        master = prf(secret, b"master secret", n=48)

        if self.suite == SUITE_ECDHE_PSK:
            h.update(self.hint)
            h.update(self.psk)
            cv = prf(master, b"client finished", h.digest(), n=32)
            h.update(cv)
            r = call("KeyAuthentication", "v", [Variant("(ayay)", (self.hint, cv))])
            if r.type != 2:
                raise RuntimeError(f"KeyAuthentication rejected (wrong passcode?): {r}")
            sv = r.body[0].val[1]
        else:
            cv = prf(master, b"client finished", h.digest(), n=32)
            h.update(cv)
            r = call("KeyAuthentication", "v", [Variant("ay", cv)])
            if r.type != 2:
                raise RuntimeError(f"KeyAuthentication rejected: {r}")
            sv = r.body[0].val
        if sv != prf(master, b"server finished", h.digest(), n=32):
            raise RuntimeError("server verifier mismatch")

        nonce = os.urandom(28).hex().upper()
        r = call("GenSessionKey", "sss", [self.my_guid, peer_guid, nonce])
        if r.type != 2:
            raise RuntimeError(f"GenSessionKey failed: {r}")
        peer_nonce, verifier = r.body
        km = prf(master, b"session key", nonce.encode(), peer_nonce.encode(), n=28)
        if km[16:].hex().upper() != verifier.upper():
            raise RuntimeError("session key verifier mismatch")
        self.session_key = km[:16]
        r = call("ExchangeGroupKeys", "ay", [self.group_key], True)
        if r.type != 2:
            raise RuntimeError(f"ExchangeGroupKeys failed: {r}")
        self.peer_group_key = r.body[0]
        return self


def _hdr_len(raw):
    flen = struct.unpack_from("<I", raw, 12)[0]
    return 16 + flen + ((-flen) % 8)


def _nonce(role, serial):
    return bytes([role]) + struct.pack(">I", serial) + b"\0" * 6


def encrypt(key, raw, role=1):
    """raw = plain little-endian message with the ENCRYPTED flag set. Returns wire bytes."""
    hl = _hdr_len(raw)
    blen, serial = struct.unpack_from("<II", raw, 4)
    hdr = bytearray(raw[:hl])
    struct.pack_into("<I", hdr, 4, blen + 8)
    return bytes(hdr) + AESCCM(key, tag_length=8).encrypt(_nonce(role, serial), raw[hl:], bytes(hdr))


def decrypt(key, raw, role=2):
    """Returns the plain message (body length fixed up, ENCRYPTED flag cleared)."""
    hl = _hdr_len(raw)
    blen, serial = struct.unpack_from("<II", raw, 4)
    body = AESCCM(key, tag_length=8).decrypt(_nonce(role, serial), raw[hl:], raw[:hl])
    hdr = bytearray(raw[:hl])
    struct.pack_into("<I", hdr, 4, blen - 8)
    hdr[2] &= ~0x80
    return bytes(hdr) + body
