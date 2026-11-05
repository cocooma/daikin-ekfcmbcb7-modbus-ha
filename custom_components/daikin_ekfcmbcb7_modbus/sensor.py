"""Sensors of a fan coil."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import FanCoilConfigEntry
from .coordinator import FanCoilCoordinator
from .entity import FanCoilEntity
from .protocol import FanCoilState, UnitMode

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class FanCoilSensorDescription(SensorEntityDescription):
    """Sensor description with a value getter and an optional capability check."""

    value_fn: Callable[[FanCoilState], str | int | float | None]
    supported_fn: Callable[[FanCoilState], bool] = lambda _state: True


SENSORS: tuple[FanCoilSensorDescription, ...] = (
    FanCoilSensorDescription(
        key="room_temperature",
        translation_key="room_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda s: s.room_temperature,
    ),
    FanCoilSensorDescription(
        key="water_in_temperature",
        translation_key="water_in_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda s: s.water_in_temperature,
        supported_fn=lambda s: s.has_water_in,
    ),
    FanCoilSensorDescription(
        key="cool_valve",
        translation_key="cool_valve",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda s: s.cool_valve,
    ),
    FanCoilSensorDescription(
        key="heat_valve",
        translation_key="heat_valve",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda s: s.heat_valve,
    ),
    FanCoilSensorDescription(
        key="actual_mode",
        translation_key="actual_mode",
        device_class=SensorDeviceClass.ENUM,
        options=[mode.value for mode in UnitMode if mode is not UnitMode.AUTO],
        value_fn=lambda s: s.actual_mode.value if s.actual_mode in (UnitMode.COOL, UnitMode.HEAT, UnitMode.FAN) else None,
    ),
    FanCoilSensorDescription(
        key="alarm_code",
        translation_key="alarm_code",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.alarm_code,
    ),
    FanCoilSensorDescription(
        key="capabilities",
        translation_key="capabilities",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda s: f"0x{s.capabilities:04X}",
    ),
    FanCoilSensorDescription(
        key="alarm_level",
        translation_key="alarm_level",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda s: s.alarm_level,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FanCoilConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors of every fan coil."""
    for subentry_id, coordinator in entry.runtime_data.coordinators.items():
        async_add_entities(
            [FanCoilSensor(coordinator, description) for description in SENSORS],
            config_subentry_id=subentry_id,
        )


class FanCoilSensor(FanCoilEntity, SensorEntity):
    """A value read from the fan coil."""

    entity_description: FanCoilSensorDescription

    def __init__(self, coordinator: FanCoilCoordinator, description: FanCoilSensorDescription) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        """Optional sensors (e.g. entering water) are unavailable if the unit lacks them."""
        data = self.coordinator.data
        return super().available and data is not None and self.entity_description.supported_fn(data)

    @property
    def native_value(self) -> str | int | float | None:
        """Return the value."""
        return self.entity_description.value_fn(self.coordinator.data)
