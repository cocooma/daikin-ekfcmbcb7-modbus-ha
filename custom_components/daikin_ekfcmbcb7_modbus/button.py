"""Buttons of a fan coil."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import FanCoilConfigEntry
from .coordinator import FanCoilCoordinator
from .entity import FanCoilEntity
from .protocol import HOLD_POWER

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FanCoilConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a filter-reset button for every fan coil."""
    for subentry_id, coordinator in entry.runtime_data.coordinators.items():
        async_add_entities([FanCoilFilterResetButton(coordinator)], config_subentry_id=subentry_id)


class FanCoilFilterResetButton(FanCoilEntity, ButtonEntity):
    """Clears the "clean the filter" sign."""

    entity_description = ButtonEntityDescription(
        key="filter_reset",
        translation_key="filter_reset",
        entity_category=EntityCategory.CONFIG,
    )

    def __init__(self, coordinator: FanCoilCoordinator) -> None:
        """Initialize the button."""
        super().__init__(coordinator, "filter_reset")

    @property
    def available(self) -> bool:
        """Unavailable only while the unit is unreachable.

        Not gated on the 30001 bit 8 capability flag: units may report it as 0
        while the filter sign in 30020 bit 5 works.
        """
        return super().available and self.coordinator.data is not None

    async def async_press(self) -> None:
        """Set the filter-reset bit, keeping the current power state (writing 40001 clears key locks too)."""
        await self.coordinator.async_command(
            [(HOLD_POWER, self.coordinator.power_word(self.coordinator.data.power, filter_reset=True))],
            filter_alert=False,
        )
