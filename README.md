# AllJoyn Lighting (LSF) for Home Assistant

Control AllJoyn *Lighting Service Framework* lamps from Home Assistant, years
after AllJoyn, the AllSeen Alliance and every vendor app for these lamps
disappeared.

Home Assistant itself acts as the AllJoyn **routing node** the lamps connect
to. No AllJoyn daemon, SDK or extra Python package is needed: the integration
speaks the wire protocol directly.

Tested with exactly one device: a LIFX "A19 - Tunable White D/M" bulb
(`LCM Bulb (TWDM)`, firmware 0.18, AllJoyn thin client 14.06.00a). Other LSF
lamps of that era should behave the same, but nobody has tried.

## What you get

A `light` entity per lamp with on/off, brightness, colour temperature (where
the lamp supports it) and transitions. Lamps are discovered automatically and
go *unavailable* within about 15 seconds of losing power.

## How it works

LSF lamps run the AllJoyn *thin client*. They never listen for commands.
Instead a lamp broadcasts a search for a routing node (`WHO-HAS
org.alljoyn.BusNode*` on UDP 9956), connects to whoever answers (TCP 9955) and
is then controlled over that connection. The integration answers the search,
accepts the connection, plays the routing-node side of the bus and calls the
lamp's `org.allseen.LSF.LampState` interface.

Consequences:

- Home Assistant must be on the same layer-2 network as the lamps (broadcast
  must reach it). In Docker that means host networking.
- UDP 9956 and TCP 9955 must be open on the Home Assistant host.
- A lamp talks to one routing node at a time. Do not run a second one (or the
  tools in this repository) on the same network.
- After Home Assistant restarts, a lamp can take from seconds to a few minutes
  to search again and reconnect.

## Install

Copy `custom_components/alljoyn_lsf` into the `custom_components` folder of
your Home Assistant configuration, restart, then add **AllJoyn Lighting
(LSF)** under *Settings → Devices & services*. With HACS, add this repository
as a custom repository of type "Integration" instead.

## Getting a lamp onto your wifi

A lamp that has never been set up (or has lost its network) opens its own
access point named `AJ_…`. The original onboarding apps are gone;
`tools/ajrouter.py` can do it instead. See [docs/protocol.md](docs/protocol.md)
for the details. In short, with an Android phone joined to the lamp's access
point and connected over adb:

```
printf '%s\n%s\n' 'MyNetwork' 'my wifi passphrase' > wifi.conf
python3 tools/ajrouter.py 300 login onboard
```

The tool needs the `cryptography` package and `adb`. The integration needs
neither.

## Security notes

- Light control on these lamps is unauthenticated by design: anything on the
  network that answers the lamp's search can control it.
- The secured interfaces (wifi setup, configuration, factory reset) are
  protected by a passcode that defaults to `000000`.
- The firmware is from 2014 and will never be updated. Consider a separate
  IoT network, as long as Home Assistant is on it too.

## Credits and trademarks

The login and encryption code in `tools/ajauth.py` follows the behaviour of
the AllJoyn thin client (`core-ajtcl`, tag `v14.06a`, ISC license). AllJoyn is
a trademark of its owner; this project is not affiliated with or endorsed by
the AllSeen Alliance, the Open Connectivity Foundation or LIFX.

## License

Apache License 2.0, see [LICENSE](LICENSE).
