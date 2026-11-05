"""Binary sensors of a fan coil."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import FanCoilConfigEntry
from .coordinator import FanCoilCoordinator
from .entity import FanCoilEntity
from .protocol import FanCoilState

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class FanCoilBinarySensorDescription(BinarySensorEntityDescription):
    """Binary sensor description with a state getter and a capability check."""

    is_on_fn: Callable[[FanCoilState], bool]
    supported_fn: Callable[[FanCoilState], bool] = lambda _state: True


BINARY_SENSORS: tuple[FanCoilBinarySensorDescription, ...] = (
    FanCoilBinarySensorDescription(
        key="running",
        translation_key="running",
        device_class=BinarySensorDeviceClass.RUNNING,
        is_on_fn=lambda s: s.power,
    ),
    FanCoilBinarySensorDescription(
        key="filter",
        translation_key="filter",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        is_on_fn=lambda s: s.filter_alert,
    ),
    FanCoilBinarySensorDescription(
        key="alarm",
        translation_key="alarm",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        is_on_fn=lambda s: s.alarm_active,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FanCoilConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the binary sensors of every fan coil."""
    for subentry_id, coordinator in entry.runtime_data.coordinators.items():
        async_add_entities(
            [FanCoilBinarySensor(coordinator, description) for description in BINARY_SENSORS],
            config_subentry_id=subentry_id,
        )


class FanCoilBinarySensor(FanCoilEntity, BinarySensorEntity):
    """A flag read from the fan coil."""

    entity_description: FanCoilBinarySensorDescription

    def __init__(self, coordinator: FanCoilCoordinator, description: FanCoilBinarySensorDescription) -> None:
        """Initialize the binary sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        """Unavailable if the unit does not have the feature."""
        data = self.coordinator.data
        return super().available and data is not None and self.entity_description.supported_fn(data)

    @property
    def is_on(self) -> bool:
        """Return the flag."""
        return self.entity_description.is_on_fn(self.coordinator.data)
