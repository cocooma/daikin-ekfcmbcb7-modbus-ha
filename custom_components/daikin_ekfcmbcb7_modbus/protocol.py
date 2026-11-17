"""Register map and (de)serialisation for the Daikin EKFCMBCB7 fan coil Modbus interface.

Pure Python, no Home Assistant imports, so it can be unit tested on its own.

Source: Daikin/McQuay ADCSS1001 (Rev K) "FanCoil Modbus Communication" and
ADCSS1002 "D3-Modbus I/F PCB Product Functionality Specifications".

Addresses here are the 0-based protocol addresses: register 40003 is address 2
and register 30023 is address 22.

State is read from the *input* registers (3xxxx). They reflect the real unit,
including changes made on a wall remote. Commands are written to the *holding*
registers (4xxxx); the interface mirrors a written value into the matching input
register straight away and overwrites it with the fan coil's real status later.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

# ----------------------------------------------------------------- holding registers
HOLD_POWER = 0  # 40001 bit0 on/off, bit9 filter sign reset, bits1-5 key locks
HOLD_MODE = 1  # 40002 0 auto, 1 cool, 2 heat, 3 fan
HOLD_SETPOINT = 2  # 40003 degrees C x 10
HOLD_FAN = 3  # 40004 [11:8] set (1 fixed, F auto), [7:4] max steps, [3:0] step
HOLD_SWING = 4  # 40005 [11:8] set (1 fixed, F swing), [7:4] max positions, [3:0] position

# ------------------------------------------------------------------- input registers
# One read of 30001..30031 returns capabilities and all state in a single request.
INPUT_START = 0  # 30001
INPUT_COUNT = 31  # 30001 .. 30031

_REG_CAPABILITIES = 30001 - 30001
_REG_STATUS = 30020 - 30001
_REG_MODE = 30021 - 30001
_REG_ACTIVE_SETPOINT = 30022 - 30001
_REG_ROOM_TEMP = 30023 - 30001
_REG_COOL_VALVE = 30024 - 30001
_REG_HEAT_VALVE = 30025 - 30001
_REG_FAN = 30026 - 30001
_REG_SWING = 30027 - 30001
_REG_ALARM_LEVEL = 30029 - 30001
_REG_ALARM_CODE = 30030 - 30001
_REG_WATER_IN = 30031 - 30001

# Temperature registers use these values for "no sensor / too high / too low".
_TEMP_FAULT_VALUES = frozenset({0x7FFF, 0x4E20, 0x2710})

# Values written to the fan / swing holding registers.
FAN_AUTO_VALUE = 0x0F70  # set = F (auto), max 7 steps
FAN_LOW_VALUE = 0x0171  # fixed, step 1
FAN_MEDIUM_VALUE = 0x0174  # fixed, step 4
FAN_HIGH_VALUE = 0x0177  # fixed, step 7
SWING_ON_VALUE = 0x0F54  # 3924: swing, 5 positions
SWING_OFF_VALUE = 0x0152  # 338: fixed, position P2

FILTER_RESET_BIT = 0x0200  # 40001 bit9

# 40001 "Lock Key Pad" bits: each set bit sends "remote control operation prohibited"
# to the fan coil. The interface gives no way to read them back.
LOCK_ALL = 1 << 1
LOCK_ON_OFF = 1 << 2
LOCK_SETPOINT = 1 << 3
LOCK_MODE = 1 << 4
LOCK_FAN_SPEED = 1 << 5
LOCK_MASK = LOCK_ALL | LOCK_ON_OFF | LOCK_SETPOINT | LOCK_MODE | LOCK_FAN_SPEED
INPUT_STATUS_ADDRESS = _REG_STATUS  # 30020, used to read the power state before a lock write


class UnitMode(StrEnum):
    """Operating mode of the unit (40002 / low byte of 30021)."""

    AUTO = "auto"
    COOL = "cool"
    HEAT = "heat"
    FAN = "fan"


class FanSpeed(StrEnum):
    """Fan speed as exposed to the user."""

    AUTO = "auto"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


_MODE_BY_VALUE = {0: UnitMode.AUTO, 1: UnitMode.COOL, 2: UnitMode.HEAT, 3: UnitMode.FAN}
MODE_VALUE = {mode: value for value, mode in _MODE_BY_VALUE.items()}

FAN_VALUE = {
    FanSpeed.AUTO: FAN_AUTO_VALUE,
    FanSpeed.LOW: FAN_LOW_VALUE,
    FanSpeed.MEDIUM: FAN_MEDIUM_VALUE,
    FanSpeed.HIGH: FAN_HIGH_VALUE,
}


@dataclass(frozen=True, slots=True)
class FanCoilState:
    """Decoded state of one fan coil."""

    ready: bool  # 30001 bit0: interface finished its first data transfer
    has_swing: bool  # 30001 bit7
    has_filter_sign: bool  # 30001 bit8 (informational only: nothing is hidden because of it)
    has_water_in: bool  # 30001 bit13
    power: bool
    filter_alert: bool
    set_mode: UnitMode | None
    actual_mode: UnitMode | None  # what the unit is really doing (None = n/a)
    setpoint: float | None
    room_temperature: float | None
    cool_valve: int
    heat_valve: int
    fan: FanSpeed | None
    fan_step: int
    swing: bool | None  # None = unit has no swing flap
    alarm_level: int  # 0 none; the two spec documents disagree on 1..3
    alarm_code: str | None
    water_in_temperature: float | None
    capabilities: int = 0  # raw 30001, for diagnostics

    @property
    def alarm_active(self) -> bool:
        """Return True if the unit reports any alarm."""
        return self.alarm_level != 0


def _signed(value: int) -> int:
    return value - 0x10000 if value & 0x8000 else value


def decode_temperature(raw: int) -> float | None:
    """Decode a tenths-of-a-degree register; None for sensor fault values."""
    if raw in _TEMP_FAULT_VALUES:
        return None
    return _signed(raw) / 10


def encode_temperature(celsius: float) -> int:
    """Encode a temperature for a holding register (tenths of a degree)."""
    return round(celsius * 10) & 0xFFFF


def decode_fan(raw: int) -> tuple[FanSpeed | None, int]:
    """Decode 30026 / 40004 into (speed, step)."""
    select = (raw >> 8) & 0xF
    step = raw & 0xF
    if select == 0xF:
        return FanSpeed.AUTO, step
    if select == 0:
        return None, step
    if step <= 2:
        return FanSpeed.LOW, step
    if step <= 4:
        return FanSpeed.MEDIUM, step
    return FanSpeed.HIGH, step


def decode_swing(raw: int) -> bool | None:
    """Decode 30027 / 40005: True swinging, False fixed, None no swing flap."""
    select = (raw >> 8) & 0xF
    if select == 0xF:
        return True
    if select == 0:
        return None
    return False


def decode_alarm_code(raw: int) -> str | None:
    """Decode 30030: high byte = category, low byte = detail, both ASCII."""
    chars = [chr(byte) for byte in (raw >> 8, raw & 0xFF) if chr(byte).isascii() and chr(byte).isalnum()]
    return "".join(chars) or None


def encode_power(on: bool, *, filter_reset: bool = False, locks: int = 0) -> int:
    """Value for holding register 40001.

    The register also carries the filter reset and key lock bits, so every write
    replaces the locks: pass the lock bits that should stay on (`locks`), or they
    are cleared. A filter reset must keep the current power state.
    """
    return (1 if on else 0) | (FILTER_RESET_BIT if filter_reset else 0) | (locks & LOCK_MASK)


def parse_state(registers: list[int]) -> FanCoilState:
    """Decode the 31 input registers 30001..30031."""
    if len(registers) < INPUT_COUNT:
        raise ValueError(f"expected {INPUT_COUNT} registers, got {len(registers)}")

    caps = registers[_REG_CAPABILITIES]
    status = registers[_REG_STATUS]
    mode_raw = registers[_REG_MODE]
    fan, fan_step = decode_fan(registers[_REG_FAN])

    return FanCoilState(
        ready=bool(caps & 0x0001),
        has_swing=bool(caps & (1 << 7)),
        has_filter_sign=bool(caps & (1 << 8)),
        has_water_in=bool(caps & (1 << 13)),
        power=bool(status & 0x0001),
        filter_alert=bool(status & (1 << 5)),
        set_mode=_MODE_BY_VALUE.get(mode_raw & 0xFF),
        # Actual mode uses 0 = n/a, 1 = cooling, 2 = heating, 3 = fan.
        actual_mode=_MODE_BY_VALUE.get((mode_raw >> 8) & 0xFF) if (mode_raw >> 8) & 0xFF else None,
        setpoint=decode_temperature(registers[_REG_ACTIVE_SETPOINT]),
        room_temperature=decode_temperature(registers[_REG_ROOM_TEMP]),
        cool_valve=registers[_REG_COOL_VALVE],
        heat_valve=registers[_REG_HEAT_VALVE],
        fan=fan,
        fan_step=fan_step,
        swing=decode_swing(registers[_REG_SWING]),
        alarm_level=registers[_REG_ALARM_LEVEL] & 0x3,
        alarm_code=decode_alarm_code(registers[_REG_ALARM_CODE])
        if registers[_REG_ALARM_LEVEL] & 0x3
        else None,
        water_in_temperature=decode_temperature(registers[_REG_WATER_IN]),
        capabilities=caps,
    )
