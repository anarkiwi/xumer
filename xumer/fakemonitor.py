"""FakeAdapter's drive-code models for stage 3 (docs/spec/drivecode.md).

A MonitorHub serves every timed-transport op for a board's FakeDrives: R,
W, J and Q with the block check, the 1571 clock switch, and the 1571 and
1581 streams over the drive's synthetic disk.
"""

import dataclasses

import numpy as np

from xumer import capture, stream
from xumer.constants import Lines, Op, Status, StatusFlag
from xumer.fake import Outcome
from xumer.fakedrive import VIA2_PORT_B, FakeDrive
from xumer.fakefast import FLAG_CLK2, SRQ, seconds
from xumer.monitor import CLOCK_BIT, CLOCK_SENSE_1571, COMMAND, PORT_A_1571, block_check

OPS = (
    Op.fast_open,
    Op.fast_close,
    Op.xb_read,
    Op.xb_write,
    Op.srq_read,
    Op.srq_write,
    Op.srq_stream,
)
XB_OPS = (Op.xb_read, Op.xb_write)
READS = (Op.xb_read, Op.srq_read)
END_DONE, END_ATN = 0x40, 0x48
NO_2MHZ, PORT_A_KEPT = 0x10, 0x22
WD_TRACK = 39
PBSET_BITS = 0x6C
PARAM_BYTES = {"arg": 10, "list": 16, "buf": 2, "len": 2}
RAM_IO_END = {"1541": 0xC000, "1571": 0x8000, "1581": 0x8000}


def retracted():
    """A transfer the drive never answered."""
    return b"", Outcome(Status.timeout, count=0, flags=int(StatusFlag.retracted))


@dataclasses.dataclass
class Session:  # pylint: disable=too-many-instance-attributes
    """One monitor run on a drive."""

    drive: FakeDrive
    model: str
    transport: str
    mhz: int
    modeled: bool
    port_a: int
    state: str = "ready"
    command: bytes = b""
    addr: int = 0
    left: int = 0
    moved: bytearray = dataclasses.field(default_factory=bytearray)
    response: bytes = b""
    pending: object = None


class MonitorHub:  # pylint: disable=too-many-instance-attributes
    """Drive code for the FakeDrives of one board, from a DriveCode directory.

    models: the drive models it runs a monitor for (others answer
    not_supported). Faults: corrupt wrong checks to send, and the stream
    numbers in overrun_streams end as if the host stopped draining.
    """

    def __init__(self, code, models=("1541", "1571", "1581")):
        self.code = code
        self.models = set(models)
        self.board = None
        self.session = None
        self.streams = 0
        self.overrun_streams = set()
        self.corrupt = 0
        self.wd_track = WD_TRACK

    def attach(self, board):
        """Serve the board's timed-transport ops and watch its drives' memory-execute."""
        self.board = board
        for dev, drive in board.iec.devices.items():
            board.register(dev, drive, dict.fromkeys(OPS, self.model))
            drive.on_execute = self.executed

    @staticmethod
    def _loaded(drive, program):
        """Whether the program's bytes are in drive memory, its parameter bytes aside."""
        mask = np.zeros(drive.memory.size, bool)
        for name, at in program.params.items():
            mask[at : at + PARAM_BYTES.get(name, 1)] = True
        return all(
            np.array_equal(
                np.where(mask[a : a + len(d)], 0, drive.memory[a : a + len(d)]),
                np.where(mask[a : a + len(d)], 0, np.frombuffer(d, np.uint8)),
            )
            for a, d in program.parts()
        )

    def executed(self, drive, addr):
        """A memory-execute: the monitor starts when it is in place at addr."""
        model = drive.model.name
        if not self.code.has(model, "monitor"):
            return
        program = self.code.find(model, "monitor")
        if addr != program.entry or not self._loaded(drive, program):
            return
        port_a = int(drive.memory[PORT_A_1571])
        mhz = 2 if model == "1581" or (model == "1571" and port_a & CLOCK_BIT) else 1
        self.session = Session(drive, model, program.transport, mhz, model in self.models, port_a)
        self.board.iec.held |= Lines.CLK

    def _leave(self):
        session, self.session = self.session, None
        self.board.iec.held &= ~Lines.CLK
        memory = session.drive.memory
        kept = (int(memory[PORT_A_1571]) & ~PORT_A_KEPT) | (session.port_a & PORT_A_KEPT)
        memory[PORT_A_1571] = memory[CLOCK_SENSE_1571] = kept

    def model(self, op, flags, out_data, in_len, bus):
        """The FakeAdapter model interface: (IN data, Outcome)."""
        del bus
        s = self.session
        if s is None:
            return retracted() if op not in (Op.fast_open, Op.fast_close) else (b"", Status.timeout)
        if not s.modeled:
            self._leave()
            return b"", Outcome(Status.not_supported)
        if op in (Op.fast_open, Op.fast_close):
            return self._handshake(op)
        if (op in XB_OPS) != (s.transport == "xb") or bool(flags & FLAG_CLK2) != (s.mhz == 2):
            return retracted()
        if op == Op.srq_stream:
            return self._stream(in_len)
        if op in READS:
            return self._read(op, flags, in_len)
        return self._write(op, flags, bytes(out_data))

    def _handshake(self, op):
        s = self.session
        if s.state != ("ready" if op == Op.fast_open else "closing"):
            return b"", Status.timeout
        if op == Op.fast_open:
            self.board.iec.held &= ~Lines.CLK
            s.state = "idle"
        else:
            self._leave()
        return b"", Outcome()

    def _write(self, op, flags, data):
        s = self.session
        if s.state == "idle" and len(data) == COMMAND.size:
            self._command(data)
        elif s.state == "w_data" and len(data) <= s.left:
            stop = max(0, min(len(data), RAM_IO_END[s.model] - s.addr))
            s.drive.memory[s.addr : s.addr + stop] = np.frombuffer(data[:stop], np.uint8)
            s.addr += len(data)
            s.left -= len(data)
            s.moved += data
            if not s.left:
                self._respond_check(b"W"[0])
        else:
            return retracted()
        return b"", Outcome(count=len(data), seconds=seconds(op, flags, len(data)))

    def _read(self, op, flags, n):
        s = self.session
        if s.state == "r_data" and n <= s.left:
            data = s.drive.memory[s.addr : s.addr + n].tobytes()
            s.addr += n
            s.left -= n
            s.moved += data
            if not s.left:
                self._respond_check(b"R"[0])
        elif s.state == "response" and n == len(s.response):
            data, s.state = s.response, "idle"
        else:
            return retracted()
        return data, Outcome(count=n, seconds=seconds(op, flags, n))

    def _respond_check(self, op):
        s = self.session
        s1, s2 = block_check(s.command, s.moved, op == b"R"[0] and s.transport == "xb")
        if self.corrupt:
            self.corrupt -= 1
            s1 ^= 0xFF
        s.response, s.state = bytes([s1, s2, op]), "response"

    def _command(self, command):
        s = self.session
        addr, length, op = COMMAND.unpack(command)
        s.command, s.moved, s.addr, s.left = command, bytearray(), addr, length
        if op in b"RW":
            if length:
                s.state = "r_data" if op == b"R"[0] else "w_data"
            else:
                self._respond_check(op)
        elif op == b"J"[0]:
            self._call(addr)
        elif op == b"Q"[0]:
            s.state = "closing"
            self.board.iec.held |= Lines.CLK

    def _routine(self, addr):
        drive = self.session.drive
        for program in self.code.programs:
            if program.model != self.session.model or not self._loaded(drive, program):
                continue
            for name, at in program.entries.items():
                if at == addr:
                    return program, name
        return None, None

    def _call(self, addr):
        s = self.session
        program, name = self._routine(addr)
        memory = s.drive.memory
        answer = (0, 0, 0)
        purpose = None if program is None else program.purpose
        if purpose == "clock":
            s.mhz = program.target_mhz
            value = (int(memory[PORT_A_1571]) & ~CLOCK_BIT) | (CLOCK_BIT if s.mhz == 2 else 0)
            memory[PORT_A_1571] = memory[CLOCK_SENSE_1571] = value
        elif purpose == "stream" and (s.model != "1571" or s.mhz == 2):
            s.pending, s.state = program, "streaming"
            return
        elif purpose == "stream":
            answer = (NO_2MHZ, 0, 0)
        elif name == "sense":
            answer = (0, self.wd_track, 0)
        elif name == "prep":
            port = int(memory[VIA2_PORT_B]) & ~PBSET_BITS
            memory[VIA2_PORT_B] = port | int(memory[program.params["pbset"]]) & PBSET_BITS
        elif name == "settrk":
            self.wd_track = int(memory[program.params["arg"]])
        s.response, s.state = bytes(answer), "response"

    def _contents(self, program):
        """(payload, meta, entries started) of the stream the drive would send."""
        s = self.session
        memory = s.drive.memory
        if s.model == "1571":
            disk, track = s.drive.disk, s.drive.track
            sectors = [disk.sector(track, k) for k in range(disk.model.sectors(track))]
            revolution = capture.track_1571(sectors, disk.disk_id.encode("ascii"), track)
            revs = int(memory[program.params["revs"]])
            payload, meta = capture.stream_1571(revolution, revs, len(revolution[0]) // 3, END_DONE)
            return payload, meta, 0
        at, entries = program.params["list"], []
        while memory[at] != 0xFF and len(entries) < 3:
            entries.append((int(memory[at]), int(memory[at + 3])))
            at += 4
        reads = sum(rep & 0x7F for op, rep in entries if op == 0xC8)
        ids = [bytes([self.wd_track, 0, k + 1, 2, 0x5A, 0xA5]) for k in range(reads)]
        payload, meta = capture.stream_1581(entries, ids, END_DONE)
        return payload, meta, len(entries)

    def _stream(self, in_len):
        s = self.session
        if s.state != "streaming":
            return retracted()
        payload, meta, started = self._contents(s.pending)
        end, code = "done", END_DONE
        room = (in_len // stream.UNIT - 1) * stream.PAYLOAD
        overrun = self.streams in self.overrun_streams
        stop = min(room, payload.size // 2) if overrun else room
        self.streams += 1
        if payload.size > stop:
            end = "overrun" if overrun else "truncated"
            payload, meta, code = payload[:stop], meta[:stop], END_ATN
        raw = stream.encode(payload, meta, end)
        s.response, s.state = bytes([code, started, 0]), "response"
        took = payload.size * SRQ["sr_period_cycles"] / 2e6
        return raw, Outcome(
            Status.ok if end == "done" else Status.stream_end,
            count=len(raw),
            detail=stream.ENDS[end],
            seconds=took,
        )
