"""Constants for the Daikin EKFCMBCB7 Modbus Home Assistant Integration integration."""

from __future__ import annotations

DOMAIN = "daikin_ekfcmbcb7_modbus"

# Gateway (config entry) data
CONF_FRAMING = "framing"
CONF_SCAN_INTERVAL = "scan_interval"

# Fan coil (subentry) data
SUBENTRY_FAN_COIL = "fan_coil"
CONF_SLAVE_ID = "slave_id"
CONF_MIN_TEMP = "min_temp"
CONF_MAX_TEMP = "max_temp"

DEFAULT_PORT = 502
# The interface refreshes its data from the fan coil about every 20 s,
# so polling faster than this gains nothing.
DEFAULT_SCAN_INTERVAL = 30
MIN_SCAN_INTERVAL = 10
DEFAULT_MIN_TEMP = 16.0
DEFAULT_MAX_TEMP = 30.0

# Slave address = D3-NET address + 1, and the interface allows 1-64.
MAX_SLAVE_ID = 64
