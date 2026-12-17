"""Standalone check of the integration's router module against a real lamp (no Home Assistant needed).

Usage: python3 tools/test_router.py [seconds to wait for a lamp]
Changes brightness and colour temperature, toggles the lamp, then restores roughly 15 % / 3500 K.
"""
import asyncio, logging, pathlib, sys, types
# load the package without its Home Assistant dependent __init__
_pkg = types.ModuleType("alljoyn_lsf")
_pkg.__path__ = [str(pathlib.Path(__file__).resolve().parent.parent / "custom_components" / "alljoyn_lsf")]
sys.modules["alljoyn_lsf"] = _pkg
from alljoyn_lsf.router import Router, lsf_to_kelvin

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("alljoyn_lsf.router").setLevel(logging.INFO)

async def main():
    got = asyncio.Event()
    lamps = []
    r = Router(lambda l: (lamps.append(l), got.set()))
    await r.start()
    try:
        await asyncio.wait_for(got.wait(), float(sys.argv[1]) if len(sys.argv) > 1 else 300)
        l = lamps[0]
        print("ABOUT", {k: l.about.get(k) for k in ("Manufacturer", "ModelNumber", "SoftwareVersion", "DeviceName")})
        print("DETAILS", {k: l.details.get(k) for k in ("Dimmable", "Color", "VariableColorTemp", "MinTemperature", "MaxTemperature", "LampID")})
        print("STATE", l.state, "kelvin", lsf_to_kelvin(l.state["ColorTemp"]))
        l.listeners.append(lambda: print("  notify:", l.available, l.state))
        await l.transition(brightness=40, kelvin=2700, duration_ms=300)
        await asyncio.sleep(1.5)
        await l.refresh()
        await l.transition(on=False); await asyncio.sleep(1.5)
        await l.transition(on=True, brightness=38, kelvin=3500); await asyncio.sleep(1.5)
        await l.refresh()
        print("FINAL", l.state, "kelvin", lsf_to_kelvin(l.state["ColorTemp"]))
    finally:
        await r.stop()

asyncio.run(main())
