"""Fast transports (docs/spec/transports.md): byte movers for drive code a client uploaded."""

from xumer.constants import HOST, Caps, Op

CHUNK_BYTES = HOST["stream_transfer_bytes"]
FLAG_CLK2 = 1 << 0


class Transport:
    """Open, close, and bytes in 64-byte bursts over one transport.

    A failed transfer raises XumerTimeout or TransferError with .partial.
    """

    cap = Caps(0)
    read_op = write_op = Op.fast_open

    def __init__(self, adapter, flags=0):
        adapter.need(self.cap)
        self.adapter = adapter
        self.flags = flags

    def open(self, *, timeout):
        """fast_open: the handshake the drive code starts with."""
        self.adapter.bus_command(Op.fast_open, timeout=timeout)

    def close(self, *, timeout):
        """fast_close: the handshake after the client's quit command."""
        self.adapter.bus_command(Op.fast_close, timeout=timeout)

    def read(self, n, *, timeout, progress=None):
        """n bytes from the drive."""
        if n < 0:
            raise ValueError("n must be at least 0")
        adapter = self.adapter
        pending = adapter.send(self.read_op, flags=self.flags, in_len=n, timeout=timeout)
        data, status, _ = adapter.receive_in(pending, n, chunk=CHUNK_BYTES, progress=progress)
        adapter.checked(status, data)
        return data

    def write(self, data, *, timeout, progress=None):
        """Send data to the drive."""
        data = bytes(data)
        adapter = self.adapter
        pending = adapter.send(self.write_op, flags=self.flags, out_len=len(data), timeout=timeout)
        status = adapter.send_out(pending, data, chunk=CHUNK_BYTES, progress=progress)
        adapter.checked(status, data[: status.count])


class XB(Transport):
    """XB on a 1541 at 1 MHz."""

    cap = Caps.xb
    read_op, write_op = Op.xb_read, Op.xb_write


class Srq(Transport):
    """SRQ on a 1571 (1 or 2 MHz) or 1581 (2 MHz); clock is the drive's MHz."""

    cap = Caps.srq
    read_op, write_op = Op.srq_read, Op.srq_write

    def __init__(self, adapter, clock=1):
        if clock not in (1, 2):
            raise ValueError("clock is 1 or 2 (MHz)")
        super().__init__(adapter, FLAG_CLK2 if clock == 2 else 0)
