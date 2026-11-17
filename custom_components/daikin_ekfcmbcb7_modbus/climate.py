"""Climate entity for a Daikin fan coil."""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    SWING_OFF,
    SWING_ON,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, PRECISION_TENTHS, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import FanCoilConfigEntry
from .coordinator import FanCoilCoordinator
from .entity import FanCoilEntity
from .protocol import (
    FAN_VALUE,
    HOLD_FAN,
    HOLD_MODE,
    HOLD_POWER,
    HOLD_SETPOINT,
    HOLD_SWING,
    MODE_VALUE,
    SWING_OFF_VALUE,
    SWING_ON_VALUE,
    FanSpeed,
    UnitMode,
    encode_temperature,
)

PARALLEL_UPDATES = 1

_HVAC_TO_UNIT = {
    HVACMode.AUTO: UnitMode.AUTO,
    HVACMode.COOL: UnitMode.COOL,
    HVACMode.HEAT: UnitMode.HEAT,
    HVACMode.FAN_ONLY: UnitMode.FAN,
}
_UNIT_TO_HVAC = {unit: hvac for hvac, unit in _HVAC_TO_UNIT.items()}

_FAN_TO_UNIT = {
    FAN_AUTO: FanSpeed.AUTO,
    FAN_LOW: FanSpeed.LOW,
    FAN_MEDIUM: FanSpeed.MEDIUM,
    FAN_HIGH: FanSpeed.HIGH,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FanCoilConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a climate entity for every fan coil of this gateway."""
    for subentry_id, coordinator in entry.runtime_data.coordinators.items():
        async_add_entities([FanCoilClimate(coordinator)], config_subentry_id=subentry_id)


class FanCoilClimate(FanCoilEntity, ClimateEntity):
    """Thermostat for one fan coil."""

    _attr_name = None  # the entity is the device
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_precision = PRECISION_TENTHS
    _attr_target_temperature_step = 0.5
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.AUTO, HVACMode.COOL, HVACMode.HEAT, HVACMode.FAN_ONLY]
    _attr_fan_modes = list(_FAN_TO_UNIT)
    _attr_swing_modes = [SWING_OFF, SWING_ON]

    def __init__(self, coordinator: FanCoilCoordinator) -> None:
        """Initialize the climate entity."""
        super().__init__(coordinator, "climate")
        self._attr_min_temp = coordinator.min_temp
        self._attr_max_temp = coordinator.max_temp

    @property
    def supported_features(self) -> ClimateEntityFeature:
        """Swing is offered only if the unit reports a swing flap."""
        features = (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.FAN_MODE
            | ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
        )
        data = self.coordinator.data
        if data is not None and data.has_swing:
            features |= ClimateEntityFeature.SWING_MODE
        return features

    # ------------------------------------------------------------------ state

    @property
    def hvac_mode(self) -> HVACMode | None:
        """Return the current mode (off whenever the power bit is clear)."""
        data = self.coordinator.data
        if not data.power:
            return HVACMode.OFF
        return _UNIT_TO_HVAC.get(data.set_mode)

    @property
    def hvac_action(self) -> HVACAction | None:
        """Return what the unit is doing, derived from its valve outputs."""
        data = self.coordinator.data
        if not data.power:
            return HVACAction.OFF
        if data.cool_valve > 0:
            return HVACAction.COOLING
        if data.heat_valve > 0:
            return HVACAction.HEATING
        if data.actual_mode is UnitMode.FAN:
            return HVACAction.FAN
        return HVACAction.IDLE

    @property
    def current_temperature(self) -> float | None:
        """Return the room temperature (None on a sensor fault)."""
        return self.coordinator.data.room_temperature

    @property
    def target_temperature(self) -> float | None:
        """Return the active setpoint."""
        return self.coordinator.data.setpoint

    @property
    def fan_mode(self) -> str | None:
        """Return the fan speed."""
        fan = self.coordinator.data.fan
        return fan.value if fan is not None else None

    @property
    def swing_mode(self) -> str | None:
        """Return the swing state."""
        swing = self.coordinator.data.swing
        if swing is None:
            return None
        return SWING_ON if swing else SWING_OFF

    # ---------------------------------------------------------------- commands

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set the mode; any mode other than off also switches the unit on."""
        if hvac_mode == HVACMode.OFF:
            await self.coordinator.async_command([(HOLD_POWER, self.coordinator.power_word(False))], power=False)
            return
        unit_mode = _HVAC_TO_UNIT[hvac_mode]
        await self.coordinator.async_command(
            [(HOLD_MODE, MODE_VALUE[unit_mode]), (HOLD_POWER, self.coordinator.power_word(True))],
            set_mode=unit_mode,
            power=True,
        )

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the target temperature (and the mode, if one is passed along)."""
        if (hvac_mode := kwargs.get(ATTR_HVAC_MODE)) is not None:
            await self.async_set_hvac_mode(hvac_mode)
        if (temperature := kwargs.get(ATTR_TEMPERATURE)) is None:
            return
        temperature = round(float(temperature) * 2) / 2
        if not self._attr_min_temp <= temperature <= self._attr_max_temp:
            raise ServiceValidationError(
                f"Temperature {temperature} is outside {self._attr_min_temp}-{self._attr_max_temp}"
            )
        await self.coordinator.async_command(
            [(HOLD_SETPOINT, encode_temperature(temperature))], setpoint=temperature
        )

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set the fan speed."""
        speed = _FAN_TO_UNIT[fan_mode]
        await self.coordinator.async_command([(HOLD_FAN, FAN_VALUE[speed])], fan=speed)

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        """Switch the swing flap on or off."""
        on = swing_mode == SWING_ON
        await self.coordinator.async_command(
            [(HOLD_SWING, SWING_ON_VALUE if on else SWING_OFF_VALUE)], swing=on
        )

    async def async_turn_on(self) -> None:
        """Switch on and keep the unit's current mode."""
        await self.coordinator.async_command([(HOLD_POWER, self.coordinator.power_word(True))], power=True)

    async def async_turn_off(self) -> None:
        """Switch off."""
        await self.coordinator.async_command([(HOLD_POWER, self.coordinator.power_word(False))], power=False)
