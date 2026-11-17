"""Tests for the register decoding / encoding (no network)."""

from __future__ import annotations

import pytest

from daikin_ekfcmbcb7_modbus import protocol as p


def regs(**overrides: int) -> list[int]:
    """31 input registers 30001..30031, with named overrides by register number."""
    values = [0] * p.INPUT_COUNT
    values[0] = 0x0001 | (1 << 7) | (1 << 8) | (1 << 13)  # ready, swing, filter, water in
    for name, value in overrides.items():
        values[int(name.removeprefix("r")) - 30001] = value
    return values


def test_climate_write_values_match_the_spec() -> None:
    # The values the user supplied for swing: 3924 / 338
    assert p.SWING_ON_VALUE == 3924
    assert p.SWING_OFF_VALUE == 338
    assert p.FAN_VALUE[p.FanSpeed.AUTO] == 0x0F70
    assert p.FAN_VALUE[p.FanSpeed.HIGH] == 0x0177


def test_register_addresses_are_zero_based() -> None:
    assert (p.HOLD_POWER, p.HOLD_MODE, p.HOLD_SETPOINT, p.HOLD_FAN, p.HOLD_SWING) == (0, 1, 2, 3, 4)
    assert p.INPUT_START == 0 and p.INPUT_COUNT == 31  # 30001..30031


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(245, 24.5), (0, 0.0), (0xFFEC, -2.0), (0x7FFF, None), (0x4E20, None), (0x2710, None)],
)
def test_decode_temperature(raw: int, expected: float | None) -> None:
    assert p.decode_temperature(raw) == expected


@pytest.mark.parametrize(("celsius", "raw"), [(22.0, 220), (21.5, 215), (-2.0, 0xFFEC), (16.0, 160)])
def test_encode_temperature(celsius: float, raw: int) -> None:
    assert p.encode_temperature(celsius) == raw


@pytest.mark.parametrize(
    ("raw", "speed", "step"),
    [
        (0x0F77, p.FanSpeed.AUTO, 7),
        (0x0F70, p.FanSpeed.AUTO, 0),
        (0x0171, p.FanSpeed.LOW, 1),
        (0x0172, p.FanSpeed.LOW, 2),
        (0x0173, p.FanSpeed.MEDIUM, 3),
        (0x0174, p.FanSpeed.MEDIUM, 4),
        (0x0175, p.FanSpeed.HIGH, 5),
        (0x0177, p.FanSpeed.HIGH, 7),
        (0x0070, None, 0),
    ],
)
def test_decode_fan(raw: int, speed: p.FanSpeed | None, step: int) -> None:
    assert p.decode_fan(raw) == (speed, step)


def test_every_fan_write_value_reads_back_as_the_same_speed() -> None:
    for speed, value in p.FAN_VALUE.items():
        assert p.decode_fan(value)[0] is speed


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(0x0F54, True), (0x0F5F, True), (0x0152, False), (0x0150, False), (0x0000, None)],
)
def test_decode_swing(raw: int, expected: bool | None) -> None:
    assert p.decode_swing(raw) is expected


def test_swing_write_values_read_back() -> None:
    assert p.decode_swing(p.SWING_ON_VALUE) is True
    assert p.decode_swing(p.SWING_OFF_VALUE) is False


@pytest.mark.parametrize(
    ("raw", "code"), [(0x4334, "C4"), (0x4C39, "L9"), (0x5533, "U3"), (0x0000, None), (0x2020, None)]
)
def test_decode_alarm_code(raw: int, code: str | None) -> None:
    assert p.decode_alarm_code(raw) == code


def test_encode_power() -> None:
    assert p.encode_power(True) == 1
    assert p.encode_power(False) == 0
    # a filter reset must not switch the unit off
    assert p.encode_power(True, filter_reset=True) == 0x0201
    assert p.encode_power(False, filter_reset=True) == 0x0200


def test_parse_state_full() -> None:
    state = p.parse_state(
        regs(
            r30020=0b100001,  # on + filter sign
            r30021=(2 << 8) | 1,  # actual heating, set cool
            r30022=215,
            r30023=0xFFEC,  # -2.0
            r30024=100,
            r30025=0,
            r30026=0x0173,
            r30027=0x0F54,
            r30029=2,
            r30030=0x4334,
            r30031=183,
        )
    )
    assert state.ready and state.has_swing and state.has_filter_sign and state.has_water_in
    assert state.power and state.filter_alert
    assert state.set_mode is p.UnitMode.COOL
    assert state.actual_mode is p.UnitMode.HEAT
    assert state.setpoint == 21.5
    assert state.room_temperature == -2.0
    assert (state.cool_valve, state.heat_valve) == (100, 0)
    assert state.fan is p.FanSpeed.MEDIUM and state.fan_step == 3
    assert state.swing is True
    assert state.alarm_active and state.alarm_level == 2 and state.alarm_code == "C4"
    assert state.water_in_temperature == 18.3


def test_parse_state_quiet_unit() -> None:
    state = p.parse_state(regs(r30023=0x7FFF, r30031=0x7FFF, r30029=0, r30030=0x4334))
    assert not state.power and not state.filter_alert
    assert state.actual_mode is None  # 0 = n/a
    assert state.room_temperature is None  # sensor missing
    assert state.water_in_temperature is None
    assert not state.alarm_active and state.alarm_code is None  # stale code ignored without alarm
    assert state.swing is None  # no swing flap


def test_alarm_level_uses_only_the_low_two_bits() -> None:
    # 30029 also carries alarm id numbers in the upper bits
    state = p.parse_state(regs(r30029=0b11100100, r30030=0x4C39))
    assert state.alarm_level == 0
    state = p.parse_state(regs(r30029=0b11100101, r30030=0x4C39))
    assert state.alarm_level == 1 and state.alarm_code == "L9"


def test_parse_state_rejects_short_block() -> None:
    with pytest.raises(ValueError):
        p.parse_state([0] * 10)


def test_filter_alert_does_not_depend_on_the_capability_flag() -> None:
    """30020 bit 5 is the filter sign; 30001 bit 8 is only a presence hint some units leave at 0."""
    caps_without_filter = 0x0001  # ready only
    state = p.parse_state(regs(r30001=caps_without_filter, r30020=(1 << 5) | 1))
    assert state.filter_alert and not state.has_filter_sign
    assert state.capabilities == caps_without_filter
    assert not p.parse_state(regs(r30001=0x0101, r30020=1)).filter_alert
    assert p.parse_state(regs(r30001=0x0101, r30020=1)).has_filter_sign


def test_lock_bits_match_the_spec() -> None:
    # 40001: bit1 all functions, bit2 on/off, bit3 set point, bit4 mode set, bit5 fan speed
    assert (p.LOCK_ALL, p.LOCK_ON_OFF, p.LOCK_SETPOINT, p.LOCK_MODE, p.LOCK_FAN_SPEED) == (0x02, 0x04, 0x08, 0x10, 0x20)
    assert p.LOCK_MASK == 0x3E
    assert not p.LOCK_MASK & (p.FILTER_RESET_BIT | 1)  # no overlap with start/stop and filter reset


def test_encode_power_carries_the_locks() -> None:
    assert p.encode_power(True, locks=p.LOCK_MODE | p.LOCK_FAN_SPEED) == 0x31
    assert p.encode_power(False, locks=p.LOCK_ALL) == 0x02
    assert p.encode_power(True, filter_reset=True, locks=p.LOCK_ON_OFF) == 0x0205
    assert p.encode_power(True, locks=0xFFFF) == 0x3F  # only the five lock bits are ever written
