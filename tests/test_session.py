"""Recording a session and replaying it."""

import json
import os
import time

import pytest

from xumer.adapter import Adapter, make_backend
from xumer.constants import Op
from xumer.errors import ProtocolError, ReplayMismatch, XumerTimeout
from xumer.backend import DeviceInfo
from xumer.session import Recorder, RecordingHandle, ReplayBackend, ReplayHandle


def record(backend, path, board):
    with Adapter.open(backend=backend, record=path) as adapter:
        adapter.command(Op.echo, out=b"\x01\x02", in_len=2)
        board.faults.add("drop_status")
        with pytest.raises(XumerTimeout):
            adapter.command(Op.echo)
        board.faults.discard("drop_status")


def test_record_then_replay(backend, board, tmp_path):
    path = tmp_path / "s.jsonl"
    record(backend, path, board)
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert lines[0]["format"] == "xumer-session"
    assert lines[0]["identify"].startswith("58554d52")
    kinds = [line["kind"] for line in lines[1:]]
    assert kinds[:2] == ["open", "ctrl_in"]
    assert "bulk_out" in kinds and lines[-1]["kind"] == "ctrl_in"
    assert any(line.get("error") == "XumerTimeout" for line in lines[1:])
    replay = ReplayBackend(path)
    with Adapter.open(backend=replay, replay=None) as adapter:
        _, status = adapter.command(Op.echo, out=b"\x01\x02", in_len=2)
        assert status.name == "not_supported"
        with pytest.raises(XumerTimeout):
            adapter.command(Op.echo)
    assert replay.finished()
    assert not replay.devices()
    assert not os.path.exists(f"{path}.stacks")


def test_a_session_left_open_replays(backend, tmp_path):
    path = tmp_path / "s.jsonl"
    backend_, close = make_backend(backend, path, None)
    adapter = Adapter.open(backend=backend_)
    adapter.command(Op.echo, out=b"\x01", in_len=1)
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert lines[0]["identify"] is None and lines[-1]["kind"] == "bulk_in"
    replay = ReplayBackend(path)
    with Adapter.open(backend=replay) as replayed:
        assert replayed.command(Op.echo, out=b"\x01", in_len=1)[1].op == Op.echo
    adapter.close()
    close()
    close()
    assert json.loads(path.read_text().splitlines()[0])["identify"].startswith("58554d52")


def test_a_stalled_session_leaves_the_stacks(tmp_path):
    path = tmp_path / "s.jsonl"
    recorder = Recorder(path, stall_s=0.05)
    until = time.monotonic() + 5
    while not os.path.getsize(recorder.stacks_path) and time.monotonic() < until:
        time.sleep(0.05)
    recorder.close()
    stacks = (tmp_path / "s.jsonl.stacks").read_text()
    assert "test_a_stalled_session_leaves_the_stacks" in stacks


def test_replay_mismatch(backend, board, tmp_path):
    path = tmp_path / "s.jsonl"
    record(backend, path, board)
    with Adapter.open(replay=path) as adapter:
        with pytest.raises(ReplayMismatch):
            adapter.command(Op.bus_reset)


def test_replay_rejects_other_files(tmp_path):
    path = tmp_path / "x.jsonl"
    path.write_text('{"format": "other"}\n')
    with pytest.raises(ProtocolError):
        ReplayBackend(path)
    path.write_text('{"format": "xumer-session", "version": 9}\n')
    with pytest.raises(ProtocolError):
        ReplayBackend(path)


def test_unknown_error_names_replay_as_base(tmp_path):
    path = tmp_path / "x.jsonl"
    open_line = {
        "kind": "open",
        "device": "1209:0001",
        "request": {"vid": 0x1209, "pid": 1, "bus": 1, "address": 2},
        "payload": "",
        "result": "",
        "product": "xumer ZoomFloppy",
    }
    ctrl = {
        "kind": "ctrl_in",
        "device": "1209:0001",
        "request": {
            "bmRequestType": 0xC0,
            "bRequest": 0xA0,
            "wValue": 1,
            "wIndex": 0,
            "wLength": 64,
        },
        "payload": "",
        "error": "SystemExit",
    }
    path.write_text(
        "\n".join(
            json.dumps(x) for x in [{"format": "xumer-session", "version": 1}, open_line, ctrl]
        )
    )
    backend = ReplayBackend(path)
    with pytest.raises(Exception, match="replayed") as caught:
        Adapter.open(backend=backend)
    assert type(caught.value).__name__ == "XumerError"


def test_make_backend_closes_what_it_made(backend, tmp_path):
    usb, close = make_backend(backend, tmp_path / "r.jsonl")
    assert usb.devices() == backend.devices()
    close()
    assert (tmp_path / "r.jsonl").exists()
    assert not backend.closed


class QueuedOnly:
    """A handle whose reads must be queued: a serial read fails, like a stream that overruns."""

    info = DeviceInfo(1, 2, 3, 4)

    def __init__(self, parts, after, error=None):
        self.parts, self.after, self.error = parts, after, error

    def bulk_in(self, endpoint, length, timeout):
        raise XumerTimeout(f"a serial read of {length} from 0x{endpoint:02x} overran the stream")

    def bulk_in_queued(self, endpoint, sizes, after_size, *, inflight, timeout, on_data=None):
        assert (endpoint, inflight > 1, len(sizes), after_size, timeout) == (0x83, True, 3, 16, 1.0)
        for part in self.parts:
            on_data(len(part))
        if self.error is not None:
            raise self.error
        return b"".join(self.parts), self.after


@pytest.mark.parametrize(
    "parts, after, lengths",
    [
        ([b"a" * 64, b"b" * 64, b"c" * 64], None, [64, 64, 64]),
        ([b"a" * 64, b"b" * 32], b"s" * 16, [64, 64, 16]),
    ],
)
def test_recorded_queued_reads_stay_queued_and_replay(tmp_path, parts, after, lengths):
    path = tmp_path / "s.jsonl"
    recorder = Recorder(path)
    handle = RecordingHandle(QueuedOnly(parts, after), recorder)
    seen = []
    got = handle.bulk_in_queued(0x83, [64] * 3, 16, inflight=4, timeout=1.0, on_data=seen.append)
    recorder.close()
    assert got == (b"".join(parts), after)
    assert seen == [len(part) for part in parts]
    lines = [json.loads(line) for line in path.read_text().splitlines()[1:]]
    assert [line["request"]["length"] for line in lines] == lengths
    replay = ReplayBackend(path)
    replayed = ReplayHandle(replay, QueuedOnly.info, None, None)
    assert replayed.bulk_in_queued(0x83, [64] * 3, 16, inflight=4, timeout=1.0)[0] == got[0]
    if after is not None:
        assert replayed.bulk_in(0x83, 16, 1.0) == after
    assert replay.finished()


def test_a_failed_queued_read_is_recorded(tmp_path):
    path = tmp_path / "s.jsonl"
    recorder = Recorder(path)
    handle = RecordingHandle(QueuedOnly([b"a" * 64], None, XumerTimeout("late")), recorder)
    with pytest.raises(XumerTimeout):
        handle.bulk_in_queued(0x83, [64] * 3, 16, inflight=4, timeout=1.0)
    recorder.close()
    (line,) = [json.loads(line) for line in path.read_text().splitlines()[1:]]
    assert line["error"] == "XumerTimeout" and line["request"]["length"] == 64
