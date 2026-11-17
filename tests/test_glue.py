"""Smoke tests for the Home Assistant glue, run against the gateway simulator.

Uses the stand-ins from ha_stubs.py, so this checks the integration's own logic
(register writes, state patching, entity set, setup/unload, config flow
decisions) but not compatibility with a specific Home Assistant release.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import dataclasses
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import ha_stubs

ha_stubs.install()

import daikin_ekfcmbcb7_modbus as pkg  # noqa: E402  (stub package from conftest)
from conftest import PACKAGE_DIR  # noqa: E402

# Run the real __init__.py inside the stub package so platforms can import from it.
pkg.__package__ = "daikin_ekfcmbcb7_modbus"
exec(compile((PACKAGE_DIR / "__init__.py").read_text(), str(PACKAGE_DIR / "__init__.py"), "exec"), pkg.__dict__)

from daikin_ekfcmbcb7_modbus import binary_sensor, button, climate, config_flow, sensor, switch  # noqa: E402
from daikin_ekfcmbcb7_modbus import protocol as p  # noqa: E402
from daikin_ekfcmbcb7_modbus.client import Framing, ModbusGateway  # noqa: E402
from ha_stubs import (  # noqa: E402
    AbortFlow,
    ConfigEntryNotReady,
    ConfigEntryState,
    HomeAssistantError,
    HVACAction,
    HVACMode,
    ServiceValidationError,
)
from conftest import open_gateway  # noqa: E402
from simulator import FanCoilSim, GatewaySim  # noqa: E402


def _subentry(sid: str, slave: int, name: str = "Unit", **extra) -> SimpleNamespace:
    data = {"name": name, "slave_id": slave, "min_temp": 16.0, "max_temp": 30.0} | extra
    return SimpleNamespace(subentry_id=sid, subentry_type="fan_coil", data=data)


def _entry(port: int, framing: Framing, subentries: list[SimpleNamespace]) -> SimpleNamespace:
    unload: list = []
    return SimpleNamespace(
        entry_id="gw1",
        title="Gateway",
        unique_id=f"127.0.0.1:{port}",
        data={"host": "127.0.0.1", "port": port, "framing": framing.value, "scan_interval": 30},
        subentries={s.subentry_id: s for s in subentries},
        state=ConfigEntryState.LOADED,
        unload=unload,
        async_on_unload=lambda cb: unload.append(cb),
        add_update_listener=lambda cb: (lambda: None),
    )


def _hass() -> SimpleNamespace:
    return SimpleNamespace(
        config_entries=SimpleNamespace(
            async_forward_entry_setups=AsyncMock(),
            async_unload_platforms=AsyncMock(return_value=True),
            async_reload=AsyncMock(),
            async_update_entry=lambda *a, **k: None,
        )
    )


@asynccontextmanager
async def loaded(framing: Framing, slaves=(1, 2, 3)):
    """Set the integration up against a simulator; unit 3 is not connected."""
    sim = GatewaySim(framing=framing.value, units={1: FanCoilSim(), 2: FanCoilSim(swing=False)})
    await sim.start()
    entry = _entry(sim.port, framing, [_subentry(f"s{n}", n, f"Unit {n}") for n in slaves])
    real = ModbusGateway
    pkg.ModbusGateway = lambda host, port, fr: real(host, port, fr, timeout=0.2, retries=0, message_delay=0.0)
    try:
        assert await pkg.async_setup_entry(_hass(), entry) is True
        yield sim, entry
    finally:
        pkg.ModbusGateway = real
        for callback in entry.unload:  # HA accepts both sync and async unload callbacks
            if (result := callback()) is not None:
                await result
        await sim.stop()


def _collect(platform, entry) -> dict[str, list]:
    """Run a platform's async_setup_entry and group the entities by subentry id."""
    added: dict[str, list] = {}

    def add(entities, config_subentry_id=None):
        added.setdefault(config_subentry_id, []).extend(entities)

    asyncio.get_event_loop_policy()  # no-op, keeps flake quiet
    return added, add


async def _entities(platform, entry) -> dict[str, list]:
    added, add = _collect(platform, entry)
    await platform.async_setup_entry(None, entry, add)
    return added


def test_setup_creates_a_coordinator_per_fan_coil_and_survives_a_dead_unit(framing) -> None:
    async def scenario() -> None:
        async with loaded(framing) as (sim, entry):
            coords = entry.runtime_data.coordinators
            assert set(coords) == {"s1", "s2", "s3"}
            assert coords["s1"].data.ready and coords["s2"].data.ready
            assert coords["s3"].last_update_success is False  # nobody home at slave 3

            for platform, per_unit in ((climate, 1), (sensor, 8), (binary_sensor, 3), (button, 1), (switch, 5)):
                added = await _entities(platform, entry)
                assert {k: len(v) for k, v in added.items()} == {"s1": per_unit, "s2": per_unit, "s3": per_unit}

            ids = [e._attr_unique_id for plat in (climate, sensor, binary_sensor, button, switch) for v in (await _entities(plat, entry)).values() for e in v]
            assert len(ids) == len(set(ids)) == 3 * 18  # unique per unit and key
            assert all(i.startswith(("s1_", "s2_", "s3_")) for i in ids)

            dead = (await _entities(sensor, entry))["s3"][0]
            assert dead.available is False

    asyncio.run(scenario())


def test_setup_fails_cleanly_when_the_gateway_is_unreachable() -> None:
    async def scenario() -> None:
        entry = _entry(1, Framing.RTU_OVER_TCP, [_subentry("s1", 1)])
        real = ModbusGateway
        pkg.ModbusGateway = lambda host, port, fr: real(host, port, fr, timeout=0.2, retries=0)
        try:
            with pytest.raises(ConfigEntryNotReady):
                await pkg.async_setup_entry(_hass(), entry)
        finally:
            pkg.ModbusGateway = real

    asyncio.run(scenario())


def test_two_gateways_have_independent_units() -> None:
    async def scenario() -> None:
        async with loaded(Framing.RTU_OVER_TCP, slaves=(1,)) as (_, a), loaded(Framing.MODBUS_TCP, slaves=(1,)) as (_, b):
            ca = a.runtime_data.coordinators["s1"]
            cb = b.runtime_data.coordinators["s1"]
            await ca.async_command([(p.HOLD_POWER, 1)], power=True)
            await cb.async_refresh()
            assert ca.data.power and not cb.data.power

    asyncio.run(scenario())


def test_climate_commands_reach_the_unit_and_survive_a_refresh(framing) -> None:
    async def scenario() -> None:
        async with loaded(framing) as (sim, entry):
            ent = (await _entities(climate, entry))["s1"][0]
            coord = entry.runtime_data.coordinators["s1"]
            hold = sim.units[1].holding

            assert ent.hvac_mode == HVACMode.OFF and ent.hvac_action == HVACAction.OFF
            assert ent.target_temperature == 22.0 and ent.current_temperature == 24.5
            assert ent.swing_mode == "off" and ent.fan_mode == "auto"

            await ent.async_set_hvac_mode(HVACMode.COOL)
            assert hold[p.HOLD_MODE] == p.MODE_VALUE[p.UnitMode.COOL] and hold[p.HOLD_POWER] & 1
            assert ent.hvac_mode == HVACMode.COOL  # optimistic
            await coord.async_refresh()
            assert ent.hvac_mode == HVACMode.COOL  # and confirmed by the unit

            await ent.async_set_temperature(temperature=21.3)  # snaps to the 0.5 step
            assert hold[p.HOLD_SETPOINT] == 215
            await ent.async_set_temperature(temperature=19, hvac_mode=HVACMode.HEAT)
            assert hold[p.HOLD_MODE] == p.MODE_VALUE[p.UnitMode.HEAT] and hold[p.HOLD_SETPOINT] == 190
            with pytest.raises(ServiceValidationError):
                await ent.async_set_temperature(temperature=45)
            assert hold[p.HOLD_SETPOINT] == 190  # nothing written

            await ent.async_set_fan_mode("high")
            assert hold[p.HOLD_FAN] == p.FAN_VALUE[p.FanSpeed.HIGH] and ent.fan_mode == "high"
            await ent.async_set_swing_mode("on")
            assert hold[p.HOLD_SWING] == p.SWING_ON_VALUE == 3924 and ent.swing_mode == "on"
            await ent.async_set_swing_mode("off")
            assert hold[p.HOLD_SWING] == p.SWING_OFF_VALUE == 338

            await ent.async_turn_off()
            assert not hold[p.HOLD_POWER] & 1 and ent.hvac_mode == HVACMode.OFF
            await ent.async_turn_on()
            assert hold[p.HOLD_POWER] & 1 and ent.hvac_mode == HVACMode.HEAT  # keeps its mode

    asyncio.run(scenario())


def test_climate_actions_features_and_unit_without_swing(framing) -> None:
    async def scenario() -> None:
        async with loaded(framing) as (sim, entry):
            added = await _entities(climate, entry)
            with_swing, without = added["s1"][0], added["s2"][0]
            assert with_swing.supported_features & climate.ClimateEntityFeature.SWING_MODE
            assert not without.supported_features & climate.ClimateEntityFeature.SWING_MODE
            assert without.swing_mode is None

            coord = entry.runtime_data.coordinators["s1"]
            on = dataclasses.replace(coord.data, power=True, set_mode=p.UnitMode.COOL)
            for changes, expected in (
                ({"cool_valve": 40}, HVACAction.COOLING),
                ({"cool_valve": 0, "heat_valve": 30}, HVACAction.HEATING),
                ({"heat_valve": 0, "actual_mode": p.UnitMode.FAN}, HVACAction.FAN),
                ({"actual_mode": None}, HVACAction.IDLE),
            ):
                on = dataclasses.replace(on, **changes)
                coord.data = on
                assert with_swing.hvac_action == expected

    asyncio.run(scenario())


def test_failed_write_raises_and_leaves_state_alone() -> None:
    async def scenario() -> None:
        async with loaded(Framing.RTU_OVER_TCP) as (sim, entry):
            ent = (await _entities(climate, entry))["s3"][0]  # unit 3 is absent
            coord = entry.runtime_data.coordinators["s3"]
            coord.data = entry.runtime_data.coordinators["s1"].data  # pretend it had data
            before = coord.data
            with pytest.raises(HomeAssistantError):
                await ent.async_turn_on()
            assert coord.data is before and not coord.updates

    asyncio.run(scenario())


def test_filter_button_keeps_power_and_clears_the_flag(framing) -> None:
    async def scenario() -> None:
        async with loaded(framing) as (sim, entry):
            btn = (await _entities(button, entry))["s1"][0]
            coord = entry.runtime_data.coordinators["s1"]
            coord.data = dataclasses.replace(coord.data, power=True, filter_alert=True)
            await btn.async_press()
            assert sim.units[1].holding[p.HOLD_POWER] == p.FILTER_RESET_BIT | 1
            assert coord.data.filter_alert is False

            coord.data = dataclasses.replace(coord.data, power=False)
            await btn.async_press()
            assert sim.units[1].holding[p.HOLD_POWER] == p.FILTER_RESET_BIT  # stays off

            # The capability flag (30001 bit 8) must not hide the button or the sensor:
            # real units may report 0 there while the filter sign works.
            coord.data = dataclasses.replace(coord.data, has_filter_sign=False, capabilities=0)
            assert btn.available is True
            flags = {e.entity_description.key: e for e in (await _entities(binary_sensor, entry))["s1"]}
            assert flags["filter"].available is True
            coord.data = dataclasses.replace(coord.data, filter_alert=True)
            assert flags["filter"].is_on is True

    asyncio.run(scenario())


def test_sensor_and_binary_sensor_values(framing) -> None:
    async def scenario() -> None:
        async with loaded(framing) as (sim, entry):
            sensors = {e.entity_description.key: e for e in (await _entities(sensor, entry))["s1"]}
            assert sensors["room_temperature"].native_value == 24.5
            assert sensors["water_in_temperature"].native_value == 18.3
            assert sensors["alarm_level"].entity_description.entity_registry_enabled_default is False
            assert sensors["actual_mode"].native_value is None  # unit off, mode n/a
            coord = entry.runtime_data.coordinators["s1"]
            coord.data = dataclasses.replace(coord.data, actual_mode=p.UnitMode.HEAT, has_water_in=False)
            assert sensors["actual_mode"].native_value == "heat"
            assert sensors["water_in_temperature"].available is False

            flags = {e.entity_description.key: e for e in (await _entities(binary_sensor, entry))["s1"]}
            assert flags["running"].is_on is False and flags["alarm"].is_on is False
            coord.data = dataclasses.replace(coord.data, power=True, alarm_level=2)
            assert flags["running"].is_on is True and flags["alarm"].is_on is True

    asyncio.run(scenario())


def test_unload_closes_the_connection(framing) -> None:
    async def scenario() -> None:
        async with loaded(framing, slaves=(1,)) as (sim, entry):
            hass = _hass()
            assert await pkg.async_unload_entry(hass, entry) is True
            hass.config_entries.async_unload_platforms.assert_awaited_once()
        # leaving the context awaited gateway.close(); a second close must be harmless
        await entry.runtime_data.gateway.close()

    asyncio.run(scenario())


# ------------------------------------------------------------------ config flow


def _subflow(entry, subentry=None) -> config_flow.FanCoilSubentryFlow:
    flow = config_flow.FanCoilSubentryFlow()
    flow.entry, flow.subentry = entry, subentry
    return flow


def _unit_input(slave: int, **extra) -> dict:
    return {"name": "Living Room", "slave_id": slave, "min_temp": 16, "max_temp": 30} | extra


def test_subentry_flow_add_probe_and_duplicates(framing) -> None:
    async def scenario() -> None:
        async with open_gateway(framing) as (sim, client):
            entry = SimpleNamespace(
                state=ConfigEntryState.LOADED,
                runtime_data=SimpleNamespace(gateway=client),
                subentries={"existing": _subentry("existing", 2)},
            )
            flow = _subflow(entry)
            assert (await flow.async_step_user())["type"] == "form"

            ok = await flow.async_step_user(_unit_input(1))
            assert ok["type"] == "create_entry" and ok["title"] == "Living Room"
            assert ok["data"] == {"name": "Living Room", "slave_id": 1, "min_temp": 16.0, "max_temp": 30.0}

            dup = await _subflow(entry).async_step_user(_unit_input(2))
            assert dup["errors"] == {"slave_id": "slave_in_use"}

            bad = await _subflow(entry).async_step_user(_unit_input(1, min_temp=30, max_temp=20))
            assert bad["errors"] == {"base": "invalid_temperature_range"}

            # Unit 3 is not connected: first submit warns, the same submit again is accepted.
            flow = _subflow(entry)
            first = await flow.async_step_user(_unit_input(3))
            assert first["errors"] == {"base": "no_response"}
            second = await flow.async_step_user(_unit_input(3))
            assert second["type"] == "create_entry"

    asyncio.run(scenario())


def test_subentry_flow_without_a_connection_accepts_the_address() -> None:
    async def scenario() -> None:
        entry = SimpleNamespace(state=ConfigEntryState.NOT_LOADED, subentries={})
        result = await _subflow(entry).async_step_user(_unit_input(5))
        assert result["type"] == "create_entry"

    asyncio.run(scenario())


def test_subentry_reconfigure_may_keep_its_own_address(framing) -> None:
    async def scenario() -> None:
        async with open_gateway(framing) as (sim, client):
            own = _subentry("a", 1)
            entry = SimpleNamespace(
                state=ConfigEntryState.LOADED,
                runtime_data=SimpleNamespace(gateway=client),
                subentries={"a": own, "b": _subentry("b", 2)},
            )
            form = await _subflow(entry, own).async_step_reconfigure()
            assert form["step_id"] == "reconfigure"
            ok = await _subflow(entry, own).async_step_reconfigure(_unit_input(1, name="Renamed"))
            assert ok["reason"] == "reconfigure_successful" and ok["title"] == "Renamed"
            clash = await _subflow(entry, own).async_step_reconfigure(_unit_input(2))
            assert clash["errors"] == {"slave_id": "slave_in_use"}

    asyncio.run(scenario())


def test_gateway_flow_checks_the_connection_and_rejects_duplicates(framing) -> None:
    async def scenario() -> None:
        async with open_gateway(framing) as (sim, _client):
            good = {"name": "GW", "host": "127.0.0.1", "port": sim.port, "framing": framing.value, "scan_interval": 30}
            flow = config_flow.FanCoilConfigFlow()
            result = await flow.async_step_user(good)
            assert result["type"] == "create_entry" and result["data"] == good
            assert flow.unique_id == f"127.0.0.1:{sim.port}"

            flow = config_flow.FanCoilConfigFlow()
            flow.entries = [SimpleNamespace(unique_id=f"127.0.0.1:{sim.port}", entry_id="x")]
            with pytest.raises(AbortFlow):
                await flow.async_step_user(good)

            flow = config_flow.FanCoilConfigFlow()
            result = await flow.async_step_user(good | {"port": 1})
            assert result["errors"] == {"base": "cannot_connect"}

    asyncio.run(scenario())


def test_gateway_reconfigure_updates_or_aborts() -> None:
    async def scenario() -> None:
        updates = []
        hass = SimpleNamespace(config_entries=SimpleNamespace(async_update_entry=lambda e, **k: updates.append(k)))
        async with open_gateway(Framing.RTU_OVER_TCP) as (sim, _client):
            entry = SimpleNamespace(
                entry_id="mine", title="Old", unique_id="old:1",
                data={"host": "old", "port": 1, "framing": "rtu_over_tcp", "scan_interval": 30},
            )
            new = {"name": "New", "host": "127.0.0.1", "port": sim.port, "framing": "rtu_over_tcp", "scan_interval": 20}
            flow = config_flow.FanCoilConfigFlow()
            flow.hass, flow.reconfigure_entry, flow.entries = hass, entry, [entry]
            assert (await flow.async_step_reconfigure())["step_id"] == "reconfigure"
            result = await flow.async_step_reconfigure(new)
            assert result["reason"] == "reconfigure_successful"
            assert updates[0]["title"] == "New" and updates[0]["unique_id"] == f"127.0.0.1:{sim.port}"

            other = SimpleNamespace(entry_id="other", unique_id=f"127.0.0.1:{sim.port}")
            flow.entries = [entry, other]
            assert (await flow.async_step_reconfigure(new))["reason"] == "already_configured"

    asyncio.run(scenario())


# ------------------------------------------------------------------ key locks


def _locks(entities: list) -> dict:
    return {e.entity_description.key: e for e in entities}


def test_lock_switches_write_the_lock_bits_and_keep_the_power_state(framing) -> None:
    async def scenario() -> None:
        async with loaded(framing) as (sim, entry):
            locks = _locks((await _entities(switch, entry))["s1"])
            coord = entry.runtime_data.coordinators["s1"]
            unit = sim.units[1]
            assert set(locks) == {"lock_all", "lock_on_off", "lock_setpoint", "lock_mode", "lock_fan_speed"}
            assert not any(lock.is_on for lock in locks.values())

            await locks["lock_setpoint"].async_turn_on()
            assert unit.holding[0] == p.LOCK_SETPOINT == 0b001000 and locks["lock_setpoint"].is_on
            await locks["lock_fan_speed"].async_turn_on()
            await locks["lock_all"].async_turn_on()
            assert unit.holding[0] == p.LOCK_SETPOINT | p.LOCK_FAN_SPEED | p.LOCK_ALL
            assert not locks["lock_mode"].is_on and not locks["lock_on_off"].is_on
            await locks["lock_setpoint"].async_turn_off()
            assert unit.holding[0] == p.LOCK_FAN_SPEED | p.LOCK_ALL

            # a lock write must carry the unit's real power state, even if the cached state is stale
            unit.input[19] |= 1  # switched on at the wall remote after the last poll
            await locks["lock_mode"].async_turn_on()
            assert unit.holding[0] & 1 == 1 and unit.holding[0] & p.LOCK_MASK == p.LOCK_FAN_SPEED | p.LOCK_ALL | p.LOCK_MODE
            unit.input[19] &= ~1
            await locks["lock_mode"].async_turn_off()
            assert unit.holding[0] & 1 == 0

    asyncio.run(scenario())


def test_other_writes_to_40001_keep_the_locks(framing) -> None:
    async def scenario() -> None:
        async with loaded(framing) as (sim, entry):
            locks = _locks((await _entities(switch, entry))["s1"])
            ent = (await _entities(climate, entry))["s1"][0]
            btn = (await _entities(button, entry))["s1"][0]
            unit = sim.units[1]
            await locks["lock_on_off"].async_turn_on()
            await locks["lock_mode"].async_turn_on()
            keep = p.LOCK_ON_OFF | p.LOCK_MODE

            await ent.async_set_hvac_mode(HVACMode.HEAT)  # mode + power on
            assert unit.holding[0] == 1 | keep
            await ent.async_turn_off()
            assert unit.holding[0] == keep
            await ent.async_turn_on()
            assert unit.holding[0] == 1 | keep
            await btn.async_press()
            assert unit.holding[0] == 1 | keep | p.FILTER_RESET_BIT
            # unrelated registers do not touch 40001
            before = len([w for w in unit.writes if w[0] == 0])
            await ent.async_set_fan_mode("high")
            await ent.async_set_temperature(temperature=21)
            assert len([w for w in unit.writes if w[0] == 0]) == before
            # a poll does not clear the assumed lock state
            await entry.runtime_data.coordinators["s1"].async_refresh()
            assert locks["lock_on_off"].is_on and locks["lock_mode"].is_on

    asyncio.run(scenario())


def test_lock_state_is_per_unit_and_restored_after_restart(framing) -> None:
    async def scenario() -> None:
        async with loaded(framing) as (sim, entry):
            switches = await _entities(switch, entry)
            one, two = _locks(switches["s1"]), _locks(switches["s2"])
            await one["lock_all"].async_turn_on()
            assert one["lock_all"].is_on and not two["lock_all"].is_on
            assert sim.units[2].holding[0] == 0  # nothing was sent to the other unit

        # After a restart the saved state comes back without writing to the unit ...
        async with loaded(framing) as (sim, entry):
            added, = [await _entities(switch, entry)]
            lock = _locks(added["s1"])["lock_fan_speed"]
            lock.restored_state = "on"
            await lock.async_added_to_hass()
            assert lock.is_on and sim.units[1].writes == []
            # ... and is applied with the next write to 40001
            ent = (await _entities(climate, entry))["s1"][0]
            await ent.async_turn_on()
            assert sim.units[1].holding[0] == 1 | p.LOCK_FAN_SPEED
            lock.restored_state = "off"
            other = _locks(added["s2"])["lock_fan_speed"]
            other.restored_state = "off"
            await other.async_added_to_hass()
            assert not other.is_on

    asyncio.run(scenario())


def test_lock_switch_needs_a_reachable_unit() -> None:
    async def scenario() -> None:
        async with loaded(Framing.RTU_OVER_TCP) as (sim, entry):
            lock = _locks((await _entities(switch, entry))["s3"])["lock_all"]  # unit 3 is absent
            assert lock.available is False
            coord = entry.runtime_data.coordinators["s3"]
            with pytest.raises(HomeAssistantError):
                await lock.async_turn_on()
            assert coord.locks == 0 and not lock.is_on  # a failed write is not remembered

    asyncio.run(scenario())
