"""Fast transports (docs/spec/transports.md): byte movers for drive code a client uploaded."""

from xumer.constants import HOST, Caps, Op

CHUNK_BYTES = HOST["stream_transfer_bytes"]


class XB:
    """XB on a 1541 at 1 MHz: open, close, and bytes in 64-byte bursts.

    A failed transfer raises XumerTimeout or TransferError with .partial.
    """

    def __init__(self, adapter):
        adapter.need(Caps.xb)
        self.adapter = adapter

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
        pending = adapter.send(Op.xb_read, in_len=n, timeout=timeout)
        data, status, _ = adapter.receive_in(pending, n, chunk=CHUNK_BYTES, progress=progress)
        adapter.checked(status, data)
        return data

    def write(self, data, *, timeout, progress=None):
        """Send data to the drive."""
        data = bytes(data)
        adapter = self.adapter
        pending = adapter.send(Op.xb_write, out_len=len(data), timeout=timeout)
        status = adapter.send_out(pending, data, chunk=CHUNK_BYTES, progress=progress)
        adapter.checked(status, data[: status.count])
