"""Key lock switches of a fan coil (40001 "Lock Key Pad" bits)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import FanCoilConfigEntry
from .coordinator import FanCoilCoordinator
from .entity import FanCoilEntity
from .protocol import LOCK_ALL, LOCK_FAN_SPEED, LOCK_MODE, LOCK_ON_OFF, LOCK_SETPOINT

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class FanCoilLockDescription(SwitchEntityDescription):
    """One key lock bit."""

    mask: int


LOCKS: tuple[FanCoilLockDescription, ...] = tuple(
    FanCoilLockDescription(key=key, translation_key=key, entity_category=EntityCategory.CONFIG, mask=mask)
    for key, mask in (
        ("lock_all", LOCK_ALL),
        ("lock_on_off", LOCK_ON_OFF),
        ("lock_setpoint", LOCK_SETPOINT),
        ("lock_mode", LOCK_MODE),
        ("lock_fan_speed", LOCK_FAN_SPEED),
    )
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FanCoilConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the key lock switches of every fan coil."""
    for subentry_id, coordinator in entry.runtime_data.coordinators.items():
        async_add_entities(
            [FanCoilLockSwitch(coordinator, description) for description in LOCKS],
            config_subentry_id=subentry_id,
        )


class FanCoilLockSwitch(FanCoilEntity, SwitchEntity, RestoreEntity):
    """Locks one remote control function of the fan coil.

    The interface cannot report the lock state, so the switch shows the state
    Home Assistant last set (assumed state) and restores it after a restart. A
    restored "on" is sent to the unit with the next write to register 40001.
    """

    entity_description: FanCoilLockDescription
    _attr_assumed_state = True

    def __init__(self, coordinator: FanCoilCoordinator, description: FanCoilLockDescription) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    async def async_added_to_hass(self) -> None:
        """Restore the last known state without writing to the unit."""
        await super().async_added_to_hass()
        if (last := await self.async_get_last_state()) is not None and last.state == "on":
            self.coordinator.locks |= self.entity_description.mask

    @property
    def available(self) -> bool:
        """Needs a reachable unit: the lock write also carries its power bit."""
        return super().available and self.coordinator.data is not None

    @property
    def is_on(self) -> bool:
        """Return the assumed lock state."""
        return bool(self.coordinator.locks & self.entity_description.mask)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Lock the function."""
        await self.coordinator.async_set_lock(self.entity_description.mask, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Unlock the function."""
        await self.coordinator.async_set_lock(self.entity_description.mask, False)
