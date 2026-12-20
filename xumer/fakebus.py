"""The IEC ops of FakeAdapter: a transaction-level bus over FakeDrives, and active traces.

Each op becomes a script of bus steps (ATN, bytes, turnaround, release). The
drives act on the script; a traced op's records are synthesized from it with
the adapter's [iec] values and typical drive timing.
"""

import dataclasses

import numpy as np

from xumer.constants import CLOCK_HZ, IEC, TRACE, UNPOWERED, Lines, Op, Status

US = CLOCK_HZ // 1_000_000
ATN, CLK, DATA = int(Lines.ATN), int(Lines.CLK), int(Lines.DATA)
ACT_CLOCKS = 17
DRIVE_HOLDOFF_US = 30
DRIVE_ATN_US = 30
DRIVE_TURN_US = 30
DRIVE_PREPARE_US = 40
DRIVE_SETUP_US = 20
DRIVE_VALID_US = 60
DRIVE_EOI_HOLD_US = 80
DRIVE_FRAME_US = 20
BYTE_S = 1e-3
DEVICE_MASK = 0x1F
COMMAND_MASK = 0xF0
KIND_SHIFT = 30
EDGE_LINES_SHIFT = 16
EDGE_OUTPUTS_SHIFT = 21
DATA_FROM_BUS = 1 << 8
TIME_EPSILON_S = 1e-9
DATA_EOI = 1 << 9
DATA_ATN = 1 << 10
AFTER_TALKER, AFTER_TURN, AFTER_RELEASE = 0, 1, 2


@dataclasses.dataclass
class Result:
    """What an op did: its status, the bytes it moved, the EOI flag and its script."""

    code: int = Status.ok
    data: bytes = b""
    count: int = 0
    eoi: bool = False
    script: list = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class FakeIec:  # pylint: disable=too-many-instance-attributes
    """The IEC bus as the adapter's inputs see it.

    Unpowered (no drive), the lines in unpowered_lines read asserted whatever
    the adapter does. held lines are asserted by other devices; hung lines
    too, until a bus reset, which hangs the next stick entry, clears them.
    talk_hold lines are held by a drive until UNTALK or a bus reset.
    """

    powered: bool = False
    held: Lines = Lines(0)
    hung: Lines = Lines(0)
    talk_hold: Lines = Lines(0)
    stick: list = dataclasses.field(default_factory=list)
    unpowered_lines: Lines = UNPOWERED
    boot_s: float = 1.2
    boot_clk_s: float = 0.083
    booted_at: float | None = None
    release_clocks: int = 6
    drives: bool = False
    reset_answer: Lines = Lines(0)
    atn_at: float | None = None
    atn_free_s: float = 0.0005
    atn_released_at: float | None = None
    atn_release_s: float = 0.0002
    crosstalk: Lines = Lines(0)
    edges: list = dataclasses.field(default_factory=list)
    devices: dict = dataclasses.field(default_factory=dict)

    def read(self, outputs, now=None):
        """Bus lines for the adapter outputs given, at time now.

        Drives answer ATN with DATA (atn_data) and RESET with reset_answer;
        crosstalk too. After RESET is released (booted_at) the drives hold CLK
        and DATA until boot_clk_s, then DATA until boot_s.
        """
        lines = Lines(outputs) | self.held | self.hung | self.talk_hold | self.booting(now)
        if not self.powered:
            lines |= self.unpowered_lines
        elif self.drives or self.devices:
            lines |= self.atn_data(outputs, now)
            lines |= self.reset_answer if outputs & Lines.RESET else Lines(0)
        if outputs:
            lines |= self.crosstalk
        return lines

    def atn_edge(self, asserted, now):
        """The adapter asserted or released ATN at now."""
        if asserted:
            self.atn_at, self.atn_released_at = now, None
        else:
            self.atn_at, self.atn_released_at = None, now

    def atn_data(self, outputs, now):
        """DATA as DOS's ATN service holds it.

        Under ATN a drive holds DATA while CLK is held and releases it
        atn_free_s after the answer when CLK is free; it leaves ATN service
        atn_release_s after ATN is released.
        """
        if outputs & Lines.ATN:
            since, hold_s = self._since(self.atn_at, now), self.atn_free_s
            if outputs & Lines.CLK:
                return Lines.DATA
        else:
            since, hold_s = self._since(self.atn_released_at, now), self.atn_release_s
        return Lines.DATA if since is not None and since < hold_s else Lines(0)

    @staticmethod
    def _since(at, now):
        """Seconds from at to now, None when either is unknown."""
        return None if None in (at, now) else now - at + TIME_EPSILON_S

    def booting(self, now):
        """The lines the drives hold while they boot, at time now."""
        if now is None or self.booted_at is None or not self.powered:
            return Lines(0)
        if not (self.drives or self.devices):
            return Lines(0)
        since = now - self.booted_at + TIME_EPSILON_S
        if since < self.boot_clk_s:
            return Lines.CLK | Lines.DATA
        return Lines.DATA if since < self.boot_s else Lines(0)

    def changes(self, now):
        """Times after now at which the boot changes the lines."""
        times = []
        if self.booted_at is not None:
            times += [self.booted_at + self.boot_clk_s, self.booted_at + self.boot_s]
        if self.atn_at is not None:
            times.append(self.atn_at + self.atn_free_s)
        if self.atn_released_at is not None:
            times.append(self.atn_released_at + self.atn_release_s)
        return sorted(t for t in times if t > now)


class IecBus:
    """Addressing state of the simulated bus and the drives on it."""

    def __init__(self, iec):
        self.iec = iec
        self.listeners = []
        self.talker = None
        self.role = None

    def drive(self, dev):
        """The drive at dev, or None."""
        return self.iec.devices.get(dev)

    def present(self):
        """Whether any device answers ATN."""
        return bool(self.iec.devices) or self.iec.drives

    def command(self, byte):
        """One command byte under ATN."""
        if byte == IEC["unlisten"]:
            for dev, sa in self.listeners:
                if sa is not None:
                    self.drive(dev).unlisten(sa)
            self.listeners = []
        elif byte == IEC["untalk"]:
            self.talker = None
            self.iec.talk_hold = Lines(0)
        elif byte & ~DEVICE_MASK == IEC["listen"]:
            if self.drive(byte & DEVICE_MASK) is not None:
                self.listeners = [(byte & DEVICE_MASK, None)]
            else:
                self.listeners = []
        elif byte & ~DEVICE_MASK == IEC["talk"]:
            dev = byte & DEVICE_MASK
            self.talker = (dev, None) if self.drive(dev) is not None else None
        else:
            self._secondary(byte)

    def attending(self, byte):
        """Whether a device still listens under ATN after this byte.

        A device not addressed by a LISTEN or TALK stops listening until ATN ends.
        """
        if byte in (IEC["unlisten"], IEC["untalk"]):
            return True
        if byte & ~DEVICE_MASK in (IEC["listen"], IEC["talk"]):
            return self.drive(byte & DEVICE_MASK) is not None
        return True

    def _secondary(self, byte):
        sa = byte & 0x0F
        kind = byte & COMMAND_MASK
        if self.talker is not None and self.talker[1] is None and not self.listeners:
            self.talker = (self.talker[0], sa)
            return
        for index, (dev, _) in enumerate(self.listeners):
            drive = self.drive(dev)
            if kind == IEC["open"]:
                drive.open_start(sa)
            elif kind == IEC["close"]:
                drive.close(sa)
            self.listeners[index] = (dev, sa)

    def receive(self, data):
        """Data bytes to the listeners; whether anyone listened."""
        for dev, sa in self.listeners:
            self.drive(dev).receive(sa, data)
        return bool(self.listeners)


class Ops:
    """Runs the IEC ops against an IecBus; each returns a Result."""

    def __init__(self, bus):
        self.bus = bus

    def _atn(self, result, commands, after):
        if not self.bus.present():
            result.code = Status.no_device
            return False
        result.script.append(("atn",))
        attending = True
        for byte in commands:
            if not attending:
                result.script.append(("release",))
                result.code = Status.no_device
                return False
            result.script.append(("byte", byte, False, False, True))
            self.bus.command(byte)
            attending = self.bus.attending(byte)
        if after == AFTER_TURN:
            if self.bus.talker is None:
                result.script.append(("turn", False))
                result.code = Status.no_device
                return False
            result.script.append(("turn", True))
            self.bus.role = "listener"
        elif after == AFTER_TALKER:
            result.script.append(("stay",))
            self.bus.role = "talker"
        else:
            result.script.append(("release",))
            self.bus.role = "talker"
        return True

    def _send(self, result, data, eoi):
        if not self.bus.listeners:
            result.code = Status.no_device
            return
        self.bus.receive(data)
        for index, byte in enumerate(data):
            last = eoi and index == len(data) - 1
            result.script.append(("byte", byte, False, last, False))
        result.count = len(data)

    def run(self, op, params, out, in_len):
        """The Result of one IEC op."""
        result = Result()
        if op in (Op.iec_listen, Op.iec_talk):
            dev, sa = params
            base = IEC["listen"] if op == Op.iec_listen else IEC["talk"]
            commands = [base + dev] + ([] if sa == 0xFF else [IEC["second"] + sa])
            self._atn(result, commands, AFTER_TALKER if op == Op.iec_listen else AFTER_TURN)
        elif op in (Op.iec_unlisten, Op.iec_untalk):
            byte = IEC["unlisten"] if op == Op.iec_unlisten else IEC["untalk"]
            self._atn(result, [byte], AFTER_RELEASE)
        elif op in (Op.iec_open, Op.iec_close):
            dev, sa = params
            base = IEC["open"] if op == Op.iec_open else IEC["close"]
            if self._atn(result, [IEC["listen"] + dev, base + sa], AFTER_TALKER):
                if op == Op.iec_open and out:
                    self._send(result, out, True)
                if result.code == Status.ok:
                    self._atn(result, [IEC["unlisten"]], AFTER_RELEASE)
        elif op == Op.iec_write:
            self._send(result, out, params[0])
        elif op == Op.iec_read:
            self._read(result, in_len)
        else:
            after = params[0]
            if self._atn(result, list(out), after):
                result.count = len(out)
        if result.code != Status.ok:
            self.bus.role = None
        return result

    def _read(self, result, in_len):
        talker = self.bus.talker
        if talker is None or self.bus.role != "listener":
            result.code = Status.frame
            return
        answer = self.bus.drive(talker[0]).talk_bytes(talker[1], in_len)
        if answer is None:
            result.code = Status.frame
            return
        data, eoi = answer
        result.data, result.count, result.eoi = bytes(data), len(data), eoi and len(data) > 0
        for index, byte in enumerate(data):
            result.script.append(("byte", byte, True, eoi and index == len(data) - 1, False))
        if eoi:
            self.bus.talker = (talker[0], talker[1])


def duration(script):
    """Virtual seconds an op's script takes on the bus."""
    return BYTE_S * sum(1 for step in script if step[0] == "byte")


class Synth:  # pylint: disable=too-many-instance-attributes
    """Synthesizes an active trace's EDGE, DATA and TIME records from an op's script."""

    def __init__(self, outputs=0, device=0):
        self.t = 0
        self.outputs = outputs
        self.device = device
        self.edges = []
        self.frame = None
        self.records = [TRACE["kind_time"] << KIND_SHIFT]
        self.wraps = 0
        self.emit(force=True)

    def lines(self):
        """Bus lines now."""
        return (self.outputs | self.device) & 0x1F

    def _time(self, t):
        while t >> 16 > self.wraps:
            self.wraps += 1
            self.records.append(TRACE["kind_time"] << KIND_SHIFT | self.wraps)

    def emit(self, force=False):
        """An EDGE record if the lines or outputs changed."""
        state = (self.lines(), self.outputs)
        if not force and self.edges and self.edges[-1][1:] == state:
            return
        self.edges.append((self.t, *state))
        self._time(self.t)
        self.records.append(
            (self.t & 0xFFFF) | state[0] << EDGE_LINES_SHIFT | state[1] << EDGE_OUTPUTS_SHIFT
        )

    def wait(self, us):
        """Advance time."""
        self.t += int(round(us * US))

    def set(self, outputs=None, device=None):
        """Change the adapter's outputs or the devices' lines, and emit."""
        if outputs is not None:
            self.outputs = outputs
        if device is not None:
            self.device = device
        self.emit()

    def data(self, byte, from_bus, eoi, atn):
        """A DATA record."""
        value = byte | (DATA_FROM_BUS if from_bus else 0) | (DATA_EOI if eoi else 0)
        self.records.append(TRACE["kind_data"] << KIND_SHIFT | value | (DATA_ATN if atn else 0))

    def atn(self):
        """Assert ATN and CLK; the devices answer with DATA."""
        self.set(outputs=ATN | CLK)
        self.wait(DRIVE_ATN_US)
        self.set(device=self.device | DATA)
        self.wait(IEC["talker_ready_delay_us"])
        self.frame = None

    def send(self, byte, eoi, atn):
        """One byte as talker, through its frame handshake."""
        under = ATN if atn else 0
        if self.frame is not None:
            self.t = max(self.t, self.frame + IEC["between_bytes_us"] * US + 1)
        self.set(outputs=under)
        self.wait(DRIVE_HOLDOFF_US)
        self.set(device=self.device & ~DATA)
        if eoi:
            self.wait(IEC["eoi_detect_us"])
            self.set(device=self.device | DATA)
            self.wait(DRIVE_EOI_HOLD_US)
            self.set(device=self.device & ~DATA)
        self.t += ACT_CLOCKS
        self.set(outputs=under | CLK)
        self.cells(
            "outputs",
            byte,
            under,
            IEC["talker_bit_setup_us"],
            IEC["talker_data_valid_us"],
            IEC["talker_data_setup_us"],
        )
        self.wait(DRIVE_FRAME_US)
        self.set(device=self.device | DATA)
        self.frame = self.t
        self.data(byte, False, eoi, atn)

    def cells(
        self, field, byte, base, setup_us, valid_us, data_us=None
    ):  # pylint: disable=too-many-arguments
        """Eight bit cells driven on field (outputs: the adapter; device: a drive).

        With data_us, CLK is asserted with DATA released for setup_us, then
        DATA is written data_us before the CLK release.
        """
        for bit in range(8):
            value = base | CLK | (0 if byte >> bit & 1 else DATA)
            if data_us is not None:
                self.set(**{field: base | CLK})
                self.wait(setup_us)
            self.set(**{field: value})
            self.wait(setup_us if data_us is None else data_us)
            self.set(**{field: getattr(self, field) & ~CLK})
            self.wait(valid_us)
            self.set(**{field: base | CLK})

    def receive(self, byte, eoi):
        """One byte as listener from a drive talker."""
        self.wait(DRIVE_PREPARE_US)
        self.set(device=self.device & ~CLK)
        self.t += ACT_CLOCKS
        self.set(outputs=self.outputs & ~DATA)
        if eoi:
            self.wait(IEC["eoi_detect_us"])
            self.set(outputs=self.outputs | DATA)
            self.wait(IEC["eoi_ack_hold_us"])
            self.set(outputs=self.outputs & ~DATA)
        self.wait(DRIVE_SETUP_US)
        self.set(device=CLK)
        self.cells("device", byte, 0, DRIVE_SETUP_US, DRIVE_VALID_US)
        self.t += ACT_CLOCKS
        self.set(outputs=self.outputs | DATA)
        self.data(byte, True, eoi, False)
        self.wait(IEC["listener_ack_gap_us"])

    def end_atn(self, kind, ok=True):
        """Leave ATN: stay talker, turn the bus around, or end a sequence (ATN released,
        CLK held, the devices letting go)."""
        if self.frame is not None:
            self.t = max(self.t, self.frame + IEC["between_bytes_us"] * US + 1)
        if kind == "stay":
            self.set(outputs=CLK)
        elif kind == "release":
            self.set(outputs=CLK)
            self.wait(DRIVE_HOLDOFF_US)
            self.set(device=0)
        else:
            self.set(outputs=CLK | DATA)
            self.set(outputs=DATA)
            self.wait(DRIVE_TURN_US if ok else IEC["turnaround_wait_max_us"])
            self.set(device=CLK if ok else 0)
            if not ok:
                self.set(outputs=0)

    def play(self, script):
        """Every step of a script."""
        for step in script:
            if step[0] == "atn":
                self.atn()
            elif step[0] == "byte":
                _, byte, from_bus, eoi, atn = step
                if from_bus:
                    self.receive(byte, eoi)
                else:
                    self.send(byte, eoi, atn)
            elif step[0] == "turn":
                self.end_atn("turn", step[1])
            else:
                self.end_atn(step[0])

    def finish(self, budget):
        """The records within budget (END included) and whether they overran."""
        self.wait(1)
        self._time(self.t)
        records = self.records
        if len(records) + 1 > budget:
            records = records[: max(budget - 1, 0)] + [end(TRACE["end_overrun"])]
            return np.array(records, dtype="<u4"), True
        return np.array(records + [end(TRACE["end_done"])], dtype="<u4"), False


def end(code):
    """An END record."""
    return TRACE["kind_end"] << KIND_SHIFT | code


def role_outputs(role):
    """The adapter outputs a held role keeps between commands."""
    return CLK if role == "talker" else DATA if role == "listener" else 0
