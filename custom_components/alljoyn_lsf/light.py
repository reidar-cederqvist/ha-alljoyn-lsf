"""Light platform for AllJoyn LSF lamps."""
from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_TRANSITION,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AllJoynConfigEntry
from .const import DOMAIN, SIGNAL_NEW_LAMP
from .router import U32, Lamp, Router, lsf_to_kelvin


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AllJoynConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    router = entry.runtime_data
    known: set[str] = set()

    @callback
    def add_lamp(lamp: Lamp) -> None:
        if lamp.lamp_id in known:
            return
        known.add(lamp.lamp_id)
        async_add_entities([LsfLight(router, lamp)])

    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_NEW_LAMP, add_lamp))
    for lamp in router.lamps.values():
        add_lamp(lamp)


class LsfLight(LightEntity):
    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False

    def __init__(self, router: Router, lamp: Lamp) -> None:
        self._router = router
        self._lamp_id = lamp.lamp_id
        self._attr_unique_id = lamp.lamp_id
        details, about = lamp.details, lamp.about
        if details.get("VariableColorTemp"):
            mode = ColorMode.COLOR_TEMP
            self._attr_min_color_temp_kelvin = details.get("MinTemperature") or 2700
            self._attr_max_color_temp_kelvin = details.get("MaxTemperature") or 6500
        elif details.get("Dimmable"):
            mode = ColorMode.BRIGHTNESS
        else:
            mode = ColorMode.ONOFF
        self._attr_color_mode = mode
        self._attr_supported_color_modes = {mode}
        if mode is not ColorMode.ONOFF:
            self._attr_supported_features = LightEntityFeature.TRANSITION
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, lamp.lamp_id)},
            manufacturer=about.get("Manufacturer"),
            model=about.get("ModelNumber"),
            name=about.get("DeviceName") or "AllJoyn lamp",
            sw_version=about.get("SoftwareVersion"),
            hw_version=about.get("HardwareVersion"),
        )

    @property
    def _lamp(self) -> Lamp | None:
        return self._router.lamps.get(self._lamp_id)

    async def async_added_to_hass(self) -> None:
        lamp = self._lamp
        if lamp is not None:
            lamp.listeners.append(self.async_write_ha_state)
            self.async_on_remove(lambda: self._remove_listener())

    def _remove_listener(self) -> None:
        lamp = self._lamp
        if lamp is not None and self.async_write_ha_state in lamp.listeners:
            lamp.listeners.remove(self.async_write_ha_state)

    @property
    def available(self) -> bool:
        lamp = self._lamp
        return lamp is not None and lamp.available

    @property
    def is_on(self) -> bool | None:
        lamp = self._lamp
        return lamp.state.get("OnOff") if lamp else None

    @property
    def brightness(self) -> int | None:
        lamp = self._lamp
        if not lamp or "Brightness" not in lamp.state:
            return None
        return max(1, round(lamp.state["Brightness"] / U32 * 255))

    @property
    def color_temp_kelvin(self) -> int | None:
        lamp = self._lamp
        if not lamp or "ColorTemp" not in lamp.state:
            return None
        return lsf_to_kelvin(lamp.state["ColorTemp"])

    async def _transition(self, **kwargs: Any) -> None:
        lamp = self._lamp
        if lamp is None or not lamp.available:
            raise HomeAssistantError("Lamp is not connected")
        try:
            await lamp.transition(**kwargs)
        except (RuntimeError, TimeoutError, ConnectionError) as err:
            raise HomeAssistantError(f"Lamp did not accept the command: {err}") from err

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._transition(
            on=True,
            brightness=kwargs.get(ATTR_BRIGHTNESS),
            kelvin=kwargs.get(ATTR_COLOR_TEMP_KELVIN),
            duration_ms=int(kwargs.get(ATTR_TRANSITION, 0) * 1000),
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._transition(on=False, duration_ms=int(kwargs.get(ATTR_TRANSITION, 0) * 1000))
