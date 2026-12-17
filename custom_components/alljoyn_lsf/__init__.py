"""AllJoyn Lighting Service Framework (LSF) lamps.

Home Assistant acts as the AllJoyn routing node the lamps connect to.
"""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import SIGNAL_NEW_LAMP
from .router import Lamp, Router

PLATFORMS = [Platform.LIGHT]

type AllJoynConfigEntry = ConfigEntry[Router]


async def async_setup_entry(hass: HomeAssistant, entry: AllJoynConfigEntry) -> bool:
    @callback
    def on_lamp(lamp: Lamp) -> None:
        async_dispatcher_send(hass, SIGNAL_NEW_LAMP, lamp)

    router = Router(on_lamp)
    try:
        await router.start()
    except OSError as err:
        await router.stop()
        raise ConfigEntryNotReady(f"Cannot listen on udp/9956 and tcp/9955: {err}") from err
    entry.runtime_data = router
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: AllJoynConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.stop()
    return unloaded
