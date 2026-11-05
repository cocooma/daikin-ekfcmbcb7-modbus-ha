"""Simulated RS485 gateway with Daikin fan coil interfaces behind it (for tests).

Speaks RTU-over-TCP or Modbus TCP. Units that are not registered never answer,
like a fan coil that is not connected to the EKFCMBCB7.
"""

from __future__ import annotations

import asyncio
import struct
from dataclasses import dataclass, field

from daikin_ekfcmbcb7_modbus.client import crc16


class FanCoilSim:
    """One fan coil as seen through the interface registers."""

    def __init__(self, *, swing: bool = True, power: bool = False) -> None:
        self.holding = {i: 0 for i in range(7)}
        caps = 0x0001 | (1 << 8) | (1 << 13) | ((1 << 7) if swing else 0)
        self.input = [0] * 34
        self.input[0] = caps
        self.has_swing = swing
        # initial state: off, auto mode, 22.0 degrees, room 24.5, fan auto, swing off
        self.input[19] = 1 if power else 0  # 30020
        self.input[20] = 0  # 30021
        self.input[21] = 220  # 30022
        self.input[22] = 245  # 30023
        self.input[25] = 0x0F77  # 30026 fan auto
        self.input[26] = 0x0152 if swing else 0  # 30027
        self.input[27] = 0x7FFF  # 30028 humidity not equipped
        self.input[30] = 183  # 30031 entering water 18.3
        self.writes: list[tuple[int, int]] = []

    # The interface stores a written value into the matching input register
    # straight away (spec ADCSS1002 p.18).
    def write_holding(self, address: int, value: int) -> None:
        if address > 6:
            raise IndexError
        self.holding[address] = value
        self.writes.append((address, value))
        if address == 0:
            status = self.input[19] & ~0x21
            status |= value & 1
            self.input[19] = status  # filter sign cleared by the reset bit
        elif address == 1:
            self.input[20] = (self.input[20] & 0xFF00) | (value & 0xFF)
        elif address == 2:
            self.input[21] = value
        elif address == 3:
            select = (value >> 8) & 0xF
            step = 7 if select == 0xF else value & 0xF
            self.input[25] = (value & 0x0F00) | (7 << 4) | step
        elif address == 4 and self.has_swing:
            select = (value >> 8) & 0xF
            position = 4 if select == 0xF else value & 0xF
            self.input[26] = (value & 0x0F00) | (5 << 4) | position


@dataclass
class GatewaySim:
    """TCP server emulating the gateway."""

    framing: str = "rtu_over_tcp"
    units: dict[int, FanCoilSim] = field(default_factory=dict)
    # Fault injection
    corrupt_next_crc: int = 0
    drop_next: int = 0
    exception_for: dict[tuple[int, int], int] = field(default_factory=dict)  # (unit, fc) -> code
    response_delay: float = 0.0
    # Bookkeeping
    requests: list[tuple[int, int]] = field(default_factory=list)  # (unit, function)
    connections: int = 0
    active: int = 0
    max_active: int = 0
    _server: asyncio.AbstractServer | None = None
    port: int = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        assert self._server is not None
        self._server.close()
        await self._server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        try:
            while True:
                if self.framing == "rtu_over_tcp":
                    unit, pdu, tid = await self._read_rtu_request(reader)
                else:
                    unit, pdu, tid = await self._read_mbap_request(reader)

                self.active += 1
                self.max_active = max(self.max_active, self.active)
                try:
                    if self.response_delay:
                        await asyncio.sleep(self.response_delay)
                    reply = self._process(unit, pdu)
                finally:
                    self.active -= 1

                if reply is None:
                    continue  # no such unit: stay silent
                if self.drop_next:
                    self.drop_next -= 1
                    writer.close()
                    return
                if self.framing == "rtu_over_tcp":
                    frame = bytes([unit]) + reply
                    crc = crc16(frame)
                    if self.corrupt_next_crc:
                        self.corrupt_next_crc -= 1
                        crc ^= 0xFFFF
                    writer.write(frame + struct.pack("<H", crc))
                else:
                    writer.write(struct.pack(">HHHB", tid, 0, len(reply) + 1, unit) + reply)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    @staticmethod
    async def _read_rtu_request(reader: asyncio.StreamReader) -> tuple[int, bytes, int]:
        head = await reader.readexactly(2)
        if head[1] in (3, 4, 6):
            rest = await reader.readexactly(6)
            frame = head + rest
        else:  # 0x10
            part = await reader.readexactly(5)
            tail = await reader.readexactly(part[4] + 2)
            frame = head + part + tail
        assert struct.unpack("<H", frame[-2:])[0] == crc16(frame[:-2]), "client sent bad CRC"
        return frame[0], frame[1:-2], 0

    @staticmethod
    async def _read_mbap_request(reader: asyncio.StreamReader) -> tuple[int, bytes, int]:
        header = await reader.readexactly(7)
        tid, _proto, length, unit = struct.unpack(">HHHB", header)
        pdu = await reader.readexactly(length - 1)
        return unit, pdu, tid

    def _process(self, unit: int, pdu: bytes) -> bytes | None:
        function = pdu[0]
        self.requests.append((unit, function))
        sim = self.units.get(unit)
        if sim is None:
            return None
        if (unit, function) in self.exception_for:
            return bytes([function | 0x80, self.exception_for[(unit, function)]])

        if function in (3, 4):
            address, count = struct.unpack(">HH", pdu[1:5])
            source = sim.holding if function == 3 else dict(enumerate(sim.input))
            if any(a not in source for a in range(address, address + count)):
                return bytes([function | 0x80, 2])
            values = [source[a] for a in range(address, address + count)]
            return bytes([function, count * 2]) + struct.pack(f">{count}H", *values)
        if function == 6:
            address, value = struct.unpack(">HH", pdu[1:5])
            try:
                sim.write_holding(address, value)
            except IndexError:
                return bytes([function | 0x80, 2])
            return pdu
        if function == 0x10:
            address, count, _nbytes = struct.unpack(">HHB", pdu[1:6])
            values = struct.unpack(f">{count}H", pdu[6 : 6 + count * 2])
            try:
                for offset, value in enumerate(values):
                    sim.write_holding(address + offset, value)
            except IndexError:
                return bytes([function | 0x80, 2])
            return pdu[:5]
        return bytes([function | 0x80, 1])
