"""Dos helpers against fake drives with synthetic disks and ROMs."""

import hashlib

import numpy as np
import pytest

from tests.helpers import drive_board
from xumer import dos as doslib
from xumer import safety
from xumer.adapter import Adapter
from xumer.constants import Lines
from xumer.errors import DriveError, NotSupported, SafetyRefused, TransferError, XumerTimeout
from xumer.fake import FakeBackend
from xumer.fakedrive import FakeDrive, rom_entries, synthetic_disk, synthetic_rom


def opened(clock, board, roms=None):
    adapter = Adapter.open(backend=FakeBackend(clock, [board]), clock=clock)
    adapter.dos.roms = rom_entries() if roms is None else roms
    return adapter


@pytest.fixture(name="board")
def fixture_board(clock):
    return drive_board(clock)


def test_drives_identify_by_rom_and_cache(clock, board):
    with opened(clock, board) as adapter:
        seen = []
        found = adapter.dos.drives(range(7, 12), progress=lambda done, total: seen.append(done))
        assert [(i.device, i.rom, i.model) for i in found] == [
            (8, "dos1571", "1571"),
            (9, "dos1581", "1581"),
            (10, "dos1541", "1541"),
        ]
        assert found[2].sha256 == hashlib.sha256(synthetic_rom("1541").tobytes()).hexdigest()
        assert found[0].status.code == 73 and seen
        reads = board.iec.devices[8].reads
        again = adapter.dos.drives([8])
        assert again[0].rom == "dos1571" and again[0].status.code == 0
        assert board.iec.devices[8].reads - reads == 2


def test_unknown_rom_falls_back_to_the_status_text(clock, board):
    other = {"dos1541": rom_entries(seed=5)["dos1541"]}
    with opened(clock, board, other) as adapter:
        found = adapter.dos.drives([10, 9])
        assert [(i.rom, i.model) for i in found] == [(None, "1541"), (None, "1581")]
        assert found[0].sha256 == hashlib.sha256(synthetic_rom("1541").tobytes()).hexdigest()
        top = board.iec.devices[9].memory[-16384:].tobytes()
        assert found[1].sha256 == hashlib.sha256(top).hexdigest()
        plain = adapter.dos.drives([8], hash_rom=False)
        assert plain[0].sha256 is None and plain[0].model == "1571"


def test_vagrant_moses_drive_roms_end_at_the_top_of_memory():
    roms = doslib.drive_roms()
    assert {name: doslib.rom_model(name) for name in roms} == {
        "dos1541": "1541",
        "dos1571": "1571",
        "dos1581": "1581",
    }
    for rom in roms.values():
        assert rom.base + rom.size == doslib.MEMORY_END and len(bytes.fromhex(rom.sha256)) == 32


def test_model_comes_from_the_matched_rom_name(clock, board):
    roms = {"dos1570": rom_entries()["dos1541"]}
    with opened(clock, board, roms) as adapter:
        found = adapter.dos.drives([10, 8])
        assert [(i.rom, i.model) for i in found] == [("dos1570", "1570"), (None, "1571")]
        assert adapter.dos.models == {10: "1570", 8: "1571"}


def test_status_parse():
    status = doslib.parse_status(b"62, FILE NOT FOUND,00,00\r")
    assert (status.code, status.text, status.ok) == (62, "FILE NOT FOUND", False)
    assert str(status) == "62, FILE NOT FOUND,00,00"
    assert doslib.parse_status(b"00,OK,00,00").ok
    with pytest.raises(DriveError):
        doslib.parse_status(b"garbage")
    assert isinstance(status.error(), DriveError) and status.error().code == 62


def test_directory_and_files(clock, board):
    with opened(clock, board) as adapter:
        listing = adapter.dos.directory(10)
        assert listing.header == b"XUMER 1541" and listing.id == b"X1"
        assert [(e.name, e.blocks, e.type) for e in listing.entries] == [
            (b"HELLO", 3, "PRG"),
            (b"DATA", 12, "PRG"),
            (b"TINY", 1, "PRG"),
        ]
        assert listing.blocks_free == 664 - 16
        drive = board.iec.devices[10]
        assert adapter.dos.read_file(10, "DATA") == drive.disk.files["DATA"]
        with pytest.raises(DriveError, match="FILE NOT FOUND"):
            adapter.dos.read_file(10, "NOPE")


def listing_line(number, text):
    return b"\x01\x01" + number.to_bytes(2, "little") + text + b"\x00"


def entry_line(number, lead, field, closing=b'"', splat=b" ", kind=b"PRG", lock=b" "):
    text = b" " * lead + b'"' + field + closing + splat + kind + lock
    return listing_line(number, text.ljust(27, b" "))


def trick_listing():
    """A listing with every trick host-api.md#directory-listing names."""
    return (
        b"\x01\x04"
        + listing_line(0, b'\x12"TRICKS          " T1 2A')
        + entry_line(3, 3, b'BOOT!"BY SOMEONE', closing=b" ")
        + entry_line(0, 3, b"\x14" * 16)
        + entry_line(0, 3, b'\x14BLOCKS FREE.\x00\x00"', closing=b" ")
        + entry_line(12, 2, b'OPEN"           ', closing=b" ", splat=b"*", kind=b"SEQ")
        + entry_line(1234, 1, b'LOCK""\x00         ', closing=b" ", kind=b"USR", lock=b"<")
        + listing_line(321, b"BLOCKS FREE.             ")
        + b"\x00\x00"
    )


def test_directory_parser_uses_the_fixed_layout():
    listing = doslib.parse_directory(trick_listing())
    assert listing.header == b"TRICKS" and listing.id == b"T1"
    assert [(e.blocks, e.name, e.type, e.closed, e.locked) for e in listing.entries] == [
        (3, b"BOOT!", "PRG", True, False),
        (0, b"\x14" * 16, "PRG", True, False),
        (0, b"\x14BLOCKS FREE.\x00\x00", "PRG", True, False),
        (12, b"OPEN", "SEQ", False, False),
        (1234, b"LOCK", "USR", True, True),
    ]
    assert listing.entries[0].field == b'BOOT!"BY SOMEONE'
    assert listing.blocks_free == 321


@pytest.mark.parametrize(
    "program, message",
    [
        (b"\x01\x08\x00\x00", "no directory header"),
        (trick_listing()[:34], "no closing line"),
        (trick_listing()[:50], "cut short"),
    ],
)
def test_directory_parser_rejects(program, message):
    with pytest.raises(DriveError, match=message):
        doslib.parse_directory(program)


TRICK_FILES = (
    (b"BOOT!\xa0BY SOMEONE", 700),
    (b"\x14" * 16, 1),
    (b"\x14BLOCKS FREE.\x00\x00", 1),
    (b"DATA", 30000),
)


def test_trick_disk_lists_and_reads_the_first_prg(clock):
    disk = synthetic_disk("1571", files=TRICK_FILES)
    board = drive_board(clock, {8: "1571"})
    board.iec.devices[8] = FakeDrive("1571", disk=disk)
    with opened(clock, board) as adapter:
        listing = adapter.dos.directory(8)
        assert [e.name for e in listing.entries] == [
            b"BOOT!",
            b"\x14" * 16,
            b"\x14BLOCKS FREE.\x00\x00",
            b"DATA",
        ]
        assert [e.blocks for e in listing.entries] == [3, 1, 1, 119]
        assert listing.entries[0].field == b'BOOT!"BY SOMEONE'
        assert listing.blocks_free == disk.blocks_free()
        assert adapter.dos.read_file(8, listing.entries[0].name) == disk.files[TRICK_FILES[0][0]]


def test_read_sector_and_errors(clock, board):
    with opened(clock, board) as adapter:
        header = adapter.dos.read_sector(9, 40, 0)
        assert header[4:14] == b"XUMER 1581"
        board.iec.devices[8].errors[(18, 1)] = 23
        with pytest.raises(DriveError) as err:
            adapter.dos.read_sector(8, 18, 1)
        assert (err.value.code, err.value.track, err.value.sector) == (23, 18, 1)
        with pytest.raises(DriveError, match="ILLEGAL"):
            adapter.dos.read_sector(8, 36, 0)


@pytest.mark.parametrize("dev", [8, 10])
def test_dos_sets_density_before_every_job(clock, board, dev):
    drive = board.iec.devices[dev]
    with opened(clock, board) as adapter:
        drive.memory[0x1C00] &= 0x93
        assert adapter.dos.read_sector(dev, 18, 0)[:2] == bytes([18, 1])
        assert drive.memory[0x1C00] & 0x60 == 2 << 5
        adapter.dos.read_sector(dev, 1, 0)
        assert drive.memory[0x1C00] & 0x60 == 3 << 5


@pytest.mark.parametrize("dev", [8, 10])
def test_dos_starts_the_motor_only_when_it_believes_it_stopped(clock, board, dev):
    drive = board.iec.devices[dev]
    with opened(clock, board) as adapter:
        assert drive.memory[0x1C00] & 0x04 == 0
        adapter.dos.read_sector(dev, 18, 0)
        assert (drive.memory[0x1C00] & 0x04, drive.memory[0x3E]) == (0x04, 0)
        drive.memory[0x1C00] &= 0xFB
        with pytest.raises(DriveError) as err:
            adapter.dos.read_sector(dev, 18, 0)
        assert (err.value.code, err.value.track) == (21, 18)
        drive.memory[0x3E] = 0xFF
        assert adapter.dos.read_sector(dev, 18, 0)[:2] == bytes([18, 1])


def test_read_d64(clock, board):
    board.iec.devices[10].errors[(1, 3)] = 21
    with opened(clock, board) as adapter:
        adapter.dos.drives(hash_rom=False, devices=[9, 10])
        ticks = []
        result = adapter.dos.read_d64(10, progress=lambda done, total: ticks.append((done, total)))
        assert result.data == board.iec.devices[10].disk.image()
        assert result.errors[3] == 3 and (result.errors == 1).sum() == 682
        assert result.error_sectors == [(1, 3, 21)]
        assert ticks[-1] == (683, 683)
        assert result.to_image() == result.data + result.errors.tobytes()
        plain = adapter.dos.read_d64(10, error_info=False)
        assert plain.errors is None and plain.to_image() == result.data
        with pytest.raises(NotSupported):
            adapter.dos.read_d64(9)
        board.iec.devices[10].errors[(2, 0)] = 66
        with pytest.raises(DriveError):
            adapter.dos.read_d64(10)


def test_memory_rules(clock, board):
    with opened(clock, board) as adapter:
        dos = adapter.dos
        for dev in (8, 9, 10):
            with pytest.raises(SafetyRefused):
                dos.read_memory(dev, 0x1C00, 1)
        dos.drives([8, 9, 10], hash_rom=False)
        assert dos.read_memory(9, 0x1800, 2) == b"\x00\x00"
        with pytest.raises(SafetyRefused):
            dos.read_memory(9, 0x4000, 1)
        with pytest.raises(SafetyRefused):
            dos.read_memory(10, 0x2800, 1)
        assert dos.read_memory(10, 0x2000, 1) == b"\x00"
        assert dos.read_memory(10, 0x1C00, 1, allow_io=True) == bytes([0x10 | 2 << 5])
        rom = synthetic_rom("1541")
        assert dos.read_memory(10, 0xFF00, 0x100) == rom[-0x100:].tobytes()
        with pytest.raises(ValueError):
            dos.read_memory(10, 0xFFFF, 2)
        with pytest.raises(ValueError):
            dos.write_memory(10, 0xFFFF, b"ab")
        dos.write_memory(9, 0x1F00, bytes(range(40)))
        assert dos.read_memory(9, 0x1F00, 40) == bytes(range(40))
        with pytest.raises(SafetyRefused):
            dos.write_memory(10, 0x1F00, b"x")
        dos.write_memory(10, 0x1C00, b"\x10", allow_io=True)
        with pytest.raises(SafetyRefused):
            dos.write_memory(10, 0x0002, b"\x80")
        dos.write_memory(10, 0x0002, b"\x80", allow_disk_write=True, confirm=True)
        assert board.iec.devices[10].memory[2] == 0x80


def test_write_protect_and_disk_commands(clock):
    board = drive_board(clock, {8: "1541", 9: "1581"})
    board.iec.devices[9] = FakeDrive("1581", write_protected=True)
    with opened(clock, board) as adapter:
        dos = adapter.dos
        with pytest.raises(NotSupported):
            dos.write_protect_register(8)
        dos.drives([8, 9], hash_rom=False)
        assert dos.write_protect_register(9) == (0x4001, 6)
        assert not dos.write_protected(8) and dos.write_protected(9)
        with pytest.raises(SafetyRefused):
            dos.command(8, "N0:NEW,ID")
        assert dos.command(8, "N0:NEW,ID", allow_disk_write=True, confirm=True).ok
        with pytest.raises(DriveError, match="WRITE PROTECT"):
            dos.command(9, "S0:X", allow_disk_write=True, confirm=True)
        with pytest.raises(DriveError, match="WRITE PROTECT"):
            dos.write_memory(9, 0x0000, b"\x80", allow_disk_write=True, confirm=True)
        with pytest.raises(DriveError, match="SYNTAX"):
            dos.command(8, "QX")
        assert dos.command(8, b"I").ok
        with pytest.raises(DriveError, match="73"):
            dos.command(8, "UJ")
    assert b"N0:NEW,ID" in board.iec.devices[8].commands
    assert b"S0:X" not in board.iec.devices[9].commands


def test_execute_and_upload(clock, board):
    with opened(clock, board) as adapter:
        adapter.dos.upload_and_run(8, 0x0600, b"\xea\x60", entry=0x0601)
        adapter.dos.execute(8, 0x0600)
    drive = board.iec.devices[8]
    assert drive.executed == [0x0601, 0x0600]
    assert bytes(drive.memory[0x600:0x602]) == b"\xea\x60"


def test_io_rules_and_safety_tables():
    assert doslib.io_refused("1541", 0x1800, 16)
    assert not doslib.io_refused("1541", 0x0000, 0x800)
    assert not doslib.io_refused("1571", 0x8000, 0x10)
    assert doslib.io_refused(None, 0x2000, 1)
    assert safety.disk_command(b"M-W\x05\x00\x01\x00") == "M-W into the job queue"
    assert safety.disk_command(b"M-W\x00\x06\x01\x00") is None
    assert safety.disk_command(b"M-W") is None
    assert safety.disk_command("b-w 2 0 1 0") == "DOS command B-W"
    assert safety.write_open(b"FILE,S,R", 2) is None
    assert safety.write_open(b"FILE", 15) is None
    assert not safety.check(None, False, False)
    assert safety.check("x", True, True)
    with pytest.raises(SafetyRefused):
        safety.check("x", True, False)


def test_synthetic_disk_layout():
    disk = synthetic_disk("1541", files=(("A", 252), ("B", 253)))
    assert len(disk.image()) == 683 * 256
    assert disk.sector(36, 0) is None and disk.sector(18, 19) is None
    first = disk.sector(17, 0)
    assert first[:2] == bytes([0, 256 - 1])
    image = np.frombuffer(disk.image(), np.uint8)
    assert image.size == disk.model.total() * 256


def test_memory_read_drains_the_trailing_return(clock, board):
    with opened(clock, board) as adapter:
        dos = adapter.dos
        dos._send(8, b"M-R\xff\xbf\x01", 1.0)  # pylint: disable=protected-access
        adapter.iec.talk(8, 15)
        assert adapter.iec.read(1) == (bytes(board.iec.devices[8].memory[0xBFFF:0xC000]), False)
        adapter.iec.untalk()
        with pytest.raises(DriveError, match="unreadable status"):
            dos.status(8)
        assert dos.read_memory(8, 0xBF00, 300) == bytes(board.iec.devices[8].memory[0xBF00:0xC02C])
        assert dos.status(8).code == 73


def test_a_load_that_fails_before_a_byte_reports_the_drive_status(clock, board):
    board.iec.devices[10].errors[(18, 1)] = 21
    board.iec.devices[10].disk.files["EMPTY"] = b""
    with opened(clock, board) as adapter:
        with pytest.raises(DriveError) as err:
            adapter.dos.directory(10)
        assert err.value.code == 21 and isinstance(err.value.__cause__, TransferError)
        with pytest.raises(TransferError) as failed:
            adapter.dos.read_file(10, "EMPTY")
        assert failed.value.status.count == 0 and not failed.value.partial


def test_a_load_that_fails_after_bytes_keeps_them(clock, board, monkeypatch):
    with opened(clock, board) as adapter:
        real = adapter.iec.read
        calls = []

        def flaky(*args, **kwargs):
            calls.append(1)
            if len(calls) > 2:
                raise TransferError("op 0x27: frame", b"xy")
            return real(*args, **kwargs)

        monkeypatch.setattr(adapter.iec, "read", flaky)
        with pytest.raises(TransferError) as err:
            adapter.dos.read_file(10, "DATA")
        assert len(err.value.partial) == 2048 + 2


def test_identify_reads_only_the_named_models_roms(clock, board):
    with opened(clock, board, rom_entries(seed=5)) as adapter:
        dos = adapter.dos
        starts = []
        read = dos.read_memory

        def recorded(dev, addr, length, **kwargs):
            starts.append((dev, addr))
            return read(dev, addr, length, **kwargs)

        dos.read_memory = recorded
        found = dos.drives([10, 8])
        assert [(i.rom, i.model) for i in found] == [(None, "1541"), (None, "1571")]
        assert min(addr for dev, addr in starts if dev == 10) == 0xC000
        assert min(addr for dev, addr in starts if dev == 8) == 0x8000


def test_a_failed_transfer_ends_the_talk_or_listen(clock, board, monkeypatch):
    with opened(clock, board) as adapter:
        iec = adapter.iec
        ended = []
        for name in ("untalk", "unlisten"):
            real = getattr(iec, name)
            monkeypatch.setattr(
                iec,
                name,
                lambda *, timeout=None, real=real, name=name: ended.append(name) or real(),
            )

        def broken(*args, **kwargs):
            raise TransferError("op 0x13: frame", b"x")

        monkeypatch.setattr(iec, "read", broken)
        with pytest.raises(TransferError) as err:
            adapter.dos.status(8)
        assert err.value.partial == b"x" and ended == ["untalk"]
        monkeypatch.setattr(iec, "write", broken)
        with pytest.raises(TransferError):
            adapter.dos.execute(8, 0x0300)
        assert ended == ["untalk", "unlisten"]

        def quiet(*args, **kwargs):
            raise XumerTimeout("op 0x13: timeout")

        monkeypatch.setattr(iec, "read", quiet)
        monkeypatch.setattr(iec, "untalk", quiet)
        with pytest.raises(XumerTimeout):
            adapter.dos.status(8)


def test_read_across_cr_address_page(clock, board):
    drive = board.iec.devices[9]
    with opened(clock, board) as adapter:
        dos = adapter.dos
        dos.models[9] = "1581"
        data = bytes(range(8))
        dos.write_memory(9, 0x0DFC, data)
        assert dos.read_memory(9, 0x0DFC, len(data)) == data
    assert [cmd[5] for cmd in drive.commands if cmd.startswith(b"M-R")] == [1, 1, 1, 1, 4]


def test_memory_chunks_stay_within_a_page(clock, board):
    drive = board.iec.devices[10]
    with opened(clock, board) as adapter:
        dos = adapter.dos
        dos.models[10] = "1541"
        assert dos.read_memory(10, 0xC080, 600) == drive.memory[0xC080 : 0xC080 + 600].tobytes()
        pattern = bytes(range(200))
        dos.write_memory(10, 0x05F0, pattern)
        assert drive.memory[0x05F0 : 0x05F0 + 200].tobytes() == pattern
    spans = []
    for cmd in drive.commands:
        if cmd[:3] in (b"M-R", b"M-W"):
            addr = cmd[3] | cmd[4] << 8
            spans.append((cmd[:3], addr, cmd[5]))
    assert all((addr & 0xFF) + count <= 256 for _, addr, count in spans)
    assert spans[:4] == [
        (b"M-R", 0xC080, 128),
        (b"M-R", 0xC100, 255),
        (b"M-R", 0xC1FF, 1),
        (b"M-R", 0xC200, 216),
    ]
    assert (b"M-W", 0x05F0, 16) in spans and (b"M-W", 0x0600, 32) in spans


def test_memory_chunks_never_count_12_or_13(clock, board):
    drive = board.iec.devices[10]
    drive.command(b"M-R\x00\xc0\x0d")
    assert drive.reply == drive.memory[0xC000:0xC001].tobytes() + b"\r"
    with opened(clock, board) as adapter:
        dos = adapter.dos
        dos.models[10] = "1541"
        assert dos.read_memory(10, 0xC000, 13) == drive.memory[0xC000:0xC00D].tobytes()
        assert dos.read_memory(10, 0xC0F4, 12) == drive.memory[0xC0F4:0xC100].tobytes()
        dos.write_memory(10, 0x0500, bytes(range(1, 14)))
        assert drive.memory[0x0500:0x050D].tobytes() == bytes(range(1, 14))
    spans = [
        (c[:3], c[3] | c[4] << 8, c[5]) for c in drive.commands[1:] if c[:3] in (b"M-R", b"M-W")
    ]
    assert spans == [
        (b"M-R", 0xC000, 11),
        (b"M-R", 0xC00B, 2),
        (b"M-R", 0xC0F4, 11),
        (b"M-R", 0xC0FF, 1),
        (b"M-W", 0x0500, 11),
        (b"M-W", 0x050B, 2),
    ]


def test_fake_drive_memory_read_wraps_within_the_page(board):
    drive = board.iec.devices[10]
    drive.command(b"M-R" + bytes([0xF0, 0xC0, 32]))
    page = drive.memory[0xC000:0xC100]
    assert drive.reply[:32] == page[0xF0:].tobytes() + page[:16].tobytes()


def held_after_reads(dos, iec, hold, fail_first=False):
    """Wrap _read_channel: after each read a drive holds CLK (hold names the FakeIec field);
    a failed first read has released the adapter's outputs, as a failed op does."""
    read, calls = dos._read_channel, []  # pylint: disable=protected-access

    def wrapped(*args, **kwargs):
        calls.append(args)
        if fail_first and len(calls) == 1:
            dos.adapter.abort()
            setattr(iec, hold, Lines.CLK)
            raise XumerTimeout("op 0x2c: timeout")
        data = read(*args, **kwargs)
        if not fail_first:
            setattr(iec, hold, Lines.CLK)
        return data

    dos._read_channel = wrapped  # pylint: disable=protected-access
    return calls


def drives_clk(adapter):
    """CLK asserted on the bus by something other than the adapter."""
    state = adapter.line_state()
    return bool(state.bus & ~state.outputs & Lines.CLK)


@pytest.mark.parametrize(
    "hold, fail_first, cleared_by",
    [
        ("talk_hold", False, None),
        ("hung", False, None),
        ("talk_hold", True, "UNTALK"),
    ],
)
def test_memory_read_clears_a_held_clk(clock, board, hold, fail_first, cleared_by):
    events = []
    with Adapter.open(backend=FakeBackend(clock, [board]), raw=True, clock=clock) as adapter:
        board.iec.powered = True
        adapter.on_event = lambda kind, values: events.append((kind, values))
        calls = held_after_reads(adapter.dos, board.iec, hold, fail_first)
        got = adapter.dos.read_memory(8, 0xFF00, 1)
        assert got == board.iec.devices[8].memory[0xFF00:0xFF01].tobytes()
        assert len(calls) == 1 + fail_first
        assert adapter.line_state().outputs == Lines.CLK
        assert not drives_clk(adapter)
    recovered = [values for kind, values in events if kind == "talker recovered"]
    assert [values["cleared_by"] for values in recovered] == ([cleared_by] if cleared_by else [])
    if cleared_by:
        assert recovered[0]["held"] == "CLK" and recovered[0]["device"] == 8
        assert recovered[0]["error"] is not None


def test_memory_read_that_fails_without_a_held_clk_raises(clock, board):
    with Adapter.open(backend=FakeBackend(clock, [board]), raw=True, clock=clock) as adapter:
        held_after_reads(adapter.dos, board.iec, "held", fail_first=True)
        board.iec.held = Lines(0)
        never = lambda *args, **kwargs: False  # pylint: disable=unnecessary-lambda-assignment
        adapter.dos._clear_talker = never  # pylint: disable=protected-access
        with pytest.raises(XumerTimeout):
            adapter.dos.read_memory(8, 0xFF00, 1)


def recovery_calls(adapter):
    """Record UNTALK and bus reset calls in order."""
    calls = []
    for name, owner, attr in (("untalk", adapter.iec, "untalk"), ("reset", adapter, "reset_bus")):
        real = getattr(owner, attr)

        def spy(*args, _real=real, _name=name, **kwargs):
            calls.append(_name)
            return _real(*args, **kwargs)

        setattr(owner, attr, spy)
    return calls


@pytest.mark.parametrize(
    "hold, expected",
    [
        ("talk_hold", ["untalk"]),
        ("hung", ["untalk", "reset"]),
        (None, ["untalk"]),
    ],
)
def test_failed_read_untalks_before_a_reset(clock, board, hold, expected):
    events = []
    with Adapter.open(backend=FakeBackend(clock, [board]), raw=True, clock=clock) as adapter:
        board.iec.powered = True
        adapter.on_event = lambda kind, values: events.append((kind, values))

        def failing_read(*args, **kwargs):
            del args, kwargs
            if hold:
                setattr(board.iec, hold, Lines.CLK)
            raise XumerTimeout("op 0x2c: timeout")

        adapter.iec.read = failing_read
        calls = recovery_calls(adapter)
        with pytest.raises(XumerTimeout):
            adapter.dos.status(8)
        assert calls == expected
        assert not drives_clk(adapter)
    recovered = [values for kind, values in events if kind == "talker recovered"]
    assert len(recovered) == (hold is not None)
    assert adapter.dos.talkers_cleared == (hold is not None)
    if hold:
        assert recovered[0]["cleared_by"] == ("UNTALK" if len(expected) == 1 else "reset by state")
        assert recovered[0]["error"] == "op 0x2c: timeout" and "address" not in recovered[0]


def test_memory_read_retries_after_its_read_cleared_a_talker(clock, board):
    with Adapter.open(backend=FakeBackend(clock, [board]), raw=True, clock=clock) as adapter:
        board.iec.powered = True
        real, reads = adapter.iec.read, []

        def first_fails(*args, **kwargs):
            reads.append(args)
            if len(reads) == 1:
                board.iec.talk_hold = Lines.CLK
                raise XumerTimeout("op 0x2c: timeout")
            return real(*args, **kwargs)

        adapter.iec.read = first_fails
        calls = recovery_calls(adapter)
        got = adapter.dos.read_memory(8, 0xFF00, 1)
    assert got == board.iec.devices[8].memory[0xFF00:0xFF01].tobytes()
    assert calls[0] == "untalk" and "reset" not in calls
    assert adapter.dos.talkers_cleared == 1


def lost_events(adapter):
    """The values of each "command lost" event the adapter reports."""
    events = []
    adapter.on_event = lambda kind, values: events.append(values) if kind == "command lost" else 0
    return events


@pytest.mark.parametrize("addr, count", [(0xC0FF, 1), (0xC000, 255)])
def test_a_lost_memory_read_is_sent_again(clock, board, addr, count):
    drive = board.iec.devices[10]
    drive.lost = {1}
    drive.set_status(0)
    with opened(clock, board) as adapter:
        events = lost_events(adapter)
        adapter.dos.models[10] = "1541"
        got = adapter.dos.read_memory(10, addr, count)
    assert got == drive.memory[addr : addr + count].tobytes()
    assert [c[:3] for c in drive.commands] == [b"M-R"]
    assert events == [{"device": 10, "command": f"M-R 0x{addr:04x}+{count}", "reply_bytes": 13}]


def test_a_memory_read_lost_every_time_raises(clock, board):
    drive = board.iec.devices[10]
    drive.lost = set(range(1, doslib.MEMORY_TRIES + 1))
    drive.set_status(0)
    with opened(clock, board) as adapter:
        adapter.dos.models[10] = "1541"
        with pytest.raises(TransferError, match="13 bytes") as err:
            adapter.dos.read_memory(10, 0xC000, 4)
    assert err.value.partial == b"00, OK,00,00\r"
    assert not drive.commands


def test_a_lost_memory_write_is_written_again(clock, board):
    drive = board.iec.devices[10]
    code = bytes(range(1, 101))
    drive.lost = {2}
    with opened(clock, board) as adapter:
        events = lost_events(adapter)
        adapter.dos.models[10] = "1541"
        adapter.dos.upload_and_run(10, 0x0500, code)
    assert drive.memory[0x0500:0x0564].tobytes() == code
    assert drive.executed == [0x0500]
    writes = [(c[3] | c[4] << 8, c[5]) for c in drive.commands if c[:3] == b"M-W"]
    assert writes == [(0x0500, 32), (0x0540, 32), (0x0560, 4), (0x0520, 32)]
    assert events == [{"device": 10, "command": "M-W 0x0520+32", "differs": 32}]


def test_a_memory_write_lost_every_time_raises(clock, board):
    drive = board.iec.devices[10]
    drive.lost = set(range(1, 2 * doslib.MEMORY_TRIES, 2))
    with opened(clock, board) as adapter:
        adapter.dos.models[10] = "1541"
        with pytest.raises(TransferError, match="M-W 0x0500"):
            adapter.dos.write_verified(10, 0x0500, b"\x01\x02")
    assert not drive.executed
