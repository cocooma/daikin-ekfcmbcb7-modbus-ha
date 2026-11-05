"""Data update coordinator: one per fan coil, sharing its gateway's connection."""

from __future__ import annotations

import dataclasses
from datetime import timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import ModbusError, ModbusGateway
from .const import CONF_MAX_TEMP, CONF_MIN_TEMP, CONF_SLAVE_ID, DEFAULT_MAX_TEMP, DEFAULT_MIN_TEMP, DOMAIN
from .protocol import INPUT_COUNT, INPUT_START, FanCoilState, parse_state

_LOGGER = logging.getLogger(__name__)


class FanCoilCoordinator(DataUpdateCoordinator[FanCoilState]):
    """Polls one fan coil and sends commands to it."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        subentry: ConfigSubentry,
        gateway: ModbusGateway,
        scan_interval: int,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {subentry.data[CONF_NAME]}",
            update_interval=timedelta(seconds=scan_interval),
        )
        self.gateway = gateway
        self.entry_id = entry.entry_id
        self.subentry_id = subentry.subentry_id
        self.unit_name: str = subentry.data[CONF_NAME]
        self.slave_id: int = int(subentry.data[CONF_SLAVE_ID])
        self.min_temp: float = float(subentry.data.get(CONF_MIN_TEMP, DEFAULT_MIN_TEMP))
        self.max_temp: float = float(subentry.data.get(CONF_MAX_TEMP, DEFAULT_MAX_TEMP))

    async def _async_update_data(self) -> FanCoilState:
        """Read all state with a single request."""
        try:
            registers = await self.gateway.read_input_registers(self.slave_id, INPUT_START, INPUT_COUNT)
        except ModbusError as err:
            raise UpdateFailed(f"Unit {self.slave_id} on {self.gateway.host}: {err}") from err
        state = parse_state(registers)
        if not state.ready:
            _LOGGER.debug("Unit %s has not finished its first data transfer yet", self.slave_id)
        return state

    async def async_command(self, writes: list[tuple[int, int]], **changes: Any) -> None:
        """Write holding registers, then show the expected result straight away.

        The interface mirrors a written value into its input registers at once
        and later replaces it with the fan coil's real status, so the next
        poll corrects the display if the unit did not follow the command.
        """
        try:
            for address, value in writes:
                await self.gateway.write_register(self.slave_id, address, value)
        except ModbusError as err:
            raise HomeAssistantError(f"Could not send command to unit {self.slave_id}: {err}") from err
        if self.data is not None:
            self.async_set_updated_data(dataclasses.replace(self.data, **changes))
