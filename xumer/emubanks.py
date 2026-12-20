"""Double-banked SRQ stream IN endpoint. Times are adapter clocks from go."""

from dataclasses import dataclass

from xumer import stream
from xumer.constants import BANK_BYTES, CLOCK_HZ, USB
from xumer.spec import SPEC

# Full-speed token, DATA, handshake and turnarounds (nybulah simsrq.USB_PACKET_US).
_PACKET_BITS = 35 + (8 + 8 + 8 * BANK_BYTES + 16 + 3) + 19 + 15
PACKET_CLOCKS = -(-_PACKET_BITS * CLOCK_HZ // 12_000_000)
_FRAME = SPEC["derived"]["srq"]["f8"]["stream_frame_check_clocks"][0]
# fast.S, xt_srq_stream_frame to completion of the corresponding LDS or STS.
CHECK = _FRAME + 6
HALF = _FRAME + 16
FULL = _FRAME + 36


@dataclass(frozen=True)
class Drain:
    """One IN transaction per packet_clocks. Pause after N ACKs until stop or for a duration."""

    packet_clocks: int = PACKET_CLOCKS
    pause_after: int | None = None
    pause_clocks: int | None = None

    def __post_init__(self):
        if self.packet_clocks < 1 or (self.pause_after is not None and self.pause_after < 0):
            raise ValueError("expected positive packet duration and nonnegative packet count")
        if self.pause_clocks is not None and (self.pause_clocks < 0 or self.pause_after is None):
            raise ValueError("pause duration requires a packet count and nonnegative duration")


class StreamBanks:
    """FIFO bank commits and scheduled host ACKs, including the untimed tail."""

    def __init__(self, drain):
        self.drain = drain
        self.commits = []
        self.acks = []
        self.overrun = None
        self._ready = 0

    def _service(self, resume=None):
        while len(self.acks) < len(self.commits):
            index = len(self.acks)
            if index == self.drain.pause_after:
                if self.drain.pause_clocks is None:
                    if resume is None:
                        break
                    self._ready = max(self._ready, resume)
                else:
                    self._ready += self.drain.pause_clocks
            self._ready = max(self._ready, self.commits[index]) + self.drain.packet_clocks
            self.acks.append(self._ready)

    def _available(self):
        reuse = len(self.commits) - USB["banks"]
        if reuse < 0:
            return 0
        return self.acks[reuse] if reuse < len(self.acks) else None

    def batch(self, count, mark):
        """Maximum safe next native chunk, including at most one potentially lost byte."""
        offset = count % stream.PAYLOAD
        free = self._available()
        if free is None or free > mark + CHECK:
            return 1
        return (BANK_BYTES if offset < BANK_BYTES else stream.PAYLOAD) - offset

    def accept(self, count, mark):
        """Check the final byte of a bounded batch and hand off completed banks."""
        free = self._available()
        if free is None or free > mark + CHECK:
            self.overrun = mark + CHECK
            return False
        offset = count % stream.PAYLOAD
        if offset in (BANK_BYTES, 0):
            self.commits.append(mark + (HALF if offset else FULL))
            self._service()
        return True

    def finish(self, count, at):
        """Resume paused reads and service the remaining unit and terminal banks."""
        self._service(at)
        packets = stream.in_len_for(count) // BANK_BYTES
        while len(self.commits) < packets:
            at = max(at, self._available(), self.commits[-1] if self.commits else 0)
            self.commits.append(at)
            self._service(at)
        return self.acks[-1]
