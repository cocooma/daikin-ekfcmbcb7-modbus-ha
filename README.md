# Daikin EKFCMBCB7 Modbus Home Assistant Integration

Controls Daikin fan coils through the **EKFCMBCB7 Modbus interface** over a Modbus TCP gateway. Supports **several gateways**, each with **several fan coils**, and gives every fan coil a **climate entity** plus sensors, binary sensors, a filter-reset button and keypad-lock switches.

> **Authorship:** this integration, its tests and this README were created by [Claude](https://www.anthropic.com/claude), an AI assistant made by Anthropic, from the vendor register specifications (Daikin/McQuay ADCSS1001 Rev K, ADCSS1002, and the EKFCMBCB7 Modbus list). Review it before using it on real equipment.

> **Status:** the protocol and client layers are tested against a simulated gateway. The Home Assistant glue (config flow, entities, setup) has **not been run in a real Home Assistant** and was checked only against stand-ins for the HA APIs. Expect to report or fix small issues on first install.

## How it is organised

| Home Assistant concept | Here |
|---|---|
| Integration entry | one **gateway** (host, port, protocol, poll interval) |
| Subentry (“Add fan coil”) | one **fan coil** (name, Modbus slave address, min/max setpoint) |
| Device | one per fan coil, linked to its gateway device |

All fan coils on a gateway share one TCP connection; requests are sent one at a time because they share one RS485 bus. A fan coil that does not answer only makes its own entities unavailable.

## Requirements

- EKFCMBCB7 wired to the fan coil's D3-NET, RS485 side set to **9600 baud, 8 data bits, no parity, 2 stop bits**.
- An RS485-to-Ethernet gateway with the same serial settings, in either mode:
  - **Modbus RTU over TCP** (transparent serial server – Waveshare, USR, Elfin in transparent mode), or
  - **Modbus TCP** (gateway converts the protocol).
- Modbus **slave address = D3-NET address + 1** (1-64).
- No extra Python packages: the Modbus client is built in.

## Install

1. Install the files, either way:
   - **HACS:** open HACS, choose **Custom repositories** from the top-right menu, add `https://github.com/cocooma/daikin-ekfcmbcb7-modbus-ha` with type **Integration**, then download it.
   - **Manual:** copy `custom_components/daikin_ekfcmbcb7_modbus` into your Home Assistant `config/custom_components/` folder.
2. Restart Home Assistant.
3. **Settings → Devices & services → Add integration → Daikin EKFCMBCB7 Modbus Home Assistant Integration**. Enter the gateway.
4. On the gateway entry, choose **Add fan coil** for each unit. If the gateway is connected, the address is probed; if the unit does not answer you can submit again to add it anyway.

Settings for the gateway and for each fan coil can be changed later with **Reconfigure**; the entry reloads automatically.

## Entities (per fan coil)

| Entity | Notes |
|---|---|
| Climate | modes off / auto / cool / heat / fan only; fan auto / low / medium / high; swing on / off (only if the unit reports a swing flap); target step 0.5 °C; action cooling / heating / fan / idle from the valve outputs |
| Sensors | room temperature, entering water temperature (if equipped), cooling valve %, heating valve %, operating mode, alarm code; disabled by default: alarm level, raw capability flags (30001) |
| Binary sensors | running, filter (problem), alarm (problem) |
| Button | reset filter sign |
| Switches | keypad lock: all functions, on/off, setpoint, mode, fan speed (configuration category) |

Changes made with the wall remote show up at the next poll (default 30 s). Writes are shown at once and confirmed or corrected by the next poll.

## Notes and caveats

- The interface refreshes from the fan coil about every 20 s, so polling faster gains nothing.
- **Alarm level:** the two vendor documents disagree on which level means fault/problem/warning, so the raw level is exposed and the *Alarm* binary sensor is on for any non-zero level.
- **Capability flags:** register 30001 says which optional functions a unit has. The entering-water sensor and swing follow it; the **filter sensor and reset button do not**, because the filter sign is read from 30020 bit 5 and some units report 30001 bit 8 as 0 even though it works. If an entity you expect is missing or unavailable, enable the diagnostic *Capability flags (raw)* sensor to see what your unit reports.
- **Keypad locks (register 40001 bits 1-5):** each set bit tells the fan coil that the corresponding remote control operation is prohibited, so it locks the keys of the wired remote controller; there is no display on/off option in this interface. The interface cannot report the lock state, so the switches show an *assumed* state: what Home Assistant last set, restored after a restart (without writing to the unit). Because 40001 is one register, every write to it (switching on/off, changing the mode, the filter reset) re-sends the lock bits Home Assistant has on, so they are not cleared; a lock change also reads the unit's real power state first so it cannot switch the unit by accident. A lock set at the remote or by another system is neither seen nor preserved. Writing the on/off bit also sends a start/stop command, as before.
- Temperature values `0x7FFF`, `0x4E20`, `0x2710` (no sensor / too high / too low) are shown as unknown.

## Development

```
pip install pytest
pytest
```

`tests/simulator.py` simulates a gateway (both framings) with fan coil interfaces behind it. `tests/ha_stubs.py` provides minimal Home Assistant stand-ins, so the tests do not need Home Assistant installed; they therefore cannot prove compatibility with a specific HA release.

## License

[MIT](LICENSE).

This is an independent project, not affiliated with or endorsed by Daikin. Daikin is a trademark of its owner and is used only to identify compatible equipment.
