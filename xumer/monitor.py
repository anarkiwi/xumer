"""A drive code monitor session over XB or SRQ (docs/spec/drivecode.md).

Starting, the R, W, J and Q commands with their block check, the 1571
clock switch, leaving, and the 1571 and 1581 stream procedures.
"""

import dataclasses
import struct

import numpy as np
from retrochipmap import cbm1571, cbm1581
from vagrant_moses.images.gcr import speed_zone

from xumer.constants import Lines
from xumer.errors import InDataLost, TransferError, XumerError, XumerTimeout

MONITOR_ADDRESS = 0x0500
PORT_A_1571 = cbm1571.VIA1_PA
CLOCK_SENSE_1571 = cbm1571.VIA1_PANH
CLOCK_BIT = cbm1571.VIA1_PA_2MHZ
PORT_B_1571 = cbm1571.VIA2_PB
PBSET_BITS = cbm1571.VIA2_PB_MOTOR | cbm1571.VIA2_PB_LED | cbm1571.VIA2_PB_DENSITY
CA2_LOW = 0x0C
RESTORED_1581 = cbm1581.CIA_PRA_SIDE | cbm1581.CIA_PRA_MOTOR | cbm1581.CIA_PRA_LED
READY_S = 2.0
TRANSFER_S = 2.0
BLOCK_MAX = 0x2000
BURST = 64
RETRIES = 3
RESPONSE_BYTES = 3
COMMAND = struct.Struct("<HHB")
OP_R, OP_W, OP_J, OP_Q = b"R"[0], b"W"[0], b"J"[0], b"Q"[0]
DOS_MHZ = {"1541": 1, "1581": 2}
TRANSPORT = {"1541": "xb", "1571": "srq", "1581": "srq"}
# (address, length) runs read for a 1571 state snapshot: VIA1, VIA2 and the CIA
# without the registers whose read clears an interrupt flag (VIA ORA, T1C-L,
# T2C-L; CIA ICR), DOS's zero page below the stream's save, and the mode flag.
SNAPSHOT_1571 = tuple(
    (base + at, n)
    for base in (cbm1571.VIA1_BASE, cbm1571.VIA2_BASE)
    for at, n in ((0, 1), (2, 2), (5, 3), (9, 7))
) + ((cbm1571.CIA_BASE, 13), (cbm1571.CIA_CRA, 2), (0x0000, 0x60), (0x02AC, 1))


class MonitorError(XumerError):
    """The monitor did not start, answer or check."""


def block_check(command, data=b"", sent_by_xb=False):
    """(s1, s2) over the command bytes then the data; XB-sent data adds bit 3 of each byte."""
    head = np.frombuffer(bytes(command), dtype=np.uint8).astype(np.int64)
    body = np.frombuffer(bytes(data), dtype=np.uint8).astype(np.int64)
    if sent_by_xb:
        body = body + ((body >> 3) & 1)
    totals = np.cumsum(np.concatenate([head, body]))
    return int(totals[-1] % 256), int((np.sum(totals % 256) + totals[-1] // 256) % 256)


def zone_1571(track):
    """The 1571's density zone for a track."""
    return speed_zone(track)


@dataclasses.dataclass(frozen=True)
class StreamRun:
    """A stream program's run: the stream (or its error), and the J response."""

    result: object
    error: str | None
    response: tuple


class Monitor:
    """The monitor on one drive, started with start() and left with stop()."""

    def __init__(self, adapter, code, dev, model):
        self.adapter, self.code, self.dev, self.model = adapter, code, dev, model
        self.transport = TRANSPORT[model]
        self.dos_mhz = self.mhz = DOS_MHZ.get(model, 1)
        self.link = None
        self.retries = 0

    def _link(self):
        if self.transport == "xb":
            return self.adapter.xb()
        return self.adapter.srq(self.mhz)

    def start(self):
        """Upload, execute, wait for ready (CLK alone) and fast_open."""
        dos = self.adapter.dos
        program = self.code.find(self.model, "monitor")
        if self.model == "1571":
            sense = dos.read_memory(self.dev, CLOCK_SENSE_1571, 1, allow_io=True)[0]
            self.dos_mhz = self.mhz = 2 if sense & CLOCK_BIT else 1
        for address, data in program.parts():
            dos.write_verified(self.dev, address, data)
        dos.execute(self.dev, program.entry)
        try:
            self.adapter.wait_lines(Lines.CLK, Lines.CLK, timeout=READY_S)
        except XumerTimeout as err:
            raise MonitorError(f"device {self.dev}: the monitor never asserted CLK") from err
        lines = self.adapter.lines()
        if lines & (Lines.DATA | Lines.ATN):
            raise MonitorError(f"device {self.dev}: bus not idle at ready ({lines!r})")
        self.link = self._link()
        self.link.open(timeout=TRANSFER_S)

    def send_command(self, addr, length, op):
        """The 5-byte command transfer; returns its bytes."""
        command = COMMAND.pack(addr & 0xFFFF, length & 0xFFFF, op)
        self.link.write(command, timeout=TRANSFER_S)
        return command

    def _halves(self, addr, length):
        first = min(length, BURST - addr % BURST)
        return [n for n in (first, length - first) if n]

    def response(self):
        """The 3-byte response of the last command."""
        return self.link.read(RESPONSE_BYTES, timeout=TRANSFER_S)

    def _transact(self, addr, length, op, data=b""):
        """One R or W with its check, sent up to RETRIES more times on a bad check or InDataLost."""
        for attempt in range(RETRIES + 1):
            command = self.send_command(addr, length, op)
            moved, lost = bytearray(), False
            if op == OP_W:
                at = 0
                for n in self._halves(addr, length):
                    self.link.write(data[at : at + n], timeout=TRANSFER_S)
                    at += n
                moved = data
            else:
                for n in self._halves(addr, length):
                    try:
                        moved += self.link.read(n, timeout=TRANSFER_S)
                    except InDataLost as err:
                        moved += err.partial
                        lost = True
            response = self.response()
            check = block_check(command, moved, op == OP_R and self.transport == "xb")
            if tuple(response[:2]) == check and not lost:
                return bytes(moved)
            self.retries += 1
            if attempt == RETRIES:
                raise MonitorError(
                    f"device {self.dev}: {chr(op)} 0x{addr:04x}+{length}: check "
                    f"{response[:2].hex()}, expected {bytes(check).hex()}"
                )
        return b""

    def read(self, addr, length):
        """R: length bytes from addr, in commands of at most BLOCK_MAX bytes."""
        out = bytearray()
        for at in range(0, length, BLOCK_MAX):
            out += self._transact(addr + at, min(BLOCK_MAX, length - at), OP_R)
        return bytes(out)

    def write(self, addr, data):
        """W: data to addr, in commands of at most BLOCK_MAX bytes."""
        data = bytes(data)
        for at in range(0, len(data), BLOCK_MAX):
            self._transact(
                addr + at, min(BLOCK_MAX, len(data) - at), OP_W, data[at : at + BLOCK_MAX]
            )

    def call(self, addr):
        """J: the routine's (A, X, Y)."""
        self.send_command(addr, 0, OP_J)
        return tuple(self.response())

    def load(self, program):
        """W of each segment of a program."""
        for address, data in program.parts():
            self.write(address, data)

    def params(self, program, **values):
        """W of parameter bytes by name."""
        for name, value in values.items():
            self.write(program.params[name], bytes([value]))

    def set_clock(self, mhz):
        """1571 clock switch: W and J of the clock program; the response comes at the new clock."""
        if mhz == self.mhz:
            return
        program = next(
            p
            for p in self.code.programs
            if p.model == self.model and p.purpose == "clock" and p.target_mhz == mhz
        )
        self.load(program)
        self.send_command(program.entry, 0, OP_J)
        self.mhz = mhz
        self.link = self._link()
        self.response()

    def stop(self):
        """Back to DOS's clock, Q, fast_close, and UNLISTEN after SRQ."""
        if self.model == "1571":
            self.set_clock(self.dos_mhz)
        self.send_command(0, 0, OP_Q)
        self.link.close(timeout=TRANSFER_S)
        if self.transport == "srq":
            self.adapter.iec.unlisten()

    def stream(self, entry, max_bytes, *, timeout=TRANSFER_S):
        """J the stream entry, run the capture stream at once, then read the J response."""
        self.send_command(entry, 0, OP_J)
        result, error = None, None
        try:
            result = self.adapter.srq_stream(max_bytes, timeout=timeout)
        except TransferError as err:
            result, error = err.partial, str(err)
        return StreamRun(result, error, tuple(self.response()))

    def snapshot(self):
        """The 1571 state that a stream's open and close touch, hex per address read."""
        return {f"{addr:04x}": self.read(addr, n).hex() for addr, n in SNAPSHOT_1571}

    def stream_1571(self, revolutions, track, *, run=None):
        """The 1571 stream of revolutions whole turns (drivecode.md#1571-stream); a StreamRun."""
        port_a = self.read(PORT_A_1571, 1)[0]
        self.set_clock(1)
        zero_page = self.read(0x60, 0xA0)
        port_b = self.read(PORT_B_1571, 1)[0]
        pcr = self.read(cbm1571.VIA2_PCR, 1)[0]
        acr = self.read(cbm1571.VIA1_ACR, 1)[0]
        self.write(cbm1571.VIA1_ACR, [acr & ~cbm1571.VIA1_ACR_T2_PB6 & 0xFF])
        self.write(cbm1571.VIA1_T2CL, [0xFF, 0xFF])
        self.write(cbm1571.VIA2_PCR, [(pcr & ~cbm1571.VIA2_PCR_CA2 & 0xFF) | CA2_LOW])
        prep = self.code.find("1571", "prep")
        self._prep(prep, 0x0C | zone_1571(track) << 5)
        self.adapter.clock.sleep(0.5)
        stream = self.code.find("1571", "stream")
        self.load(stream)
        self.params(stream, ticks=15, revs=revolutions + 1)
        self.set_clock(2)
        if run is None:
            done = self.stream(stream.entry, (revolutions + 2) * 10527)
        else:
            done = run(stream.entry)
        self.set_clock(1)
        self._prep(prep, port_b & PBSET_BITS)
        self.write(0x60, zero_page)
        self.write(cbm1571.VIA2_PCR, [pcr])
        self.write(PORT_A_1571, [port_a & ~CLOCK_BIT & 0xFF])
        return done

    def _prep(self, prep, pbset):
        self.load(prep)
        self.params(prep, pbset=pbset, side=0, steps=0, stepms=5, settle=20)
        answer = self.call(prep.entries["prep"])
        if answer[0] != 0:
            raise MonitorError(f"device {self.dev}: prep answered A=0x{answer[0]:02x}")

    def _mfm(self, mfm, routine, arg):
        self.write(mfm.params["arg"], bytes([arg]) + bytes(9))
        return self.call(mfm.entries[routine])

    def stream_1581(self, ids, *, run=None):
        """The 1581 Read Address stream of ids IDs (drivecode.md#1581-stream); a StreamRun."""
        mfm = self.code.find("1581", "prep")
        self.load(mfm)
        port_a = self.read(cbm1581.CIA_PRA, 1)[0]
        track = self.call(mfm.entries["sense"])[1]
        self._mfm(mfm, "motor", 1)
        self.adapter.clock.sleep(0.8)
        stream = self.code.find("1581", "stream")
        self.load(stream)
        entries = [(0x00, 1), (0xC8, ids), (0x00, 2)]
        listing = b"".join(bytes([op, 0, 0, rep]) for op, rep in entries) + b"\xff"
        self.write(stream.params["list"], listing)
        self.write(stream.params["tmo"], [20])
        revolutions = sum(rep for _, rep in entries)
        if run is None:
            done = self.stream(stream.entry, (2 + revolutions) * (6250 + 64))
        else:
            done = run(stream.entry)
        self.load(mfm)
        self._mfm(mfm, "motor", 0)
        self._mfm(mfm, "settrk", track)
        now = self.read(cbm1581.CIA_PRA, 1)[0]
        self.write(cbm1581.CIA_PRA, [(now & ~RESTORED_1581 & 0xFF) | (port_a & RESTORED_1581)])
        return done
