"""Minimal AllJoyn/D-Bus wire marshalling (little-endian only for writing)."""
import struct

ALIGN = {'y': 1, 'b': 4, 'n': 2, 'q': 2, 'i': 4, 'u': 4, 'x': 8, 't': 8, 'd': 8,
         's': 4, 'o': 4, 'g': 1, 'a': 4, '(': 8, '{': 8, 'v': 1}
FMT = {'y': 'B', 'b': 'I', 'n': 'h', 'q': 'H', 'i': 'i', 'u': 'I', 'x': 'q', 't': 'Q', 'd': 'd'}
FIELD_SIG = {1: 'o', 2: 's', 3: 's', 4: 's', 5: 'u', 6: 's', 7: 's', 8: 'g', 9: 'u',
             16: 'u', 17: 'q', 18: 'u', 19: 'u'}
FIELD_NAME = {1: 'path', 2: 'iface', 3: 'member', 4: 'error', 5: 'reply_serial', 6: 'dest',
              7: 'sender', 8: 'sig', 16: 'timestamp', 17: 'ttl', 18: 'ctoken', 19: 'session'}
NAME_FIELD = {v: k for k, v in FIELD_NAME.items()}
CALL, REPLY, ERROR, SIGNAL = 1, 2, 3, 4


def end_of(sig, i):
    c = sig[i]
    if c == 'a':
        return end_of(sig, i + 1)
    if c in '({':
        depth, j = 1, i + 1
        while depth:
            if sig[j] in '({':
                depth += 1
            elif sig[j] in ')}':
                depth -= 1
            j += 1
        return j
    return i + 1


def split_sig(sig):
    out, i = [], 0
    while i < len(sig):
        j = end_of(sig, i)
        out.append(sig[i:j])
        i = j
    return out


class Variant:
    def __init__(self, sig, val):
        self.sig, self.val = sig, val

    def __repr__(self):
        return f"<{self.sig}>{self.val!r}"


class Reader:
    def __init__(self, buf, pos=0, en='<'):
        self.buf, self.pos, self.en = buf, pos, en

    def align(self, n):
        self.pos += (-self.pos) % n

    def read(self, t):
        c = t[0]
        self.align(ALIGN[c])
        if c in FMT:
            f = self.en + FMT[c]
            v = struct.unpack_from(f, self.buf, self.pos)[0]
            self.pos += struct.calcsize(f)
            return bool(v) if c == 'b' else v
        if c in 'so':
            n = struct.unpack_from(self.en + 'I', self.buf, self.pos)[0]
            self.pos += 4
            v = self.buf[self.pos:self.pos + n].decode('utf-8', 'replace')
            self.pos += n + 1
            return v
        if c == 'g':
            n = self.buf[self.pos]
            self.pos += 1
            v = self.buf[self.pos:self.pos + n].decode()
            self.pos += n + 1
            return v
        if c == 'a':
            n = struct.unpack_from(self.en + 'I', self.buf, self.pos)[0]
            self.pos += 4
            elem = t[1:]
            self.align(ALIGN[elem[0]])
            end = self.pos + n
            if elem == 'y':
                v = bytes(self.buf[self.pos:end])
                self.pos = end
                return v
            items = []
            while self.pos < end:
                items.append(self.read(elem))
            return dict(items) if elem[0] == '{' else items
        if c in '({':
            return tuple(self.read(x) for x in split_sig(t[1:-1]))
        if c == 'v':
            sig = self.read('g')
            return Variant(sig, self.read(sig))
        raise ValueError(t)


class Writer:
    def __init__(self):
        self.b = bytearray()

    def align(self, n):
        self.b += b'\0' * ((-len(self.b)) % n)

    def write(self, t, v):
        c = t[0]
        self.align(ALIGN[c])
        if c in FMT:
            self.b += struct.pack('<' + FMT[c], int(v) if c != 'd' else v)
        elif c in 'so':
            d = v.encode()
            self.b += struct.pack('<I', len(d)) + d + b'\0'
        elif c == 'g':
            d = v.encode()
            self.b += bytes([len(d)]) + d + b'\0'
        elif c == 'a':
            elem = t[1:]
            lenpos = len(self.b)
            self.b += b'\0\0\0\0'
            self.align(ALIGN[elem[0]])
            start = len(self.b)
            if elem == 'y':
                self.b += bytes(v)
            else:
                for item in (v.items() if isinstance(v, dict) else v):
                    self.write(elem, item)
            struct.pack_into('<I', self.b, lenpos, len(self.b) - start)
        elif c in '({':
            for x, item in zip(split_sig(t[1:-1]), v):
                self.write(x, item)
        elif c == 'v':
            self.write('g', v.sig)
            self.write(v.sig, v.val)
        else:
            raise ValueError(t)


class Msg:
    def __init__(self, mtype, flags=0, serial=0, body=(), **fields):
        self.type, self.flags, self.serial = mtype, flags, serial
        self.f = {k: v for k, v in fields.items() if v is not None}
        self.body = list(body)

    def __getattr__(self, k):
        if k in NAME_FIELD:
            return self.f.get(k)
        raise AttributeError(k)

    def __repr__(self):
        t = {1: 'CALL', 2: 'REPLY', 3: 'ERROR', 4: 'SIGNAL'}.get(self.type, self.type)
        return f"{t} flags={self.flags:#04x} serial={self.serial} {self.f} body={self.body!r}"

    def encode(self):
        sig = self.f.get('sig', '')
        bw = Writer()
        for t, a in zip(split_sig(sig), self.body):
            bw.write(t, a)
        w = Writer()
        w.b += b'l' + bytes([self.type, self.flags, 1]) + struct.pack('<II', len(bw.b), self.serial)
        fl = [(NAME_FIELD[k], Variant(FIELD_SIG[NAME_FIELD[k]], v)) for k, v in self.f.items()]
        fl.sort(key=lambda x: x[0])
        w.write('a(yv)', fl)
        w.align(8)
        return bytes(w.b + bw.b)


def msg_size(hdr16):
    en = '<' if hdr16[0:1] == b'l' else '>'
    blen, _, flen = struct.unpack_from(en + 'III', hdr16, 4)
    return 16 + flen + ((-flen) % 8) + blen


def decode(buf):
    en = '<' if buf[0:1] == b'l' else '>'
    r = Reader(buf, 12, en)
    fields = r.read('a(yv)')
    r.align(8)
    f = {FIELD_NAME.get(c, f"f{c}"): v.val for c, v in fields}
    m = Msg(buf[1], buf[2], struct.unpack_from(en + 'I', buf, 8)[0], **f)
    if buf[2] & 0x80:
        m.body = [('ENCRYPTED', bytes(buf[r.pos:]))]
        return m
    br = Reader(buf[r.pos:], 0, en)
    m.body = [br.read(t) for t in split_sig(f.get('sig', ''))]
    return m
