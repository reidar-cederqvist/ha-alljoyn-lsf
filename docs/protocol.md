# Protocol notes

Worked out against a LIFX "LCM Bulb (TWDM)" running the AllJoyn thin client
14.06.00a, with the `core-ajtcl` source (tag `v14.06a`) as reference. Message
framing and marshalling are D-Bus, little-endian in practice.

## 1. Discovery (legacy name service v1)

The lamp sends a UDP datagram to port 9956 (broadcast and multicast
224.0.0.113). It does not use mDNS.

```
11 01 00 00            version (msg v1 | ns v1), 1 question, 0 answers, timer
80 01 14 "org.alljoyn.BusNode*"    WHO-HAS, 1 name, length-prefixed
```

Answer with an IS-AT, unicast to the datagram's source address and port:

```
11 00 01 78            0 questions, 1 answer, timer 120
78 01                  IS-AT | GUID | complete | reliable-IPv4, 1 name
00 04                  transport mask (TCP)
<4 bytes IPv4> <2 bytes port, big-endian>
20 <32 hex chars GUID>
<len> "org.alljoyn.BusNode.<anything>"
```

After a dropped connection the lamp may wait from seconds to several minutes
before searching again; the delay grows with repeated failures and resets on
power-up.

## 2. Connection setup

The lamp connects over TCP and sends, as text lines:

```
\0AUTH ANONYMOUS          ->  OK <32 hex GUID>
INFORM_PROTO_VERSION 10   ->  INFORM_PROTO_VERSION 10
BEGIN <guid>
```

Then D-Bus messages. The routing node must answer:

| Call from lamp | Reply |
| --- | --- |
| `org.freedesktop.DBus.Hello` | `s` unique name, **at most 14 characters** |
| `org.freedesktop.DBus.AddMatch` | empty |
| `org.alljoyn.Bus.BindSessionPort(q, a{sv})` | `uq` (1, port) |
| other `org.alljoyn.Bus` calls | `u` 1 |

The lamp then emits the sessionless signal `org.alljoyn.About.Announce`
(`qqa(oas)a{sv}`) listing its objects and the session port (42 for LSF).

Header flags: `0x01` no reply expected, `0x02` auto start (the thin client
sets it on everything), `0x10` sessionless, `0x40` compressed, **`0x80`
encrypted**. AllJoyn-specific header fields: 16 timestamp, 17 TTL, 19 session
id.

## 3. Session

The routing node creates the session itself:

1. Method call to the lamp, sender `org.alljoyn.Bus`, path
   `/org/alljoyn/Bus/Peer`, interface `org.alljoyn.Bus.Peer.Session`, member
   `AcceptSession`, signature `qusa{sv}`: port, a session id of your choice,
   the joiner's unique name (any made-up name), options
   `{traf: y 1, multi: b false, prox: y 255, trans: q 4}`. Reply `b` true.
2. Signal `org.alljoyn.Bus.SessionJoined` (`qus`).
3. Calls to the lamp use the joiner name as sender and carry the session id
   header field. Replies come back addressed to the joiner name.

## 4. Lighting Service Framework

Object `/org/allseen/LSF/Lamp`, no authentication.

- `org.allseen.LSF.LampState`: properties `OnOff` (b), `Brightness`, `Hue`,
  `Saturation`, `ColorTemp` (u, all scaled 0..0xFFFFFFFF).
  `TransitionLampState(t timestamp, a{sv} newState, u periodMs) -> u`, where
  0 means OK. Signal `LampStateChanged(s lampId)`.
- Colour temperature is scaled linearly over 1000 K .. 20000 K.
- `org.allseen.LSF.LampDetails`: `Dimmable`, `Color`, `VariableColorTemp`,
  `MinTemperature`, `MaxTemperature`, `LampID`, …
- `org.allseen.LSF.LampParameters`: `Energy_Usage_Milliwatts`,
  `Brightness_Lumens`.

Read with `org.freedesktop.DBus.Properties.GetAll(s)`.

## 5. Secured interfaces: login

`/Onboarding` (`org.alljoyn.Onboarding`) and `/Config` (`org.alljoyn.Config`)
reject unencrypted calls. Login runs over
`org.alljoyn.Bus.Peer.Authentication` on `/org/alljoyn/Bus/Peer`, no session
needed:

1. `ExchangeGuids(s guid, u 0x00020000) -> (s, u)`. Version 0x0002_0000 selects
   the HMAC-SHA256 PRF.
2. `ExchangeSuites(au) -> au`. The lamp offers only ECDHE_PSK `0x00400002`
   (NULL is `0x00400001`, ECDSA `0x00400004`).
3. `KeyExchange(u suite, v "ay") -> (u, v)`. The byte array is `00` (curve
   NIST P-256) followed by the public key as 19 32-bit words, each
   big-endian: x as 9 words least-significant first, y likewise, then an
   "infinity" word of 0. The shared secret is the full ECDH point in the same
   76-byte encoding. `master = PRF(secret, "master secret")`, 48 bytes.
4. `KeyAuthentication(v "(ayay)") -> v`: (hint, verifier). Running SHA-256
   over: suite (4 bytes big-endian), client key bytes, suite again, server key
   bytes, hint, PSK. `verifier = PRF(master, "client finished", digest)`, 32
   bytes; add it to the hash, then the server's verifier is
   `PRF(master, "server finished", digest)`. Hint used: `<anonymous>`.
   Default PSK: the ASCII bytes `000000`.
5. `GenSessionKey(s myGuid, s peerGuid, s nonceHex) -> (s peerNonce, s
   verifierHex)`. `PRF(master, "session key", nonce, peerNonce)` gives 16
   bytes of AES key followed by 12 bytes of verifier.
6. `ExchangeGroupKeys(ay) -> ay`, the first encrypted message.

`PRF(secret, inputs…)`: repeat `HMAC-SHA256(secret, previous digest ‖
inputs)` and concatenate the digests until enough bytes.

Encryption is AES-128-CCM with an 8-byte tag appended to the body. Nonce:
one role byte (1 for messages from the initiator, 2 from the responder), the
message serial big-endian, then six zero bytes. Associated data: the whole
header, with the body-length field already including the tag.

## 6. Onboarding

After login, on `/Onboarding`:

- `GetScanInfo() -> (q age, a(sn))`: networks the lamp sees, with auth type.
- `ConfigureWiFi(s ssid, s passphraseAsHex, n authType) -> n`. Auth type 5 is
  WPA2-CCMP.
- `Connect()`: no reply; the lamp drops its access point and joins.
- `Offboard()` forgets the network.

After `Connect()` moved the tested lamp between networks without a restart,
`TransitionLampState` still returned 0 and the properties showed the new
values, but the light itself did not change until the lamp was power-cycled.

Wifi credentials and brightness survive a power cycle on the tested lamp;
colour temperature does not appear to.
