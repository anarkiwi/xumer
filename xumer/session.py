"""Record and replay of USB sessions (docs/spec/host-api.md#record-and-replay)."""

import datetime
import faulthandler
import itertools
import json
import os
import time

from xumer import __version__, errors
from xumer.backend import CLEAR_HALT, Backend, DeviceInfo, Handle
from xumer.constants import REQUESTS
from xumer.spec import SPEC_DIGEST

FORMAT = "xumer-session"
FORMAT_VERSION = 1
STALL_STACKS_S = 60.0


def _error_name(err):
    return type(err).__name__


def _raise_named(name, message):
    cls = getattr(errors, name, None)
    if not (isinstance(cls, type) and issubclass(cls, errors.XumerError)):
        cls = errors.XumerError
    raise cls(f"replayed: {message}")


class Recorder:
    """Writes exchanges as JSON lines, each flushed as it happens.

    A killed run leaves its session up to the last exchange; close puts the
    identify block, once seen, into the header. While no exchange ends for
    stall_s, every thread's stack goes to the stacks file beside the session.
    """

    def __init__(self, path, clock=time.monotonic, stall_s=STALL_STACKS_S):
        self.path = path
        self.stacks_path = os.fspath(path) + ".stacks"
        self._clock = clock
        self._start = clock()
        self._started = datetime.datetime.now(datetime.UTC).isoformat()
        self._stall_s = stall_s
        self.identify = None
        self._file = open(path, "w", encoding="utf-8")  # pylint: disable=consider-using-with
        self._stacks = open(  # pylint: disable=consider-using-with
            self.stacks_path, "w", encoding="utf-8"
        )
        self._write(self.header())

    def _write(self, line):
        self._file.write(json.dumps(line, sort_keys=True) + "\n")
        self._file.flush()
        faulthandler.dump_traceback_later(self._stall_s, repeat=True, file=self._stacks)

    def add(self, kind, device, request, payload, result, extra=None):
        """Record one exchange; result is bytes, an int count, or an exception."""
        line = dict(extra or {})
        line |= {
            "t": round(self._clock() - self._start, 6),
            "kind": kind,
            "device": device,
            "request": request,
            "payload": bytes(payload).hex(),
        }
        if isinstance(result, BaseException):
            line["error"] = _error_name(result)
            if isinstance(result, errors.XumerTimeout) and result.partial:
                line["partial"] = result.partial.hex()
        elif isinstance(result, int):
            line["result"] = result
        else:
            line["result"] = bytes(result).hex()
        self._write(line)

    def header(self):
        """The first line of the session file."""
        return {
            "format": FORMAT,
            "version": FORMAT_VERSION,
            "library": __version__,
            "spec_digest": SPEC_DIGEST.hex(),
            "identify": self.identify,
            "start": self._started,
        }

    def close(self):
        """Close the session file, with the identify block in its header."""
        if self._file.closed:
            return
        faulthandler.cancel_dump_traceback_later()
        self._file.close()
        self._stacks.close()
        if not os.path.getsize(self.stacks_path):
            os.remove(self.stacks_path)
        if self.identify is None:
            return
        with open(self.path, encoding="utf-8") as handle:
            lines = handle.readlines()
        lines[0] = json.dumps(self.header(), sort_keys=True) + "\n"
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.writelines(lines)


class RecordingHandle(Handle):
    """A handle that records every exchange of the handle it wraps."""

    def __init__(self, inner, recorder):
        self._inner = inner
        self._rec = recorder
        self.info = inner.info

    def _run(self, kind, request, payload, func, *args):
        try:
            result = func(*args)
        except errors.XumerError as err:
            self._rec.add(kind, self.info.ident, request, payload, err)
            raise
        self._rec.add(kind, self.info.ident, request, payload, result)
        return result

    def product(self):
        return self._inner.product()

    def serial(self):
        return self._inner.serial()

    def claim(self, interface=0):
        self._inner.claim(interface)

    def release(self, interface=0):
        self._inner.release(interface)

    def control_in(self, request_type, request, value, index, length, timeout):
        fields = _control_fields(request_type, request, value, index, length)
        result = self._run(
            "ctrl_in",
            fields,
            b"",
            self._inner.control_in,
            *(request_type, request, value, index, length, timeout),
        )
        if request == REQUESTS["identify"] and self._rec.identify is None:
            self._rec.identify = bytes(result).hex()
        return result

    def control_out(self, request_type, request, value, index, data, timeout):
        fields = _control_fields(request_type, request, value, index, len(data))
        args = (request_type, request, value, index, data, timeout)
        return self._run("ctrl_out", fields, data, self._inner.control_out, *args)

    def bulk_in(self, endpoint, length, timeout):
        request = {"endpoint": endpoint, "length": length}
        return self._run("bulk_in", request, b"", self._inner.bulk_in, endpoint, length, timeout)

    def bulk_out(self, endpoint, data, timeout):
        request = {"endpoint": endpoint, "length": len(data)}
        return self._run("bulk_out", request, data, self._inner.bulk_out, endpoint, data, timeout)

    def bulk_in_queued(self, endpoint, sizes, after_size, *, inflight, timeout, on_data=None):
        """The wrapped handle's queued reads, recorded as the serial reads a replay makes.

        A failed read is recorded once, as the first read whose data had not come.
        """
        lengths = []

        def arrived(n):
            lengths.append(n)
            if on_data is not None:
                on_data(n)

        plan = [*sizes, after_size]
        try:
            data, after = self._inner.bulk_in_queued(
                endpoint, sizes, after_size, inflight=inflight, timeout=timeout, on_data=arrived
            )
        except errors.XumerError as err:
            request = {"endpoint": endpoint, "length": plan[len(lengths)]}
            self._rec.add("bulk_in", self.info.ident, request, b"", err)
            raise
        ends = list(itertools.accumulate(lengths))
        reads = [data[end - n : end] for end, n in zip(ends, lengths)]
        if after is not None:
            reads.append(after)
            plan[len(lengths)] = after_size
        for size, part in zip(plan, reads):
            self._rec.add(
                "bulk_in", self.info.ident, {"endpoint": endpoint, "length": size}, b"", part
            )
        return data, after

    def clear_halt(self, endpoint, timeout):
        fields = _control_fields(*CLEAR_HALT, endpoint, 0)
        return self._run("ctrl_out", fields, b"", self._inner.clear_halt, endpoint, timeout)

    def close(self):
        self._inner.close()


def _control_fields(request_type, request, value, index, length):
    return {
        "bmRequestType": request_type,
        "bRequest": request,
        "wValue": value,
        "wIndex": index,
        "wLength": length,
    }


class RecordingBackend(Backend):
    """Wraps a backend and records every device opened through it."""

    def __init__(self, inner, path, clock=time.monotonic):
        self._inner = inner
        self.recorder = Recorder(path, clock)

    def devices(self):
        return self._inner.devices()

    def open(self, info):
        handle = self._inner.open(info)
        request = {"vid": info.vid, "pid": info.pid, "bus": info.bus, "address": info.address}
        try:
            product, serial = handle.product(), handle.serial()
        except errors.XumerError:
            product = serial = None
        extra = {"product": product, "serial": serial}
        self.recorder.add("open", info.ident, request, b"", b"", extra)
        return RecordingHandle(handle, self.recorder)

    def close(self):
        self.recorder.close()


class ReplayBackend(Backend):
    """Serves a recorded session: each request must match the next record."""

    def __init__(self, path):
        with open(path, encoding="utf-8") as handle:
            lines = [json.loads(line) for line in handle if line.strip()]
        if not lines or lines[0].get("format") != FORMAT:
            raise errors.ProtocolError(f"{path}: not a {FORMAT} file")
        if lines[0].get("version") != FORMAT_VERSION:
            raise errors.ProtocolError(f"{path}: unsupported session version")
        self.header = lines[0]
        self._records = lines[1:]
        self._next = 0

    def _peek(self):
        if self._next >= len(self._records):
            return None
        return self._records[self._next]

    def take(self, kind, device, request, payload):
        """The result of the next record, which must match this request."""
        record = self._peek()
        want = {"kind": kind, "device": device, "request": request, "payload": bytes(payload).hex()}
        have = None if record is None else {key: record.get(key) for key in want}
        if have != want:
            raise errors.ReplayMismatch(f"expected {have}, got {want}")
        self._next += 1
        return record

    def devices(self):
        record = self._peek()
        if record is None or record["kind"] != "open":
            return []
        req = record["request"]
        return [DeviceInfo(req["vid"], req["pid"], req["bus"], req["address"])]

    def open(self, info):
        request = {"vid": info.vid, "pid": info.pid, "bus": info.bus, "address": info.address}
        record = self.take("open", info.ident, request, b"")
        return ReplayHandle(self, info, record.get("product"), record.get("serial"))

    def finished(self):
        """Whether every record was replayed."""
        return self._next == len(self._records)


class ReplayHandle(Handle):
    """A device served from a recording."""

    def __init__(self, replay, info, product, serial):
        self._replay = replay
        self.info = info
        self._product = product
        self._serial = serial

    def _result(self, kind, request, payload):
        record = self._replay.take(kind, self.info.ident, request, payload)
        if "error" in record:
            if "partial" in record and record["error"] == "XumerTimeout":
                raise errors.XumerTimeout(
                    f"replayed: {kind} {request}", bytes.fromhex(record["partial"])
                )
            _raise_named(record["error"], f"{kind} {request}")
        result = record["result"]
        return result if isinstance(result, int) else bytes.fromhex(result)

    def product(self):
        return self._product

    def serial(self):
        return self._serial

    def claim(self, interface=0):
        return None

    def release(self, interface=0):
        return None

    def control_in(self, request_type, request, value, index, length, timeout):
        fields = _control_fields(request_type, request, value, index, length)
        return self._result("ctrl_in", fields, b"")

    def control_out(self, request_type, request, value, index, data, timeout):
        fields = _control_fields(request_type, request, value, index, len(data))
        return self._result("ctrl_out", fields, data)

    def bulk_in(self, endpoint, length, timeout):
        return self._result("bulk_in", {"endpoint": endpoint, "length": length}, b"")

    def bulk_out(self, endpoint, data, timeout):
        return self._result("bulk_out", {"endpoint": endpoint, "length": len(data)}, data)

    def clear_halt(self, endpoint, timeout):
        return self._result("ctrl_out", _control_fields(*CLEAR_HALT, endpoint, 0), b"")

    def close(self):
        return None
