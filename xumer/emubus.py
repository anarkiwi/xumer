"""The adapter's standard IEC sequences on emulated drives (docs/spec/iec.md#byte-sequences).

A port of the step list to Python, timed in microseconds from the [iec]
values, driving vagrant-moses drives on one bus. Neither the AVR nor USB is
emulated: each wait sees an edge at the drives' time and acts one sample later.
"""

import dataclasses

from vagrant_moses.drive import Drive, Drives
from vagrant_moses.iec import ATN, CLK, DATA, RESET

from xumer.constants import CLOCK_HZ, HOST, IEC, RISE_CLOCKS
from xumer.emureset import REFERENCE, SUPPLY, ResetState
from xumer.fakebus import ACT_CLOCKS

A, C, D, R = 1 << ATN, 1 << CLK, 1 << DATA, 1 << RESET
CLOCKS_PER_US = CLOCK_HZ // 1_000_000
ACT_US = ACT_CLOCKS / CLOCKS_PER_US
# A read is made one clock after an output written at the same time.
READ_US = 1 / CLOCKS_PER_US
EDGE_US = 1 / 64
RISE_US = RISE_CLOCKS / CLOCKS_PER_US
BUS_FREE_US = 2000
BOOT_US = 3_000_000
SETTLE_US = 200_000
MODELS = {10: "1541", 8: "1571", 9: "1581"}


class BusError(Exception):
    """An op ended with an error status (its name in status)."""

    def __init__(self, status, where):
        super().__init__(f"{status} at {where}")
        self.status = status


@dataclasses.dataclass(frozen=True)
class Timing:  # pylint: disable=too-many-instance-attributes
    """The values the step list runs on, in microseconds; defaults from [iec].

    edge_gap_us is the listener's time from a received CLK edge to its next wait;
    listener_ready_us bounds the talker's wait for listeners to release DATA (the
    command's timeout).
    """

    atn_response_us: float = IEC["atn_response_max_us"]
    ready_delay_us: float = IEC["talker_ready_delay_us"]
    bit_setup_us: float = IEC["talker_bit_setup_us"]
    data_setup_us: float = IEC["talker_data_setup_us"]
    data_valid_us: float = IEC["talker_data_valid_us"]
    frame_ack_wait_us: float = IEC["frame_ack_wait_max_us"]
    between_bytes_us: float = IEC["between_bytes_us"]
    atn_end_us: float = IEC["between_bytes_us"]
    turnaround_us: float = IEC["turnaround_wait_max_us"]
    talker_ready_wait_us: float = IEC["talker_ready_wait_max_ms"] * 1000
    listener_ready_us: float = HOST["dos_command_timeout_s"] * 1e6
    eoi_detect_us: float = IEC["eoi_detect_us"]
    eoi_ack_hold_us: float = IEC["eoi_ack_hold_us"]
    bit_wait_us: float = IEC["bit_wait_max_us"]
    ack_gap_us: float = IEC["listener_ack_gap_us"]
    listener_byte_us: float = IEC["listener_byte_max_us"]
    atn_gap_us: float = IEC["atn_gap_min_us"]
    turn_atn_last: bool = False
    edge_gap_us: float = 0.0


@dataclasses.dataclass(frozen=True)
class Snapshot:
    """One live bus and its native state, including media and pending line events."""

    owner: Drives
    state: bytes
    timing: Timing
    host_gap_us: float
    bus_end: float | None
    talks: int
    t: float
    out: int
    frame: float | None
    edges: tuple
    reset_state: ResetState


class EmuBus:  # pylint: disable=too-many-public-methods
    """The adapter's host side on one bus of emulated drives."""

    def __init__(self, drives, timing=Timing(), host_gap_us=0.0, *, reset_circuits=None):
        self.drives = drives
        self.bus = Drives(list(drives.values()))
        self.timing = timing
        self.host_gap_us = host_gap_us
        self.bus_end = None
        self.talks = 0
        self.t = self.bus.now_us
        self.out = 0
        self.frame = None
        self.edges = []
        overrides = reset_circuits or {}
        if overrides.keys() - drives.keys():
            raise ValueError("reset circuit for absent drive")
        self.circuits = {
            unit: overrides.get(unit, REFERENCE[drive.model]) for unit, drive in drives.items()
        }
        self.reset_state = ResetState(self.t, (SUPPLY,) * len(drives))

    @classmethod
    def build(
        cls,
        roms,
        timing=Timing(),
        models=None,
        host_gap_us=0.0,
        *,
        options=None,
        reset_circuits=None,
    ):
        """Drives of models ({unit: model}) with roms ({model: bytes}), booted;
        host_gap_us between ops and optional Drive keyword arguments per unit.
        reset_circuits overrides the board by unit.
        """
        models = models or MODELS
        options = options or {}
        drives = {
            unit: Drive(model, unit, rom=roms[model], **options.get(unit, {}))
            for unit, model in models.items()
        }
        bus = cls(drives, timing, host_gap_us, reset_circuits=reset_circuits)
        bus.idle(BOOT_US)
        return bus

    def save(self):
        """Take an in-memory checkpoint without advancing the wire schedule."""
        return Snapshot(
            self.bus,
            self.bus.save(),
            self.timing,
            self.host_gap_us,
            self.bus_end,
            self.talks,
            self.t,
            self.out,
            self.frame,
            tuple(self.edges),
            self.reset_state,
        )

    def load(self, snapshot):
        """Rewind both sides of a checkpoint on the originating bus."""
        if snapshot.owner is not self.bus:
            raise ValueError("snapshot belongs to another bus")
        self.bus.load(snapshot.state)
        self.timing, self.host_gap_us = snapshot.timing, snapshot.host_gap_us
        self.bus_end, self.talks = snapshot.bus_end, snapshot.talks
        self.t, self.out, self.frame = snapshot.t, snapshot.out, snapshot.frame
        self.edges[:] = snapshot.edges
        self.reset_state = snapshot.reset_state

    def idle(self, us):
        """Run the drives us microseconds with the host's lines as they are."""
        self.t += us
        self.go()

    def reset(self):
        """bus_reset: RESET held reset_hold_ms, every drive reset, then booted."""
        self.put(R)
        self.idle(IEC["reset_hold_ms"] * 1000)
        self.put(0)
        self.idle(BOOT_US)

    def go(self, until=None):
        """Run the drives up to the host's time, or until, every access before it made."""
        until = self.t if until is None else until
        while self.reset_state.events and self.reset_state.events[0][0] <= until:
            self._advance(self.reset_state.events[0][0])
            self.reset_state = self.reset_state.trip(self.drives)
        self._advance(until)

    def _advance(self, until):
        if until <= self.bus.now_us:
            return
        if len(self.reset_state.held) == len(self.drives):
            cycles = (until - self.bus.now_us) * self.bus[0].hz / 1e6
            self.bus.run(int(cycles))
        else:
            self.bus.run_until((), until_us=until)

    def put(self, low):
        """The adapter's outputs (lines held low) from now."""
        if (low ^ self.out) & R:
            self.go()
            self.reset_state = self.reset_state.switch(self.circuits, self.t, bool(low & R))
        self.bus.set_host_low(low, at_us=self.t)
        self.out = low

    def lines(self, at=None):
        """The lines held low as a read at the host's time (or at) sees them."""
        at = (self.t if at is None else at) + READ_US
        self.go(at)
        return self.bus.lines_low_at(at)

    def edge(self, before, after, mask, low):
        """The first read time in (before, after] at which the lines in mask read low."""
        while after - before > EDGE_US:
            mid = (before + after) / 2
            if self.bus.lines_low_at(mid + READ_US) & mask == low:
                after = mid
            else:
                before = mid
        return after

    def wait(self, mask, low, us, release=False):
        """Wait up to us for the lines in mask to read low; the lines then, or None.

        With release, as lines_wait: the outputs are released first, rise_clocks before the wait.
        """
        if release and self.out:
            self.put(0)
            self.t += RISE_US
        deadline = self.t + us
        seen = self.lines()
        while (seen & mask) != low:
            if self.t >= deadline:
                return None
            self.go()
            events = self.reset_state.events
            stop = min(events[0][0], deadline) if events else deadline
            why = self.bus.run_until(mask, until_us=stop)[0]
            now = min(self.bus.now_us, stop) if why == "changed" else stop
            seen = self.lines(now)
            if (seen & mask) == low:
                now = self.edge(self.t, now, mask, low)
                seen = self.lines(now)
            self.t = now
        self.t += ACT_US
        return seen

    def fail(self, status, where):
        """Release the outputs frame_to_atn_release_us on and raise the status."""
        if self.out:
            self.t += IEC["frame_to_atn_release_us"]
        self.put(0)
        self.bus_end = self.t
        raise BusError(status, where)

    def talker_start(self, atn):
        """Talker start: CLK (and ATN) asserted, a device's DATA, the ready delay."""
        if self.lines() & (A | R) == A | R:
            self.t += BUS_FREE_US
            if self.lines() & (A | R) == A | R:
                raise BusError("bus_busy", "talker start")
        self.put((A if atn else 0) | C)
        if self.wait(D, D, self.timing.atn_response_us) is None:
            self.fail("no_device", "talker start")
        self.t += self.timing.ready_delay_us
        self.frame = None

    def send(self, byte, eoi=False, atn=False):
        """One byte as talker, through its frame ack."""
        timing, under = self.timing, A if atn else 0
        if self.frame is not None:
            self.t = max(self.t, self.frame + timing.between_bytes_us)
        if not self.lines() & D:
            self.fail("no_device", f"byte 0x{byte:02x}")
        self.put(under)
        if self.wait(D, 0, timing.listener_ready_us) is None:
            self.fail("timeout", f"byte 0x{byte:02x} ready")
        if eoi:
            if self.wait(D, D, timing.bit_wait_us) is None:
                self.fail("frame", "EOI acknowledge")
            if self.wait(D, 0, timing.bit_wait_us) is None:
                self.fail("frame", "EOI release")
        self.put(under | C)
        for bit in range(8):
            self.t += timing.bit_setup_us
            self.put(under | C | (0 if byte >> bit & 1 else D))
            self.t += timing.data_setup_us
            self.put(under | (self.out & D))
            self.t += timing.data_valid_us
            self.put(under | C)
        if self.wait(D, D, timing.frame_ack_wait_us) is None:
            self.fail("frame", f"byte 0x{byte:02x} frame ack")
        self.frame = self.t - ACT_US

    def atn(self, data, end):
        """An ATN phase of data, ending with end: "listen", "talk" or "release"."""
        self.t += self.host_gap_us
        if self.bus_end is not None:
            self.t = max(self.t, self.bus_end + self.timing.atn_gap_us)
        self.talker_start(True)
        for byte in data:
            self.send(byte, atn=True)
        self.t = max(self.t, self.frame + self.timing.atn_end_us)
        if end == "listen":
            self.put(C)
        elif end == "release":
            self.put(C)
        else:
            self.turnaround()
        self.frame = None
        self.bus_end = self.t

    def turnaround(self):
        """Talk turnaround: DATA asserted, ATN and CLK released, the device's CLK."""
        if self.timing.turn_atn_last:
            self.put(A | C | D)
            self.put(A | D)
        else:
            self.put(C | D)
        self.put(D)
        if self.wait(C, C, self.timing.turnaround_us) is None:
            self.fail("no_device", "turnaround")

    def write(self, data, eoi=True):
        """iec_write as talker, EOI on the last byte when eoi."""
        self.t += self.host_gap_us
        self.talker_start(False)
        for i, byte in enumerate(data):
            self.send(byte, eoi=eoi and i == len(data) - 1)
        self.bus_end = self.t

    def receive(self):
        """One byte as listener: (byte, eoi)."""
        timing = self.timing
        if self.wait(C, 0, timing.talker_ready_wait_us) is None:
            self.fail("timeout", "talker ready")
        self.put(self.out & ~D)
        eoi = self.wait(C, C, timing.eoi_detect_us) is None
        if eoi:
            self.put(self.out | D)
            self.t += timing.eoi_ack_hold_us
            self.put(self.out & ~D)
        end = self.t + timing.listener_byte_us
        if eoi and self.wait(C, C, timing.bit_wait_us) is None:
            self.fail("frame", "after EOI")
        byte = 0
        for bit in range(8):
            seen = self.edge_wait(0, end)
            if seen is None:
                self.fail("frame", f"bit {bit} release")
            byte |= 0 if seen & D else 1 << bit
            if self.edge_wait(C, end) is None:
                self.fail("frame", f"bit {bit} assert")
        self.put(self.out | D)
        self.t += timing.ack_gap_us
        return byte, eoi

    def edge_wait(self, low, end):
        """A wait for CLK at low within bit_wait_max_us and before end; a seen edge's
        time is kept, then edge_gap_us spent."""
        us = min(self.timing.bit_wait_us, end - self.t)
        seen = None if us <= 0 else self.wait(C, low, us)
        if seen is not None:
            self.edges.append(self.t)
            self.t += self.timing.edge_gap_us
        return seen

    def read(self, limit=256):
        """iec_read as listener to EOI or limit bytes."""
        self.t += self.host_gap_us
        out = bytearray()
        while len(out) < limit:
            byte, eoi = self.receive()
            out.append(byte)
            if eoi:
                break
        self.bus_end = self.t
        return bytes(out)

    def command(self, dev, data):
        """LISTEN dev 15, data with EOI, UNLISTEN."""
        self.atn([IEC["listen"] + dev, IEC["second"] + 15], "listen")
        self.write(data)
        self.atn([IEC["unlisten"]], "release")

    def talk(self, dev, limit=256):
        """TALK dev 15, read to EOI, UNTALK; the bytes."""
        self.talks += 1
        self.atn([IEC["talk"] + dev, IEC["second"] + 15], "talk")
        data = self.read(limit)
        self.atn([IEC["untalk"]], "release")
        return data

    def settled(self):
        """The lines held low after the bus has been left alone a while."""
        self.idle(SETTLE_US)
        return self.lines()
