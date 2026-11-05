"""Client tests against the simulated gateway (both framings)."""

from __future__ import annotations

import asyncio

import pytest

from conftest import open_gateway
from daikin_ekfcmbcb7_modbus import protocol as p
from daikin_ekfcmbcb7_modbus.client import (
    Framing,
    ModbusConnectionError,
    ModbusExceptionResponse,
    ModbusGateway,
    ModbusProtocolError,
    ModbusTimeout,
    crc16,
)
from simulator import FanCoilSim


@pytest.mark.parametrize(
    ("frame", "wire_crc"),
    [
        ("01 03 00 00 00 02", "C4 0B"),  # widely published reference frames,
        ("01 03 00 00 00 01", "84 0A"),  # CRC bytes shown in on-the-wire order
        ("01 04 00 00 00 01", "31 CA"),  # (low byte first)
    ],
)
def test_crc16_known_vectors(frame: str, wire_crc: str) -> None:
    crc = crc16(bytes.fromhex(frame))
    assert f"{crc & 0xFF:02X} {crc >> 8:02X}" == wire_crc


def test_read_state_block(framing: Framing) -> None:
    async def scenario() -> None:
        async with open_gateway(framing) as (sim, client):
            regs = await client.read_input_registers(1, p.INPUT_START, p.INPUT_COUNT)
            state = p.parse_state(regs)
            assert state.ready and state.has_swing
            assert state.room_temperature == 24.5
            assert state.setpoint == 22.0
            assert state.water_in_temperature == 18.3
            assert sim.requests == [(1, 4)]

    asyncio.run(scenario())


def test_write_single_register_is_mirrored_to_input_registers(framing: Framing) -> None:
    async def scenario() -> None:
        async with open_gateway(framing) as (sim, client):
            await client.write_register(1, p.HOLD_SETPOINT, p.encode_temperature(21.5))
            await client.write_register(1, p.HOLD_MODE, p.MODE_VALUE[p.UnitMode.HEAT])
            await client.write_register(1, p.HOLD_POWER, p.encode_power(True))
            await client.write_register(1, p.HOLD_FAN, p.FAN_VALUE[p.FanSpeed.MEDIUM])
            await client.write_register(1, p.HOLD_SWING, p.SWING_ON_VALUE)

            state = p.parse_state(await client.read_input_registers(1, p.INPUT_START, p.INPUT_COUNT))
            assert state.power
            assert state.set_mode is p.UnitMode.HEAT
            assert state.setpoint == 21.5
            assert state.fan is p.FanSpeed.MEDIUM
            assert state.swing is True

            # and the holding registers hold what was written
            holding = await client.read_holding_registers(1, 0, 5)
            assert holding == [1, 2, 215, p.FAN_MEDIUM_VALUE, p.SWING_ON_VALUE]

    asyncio.run(scenario())


def test_write_multiple_registers(framing: Framing) -> None:
    async def scenario() -> None:
        async with open_gateway(framing) as (sim, client):
            await client.write_registers(1, 1, [3, 190])
            assert sim.units[1].holding[1] == 3 and sim.units[1].holding[2] == 190
            assert sim.requests[-1] == (1, 0x10)

    asyncio.run(scenario())


def test_two_units_behind_one_gateway_are_independent(framing: Framing) -> None:
    async def scenario() -> None:
        async with open_gateway(framing) as (sim, client):
            await client.write_register(1, p.HOLD_POWER, 1)
            one = p.parse_state(await client.read_input_registers(1, 0, p.INPUT_COUNT))
            two = p.parse_state(await client.read_input_registers(2, 0, p.INPUT_COUNT))
            assert one.power and not two.power
            assert one.has_swing and not two.has_swing
            assert sim.connections == 1  # one shared connection

    asyncio.run(scenario())


def test_absent_unit_times_out_without_breaking_the_others(framing: Framing) -> None:
    async def scenario() -> None:
        async with open_gateway(framing, timeout=0.2, retries=0) as (sim, client):
            with pytest.raises(ModbusTimeout):
                await client.read_input_registers(3, 0, p.INPUT_COUNT)  # unit 3 not connected
            # the unit that exists still answers afterwards (client reconnects)
            regs = await client.read_input_registers(1, 0, p.INPUT_COUNT)
            assert p.parse_state(regs).ready
            assert sim.connections == 2

    asyncio.run(scenario())


def test_exception_response_is_reported_and_keeps_the_connection(framing: Framing) -> None:
    async def scenario() -> None:
        async with open_gateway(framing) as (sim, client):
            with pytest.raises(ModbusExceptionResponse) as err:
                await client.read_holding_registers(1, 100, 1)  # illegal address
            assert err.value.code == 2
            await client.read_input_registers(1, 0, 1)
            assert sim.connections == 1  # no reconnect needed after a clean exception

    asyncio.run(scenario())


def test_forced_exception_code(framing: Framing) -> None:
    async def scenario() -> None:
        async with open_gateway(framing) as (sim, client):
            sim.exception_for[(1, 4)] = 4
            with pytest.raises(ModbusExceptionResponse) as err:
                await client.read_input_registers(1, 0, 1)
            assert err.value.code == 4

    asyncio.run(scenario())


def test_dropped_connection_is_retried_transparently(framing: Framing) -> None:
    async def scenario() -> None:
        async with open_gateway(framing) as (sim, client):
            await client.read_input_registers(1, 0, 1)
            sim.drop_next = 1  # gateway closes the socket instead of answering once
            regs = await client.read_input_registers(1, 0, p.INPUT_COUNT)
            assert len(regs) == p.INPUT_COUNT
            assert sim.connections == 2

    asyncio.run(scenario())


def test_dropped_connection_without_retries_raises(framing: Framing) -> None:
    async def scenario() -> None:
        async with open_gateway(framing, retries=0) as (sim, client):
            sim.drop_next = 1
            with pytest.raises(ModbusConnectionError):
                await client.read_input_registers(1, 0, 1)

    asyncio.run(scenario())


def test_bad_crc_is_rejected_then_retried() -> None:
    async def scenario() -> None:
        async with open_gateway(Framing.RTU_OVER_TCP, retries=0) as (sim, client):
            sim.corrupt_next_crc = 1
            with pytest.raises(ModbusProtocolError):
                await client.read_input_registers(1, 0, 1)

        async with open_gateway(Framing.RTU_OVER_TCP, retries=1) as (sim, client):
            sim.corrupt_next_crc = 1
            assert await client.read_input_registers(1, 0, 1)  # second attempt is clean

    asyncio.run(scenario())


def test_requests_are_serialised_on_the_shared_bus(framing: Framing) -> None:
    async def scenario() -> None:
        async with open_gateway(framing) as (sim, client):
            sim.response_delay = 0.03
            await asyncio.gather(
                *(client.read_input_registers(unit, 0, p.INPUT_COUNT) for unit in (1, 2, 1, 2, 1, 2))
            )
            assert sim.max_active == 1  # never two requests in flight on the RS485 bus
            assert len(sim.requests) == 6

    asyncio.run(scenario())


def test_unreachable_gateway() -> None:
    async def scenario() -> None:
        client = ModbusGateway("127.0.0.1", 1, Framing.RTU_OVER_TCP, timeout=0.3, retries=0)
        with pytest.raises(ModbusConnectionError):
            await client.connect()
        with pytest.raises(ModbusConnectionError):
            await client.read_input_registers(1, 0, 1)

    asyncio.run(scenario())


def test_two_gateways_do_not_share_state() -> None:
    """The integration creates one client per gateway; they must be independent."""

    async def scenario() -> None:
        async with (
            open_gateway(Framing.RTU_OVER_TCP, units={1: FanCoilSim()}) as (sim_a, client_a),
            open_gateway(Framing.MODBUS_TCP, units={1: FanCoilSim()}) as (sim_b, client_b),
        ):
            await client_a.write_register(1, p.HOLD_POWER, 1)
            a = p.parse_state(await client_a.read_input_registers(1, 0, p.INPUT_COUNT))
            b = p.parse_state(await client_b.read_input_registers(1, 0, p.INPUT_COUNT))
            assert a.power and not b.power  # same slave id, different gateways
            assert sim_a.port != sim_b.port

    asyncio.run(scenario())


def test_count_limits() -> None:
    async def scenario() -> None:
        client = ModbusGateway("127.0.0.1", 1)
        with pytest.raises(ValueError):
            await client.read_input_registers(1, 0, 0)
        with pytest.raises(ValueError):
            await client.read_input_registers(1, 0, 126)

    asyncio.run(scenario())
