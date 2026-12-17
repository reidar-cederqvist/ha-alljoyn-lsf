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

A lamp that has never been set up (or can no longer reach its network) opens
its own access point named `AJ_…`. The original onboarding apps are gone;
`tools/onboard.py` does the job instead:

1. Join the lamp's access point with a laptop (it has no internet, tell the
   laptop to stay connected anyway).
2. Allow incoming UDP 9956 and TCP 9955 in the laptop's firewall.
3. Run `python3 tools/onboard.py`. It waits for the lamp, logs in, lists the
   networks the lamp can see and asks for the network name and passphrase.

After the lamp has joined the new network, power-cycle it. On the tested lamp
the light stopped following commands after a network change (it accepted and
reported them, but did not apply them) until it was switched off and on.

The same script works from any computer on the lamp's current network, for
example to move a lamp to a new wifi before the old one goes away. Disable the
Home Assistant integration first, since the lamp only talks to one routing
node. `--dry-run` logs in and lists networks without changing anything.

The tools need the `cryptography` package. The integration does not.

`tools/ajrouter.py` is the lower-level exploration script (it can also relay
through an Android phone over adb); see [docs/protocol.md](docs/protocol.md)
for the protocol itself.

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
