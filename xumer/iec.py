"""Standard IEC bus operations (docs/spec/iec.md#op-semantics)."""

from xumer import safety
from xumer.constants import IEC, Caps, Op, StatusFlag

DEV_MIN, DEV_MAX = 4, 30
SA_MAX = 15
SA_NONE = 0xFF
READ_MAX = 65536
AFTER = {"talker": 0, "listener": 1, "release": 2}
FLAG_EOI_LAST = 1 << 1
SECOND_WRITE = IEC["second"] + safety.WRITE_SA
OPEN_WRITE = IEC["open"] + safety.WRITE_SA


def check_dev(dev):
    """ValueError unless dev is an IEC device number."""
    if not DEV_MIN <= dev <= DEV_MAX:
        raise ValueError(f"device {dev}: {DEV_MIN}..{DEV_MAX}")


def check_sa(sa, allow_none=False):
    """ValueError unless sa is a secondary address (or None where allowed)."""
    if sa is None and allow_none:
        return
    if sa is None or not 0 <= sa <= SA_MAX:
        raise ValueError(f"secondary address {sa}: 0..{SA_MAX}")


def unguarded(dev):
    """The default write guard: no write-protect check."""
    del dev


class Iec:
    """IEC ops on an adapter; open and write apply the safety rules first.

    guard(dev) runs before an allowed disk write; Adapter sets it to the DOS
    write-protect check.
    """

    def __init__(self, adapter, guard=unguarded):
        self.adapter = adapter
        self.listening = None
        self.guard = guard

    def _run(self, op, params=b"", out=b"", in_len=0, flags=0, timeout=None):
        self.adapter.need(Caps.iec)
        return self.adapter.bus_command(
            op, params=params, out=out, in_len=in_len, flags=flags, timeout=timeout
        )

    def _writable(self, dev, sa, rule):
        if rule is not None:
            self.guard(dev)
            if sa is not None:
                self.listen(dev, sa)

    def listen(self, dev, sa=None, *, allow_disk_write=False, confirm=False, timeout=None):
        """LISTEN dev, then the secondary address; the adapter stays talker."""
        check_dev(dev)
        check_sa(sa, allow_none=True)
        rule = "secondary address 1" if sa == safety.WRITE_SA else None
        safety.check(rule, allow_disk_write, confirm)
        self._run(Op.iec_listen, bytes([dev, SA_NONE if sa is None else sa]), timeout=timeout)
        self.listening = (dev, sa)

    def talk(self, dev, sa=None, *, timeout=None):
        """TALK dev and its secondary address, then turn the bus around."""
        check_dev(dev)
        check_sa(sa, allow_none=True)
        self.listening = None
        self._run(Op.iec_talk, bytes([dev, SA_NONE if sa is None else sa]), timeout=timeout)

    def unlisten(self, *, timeout=None):
        """UNLISTEN; releases ATN and CLK."""
        self.listening = None
        self._run(Op.iec_unlisten, timeout=timeout)

    def untalk(self, *, timeout=None):
        """UNTALK; releases every line."""
        self._run(Op.iec_untalk, timeout=timeout)

    def open(  # pylint: disable=too-many-arguments
        self, dev, sa, name=b"", *, allow_disk_write=False, confirm=False, timeout=None
    ):
        """OPEN dev sa with name, then UNLISTEN."""
        check_dev(dev)
        check_sa(sa)
        name = safety.as_bytes(name)
        rule = safety.write_open(name, sa)
        safety.check(rule, allow_disk_write, confirm)
        self._writable(dev, None, rule)
        self.listening = None
        self._run(Op.iec_open, bytes([dev, sa]), out=name, timeout=timeout)

    def close(self, dev, sa, *, timeout=None):
        """CLOSE dev sa, then UNLISTEN."""
        check_dev(dev)
        check_sa(sa)
        self.listening = None
        self._run(Op.iec_close, bytes([dev, sa]), timeout=timeout)

    def write(self, data, *, eoi=True, allow_disk_write=False, confirm=False, timeout=None):
        """Send data as talker to the current listener; returns the bytes sent."""
        data = bytes(data)
        rule = None
        if self.listening is not None and self.listening[1] == safety.COMMAND_CHANNEL:
            rule = safety.disk_command(data)
        safety.check(rule, allow_disk_write, confirm)
        if rule is not None:
            self._writable(*self.listening, rule)
        flags = FLAG_EOI_LAST if eoi else 0
        _, status = self._run(Op.iec_write, out=data, flags=flags, timeout=timeout)
        return status.count

    def read(self, max_len=READ_MAX, *, timeout=None):
        """Receive as listener until EOI or max_len bytes; (data, eoi)."""
        if not 1 <= max_len <= READ_MAX:
            raise ValueError(f"max_len 1..{READ_MAX}")
        data, status = self._run(Op.iec_read, in_len=max_len, timeout=timeout)
        return data, bool(status.flags & StatusFlag.eoi)

    def atn(
        self, commands, *, after="talker", allow_disk_write=False, confirm=False, timeout=None
    ):  # pylint: disable=too-many-arguments
        """Send command bytes under ATN; then stay talker, turn around, or release."""
        commands = bytes(commands)
        if after not in AFTER:
            raise ValueError(f"after: one of {', '.join(AFTER)}")
        if not commands:
            raise ValueError("at least one command byte")
        writes = SECOND_WRITE in commands or OPEN_WRITE in commands
        safety.check("secondary address 1" if writes else None, allow_disk_write, confirm)
        self.listening = None
        self._run(Op.iec_atn, bytes([AFTER[after]]), out=commands, timeout=timeout)
