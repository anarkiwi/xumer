# Host library

Package `xumer`: Python ≥ 3.12, Linux only, Apache-2.0, installed from
this repository. It talks
to the device through libusb 1.0 via `python-libusb1`. Byte buffers are
`bytes` or numpy `uint8` arrays. Bulk payloads, trace records and stream
parsing are numpy-first, and the decoding loops are numba-compatible. All
constants come from a module generated from `spec/xumer.toml`.

## Layers

| Layer | Objects |
|---|---|
| adapter | `Adapter`, `Identity`, `Caps`, `Lines`, `Trace` |
| IEC | `Iec` (bus ops) |
| DOS | `Dos` (drives, files, sectors, memory, execution) |
| transports | `XB`, `Srq`, `stream` |
| support | `FakeAdapter`, record and replay, errors |

## Adapter

```python
class Adapter:
    @classmethod
    def open(cls, serial: str | None = None, *, raw: bool = False,
             record: str | os.PathLike | None = None,
             replay: str | os.PathLike | None = None,
             backend: "Backend | None" = None,
             timeout: float = 0.5) -> "Adapter": ...
    def __enter__(self) -> "Adapter": ...
    def __exit__(self, *exc) -> None: ...        # close()
    def close(self) -> None: ...

    identity: Identity                           # from identify, read at open
    caps: Caps                                   # enum.IntFlag over [caps]

    def reset_bus(self, *, hold_ms: int = 500,
                  settle: float | None = 30.0) -> ResetResult: ...   # by state (iec.md)
    def lines(self) -> Lines: ...                # raw=True only
    def set_lines(self, assert_: Lines = Lines(0), release: Lines = Lines(0),
                  *, timeout: float | None = None) -> Lines: ...   # raw=True only
    def wait_lines(self, mask: Lines, value: Lines, *, timeout: float) -> Lines: ...  # raw=True only
    def release_time(self, line: Lines, *, hold_us: int = 100,
                     timeout: float | None = None) -> float: ...   # µs; raw=True only
    def sniff(self, duration: float, *, max_bytes: int = 1 << 22,
              progress: Progress | None = None) -> Trace: ...
    def traced(self) -> ContextManager[Trace]: ...  # active trace of ops inside
    def abort(self) -> AbortResult: ...
    def reboot(self) -> None: ...
    def enter_dfu(self) -> None: ...

    iec: Iec
    dos: Dos
    def xb(self) -> XB: ...                      # 1 MHz only
    def srq(self, clock: int = 1) -> Srq: ...
    def srq_stream(self, max_bytes: int, *, timeout: float,
                   progress: Progress | None = None) -> StreamResult: ...
```

- `open` considers only devices that match the ID and product string
  ([usb](usb.md#identifying-the-device)), selects one by USB serial (or
  the only one), claims the interface, sends identify with the library's protocol version, refuses
  any protocol version mismatch, major or minor (`NotSupported`, with the
  device's identity attached so the tool can still flash) and warns on a
  spec digest mismatch. If no application is present but a 03eb:2ff0
  bootloader is, it raises `InBootloader`; if neither is, it raises
  `AdapterNotFound`.
- Discovery rescans the bus for each scan and each open, and never relies
  on udev or hotplug events ([usb](usb.md#discovery-without-udev)). The
  same holds for every wait for a device in `flash` and `verify`.
- `Identity`: protocol (major, minor), firmware (major, minor, patch),
  image kind, board, clock, build id (hex), spec digest, serial,
  dirty flag, reset cause.
- `Lines`: `enum.IntFlag` ATN, CLK, DATA, SRQ, RESET (1 = asserted).
- `close` aborts a running command, releases every line and releases the
  interface.
- One process owns an adapter at a time. A claimed interface raises
  `Busy`. The client allows one outstanding bulk command per adapter.
  A second send raises `Busy` until the status arrives or the caller aborts.
  Use `resync()` after an uncertain transfer to abort and drain stale packets.
- Bulk transfers require compatible endpoint sizes from identify. The client
  checks the unsigned 32-bit lengths and requires enough banks for a timed
  burst. One-shot echo is limited to the advertised bank capacity. Use
  `echo()` for longer payloads, which alternate writes and reads.
- Each method that needs a capability raises `NotSupported` if the bit is
  clear, before sending anything.

The host gives each command one status deadline, including the control
timeout margin. Bulk transfers use asynchronous libusb calls. On timeout,
cancel and bound the wait for return to one more second. Retain any
outstanding transfer until libusb releases it. At open, abort and drain
stale IN packets with bounded reads. Repeat recovery after a status
timeout, mismatched status or short fast write.

## IEC

```python
class Iec:
    def listen(self, dev: int, sa: int | None = None, *, timeout: float | None = None) -> None: ...
    def talk(self, dev: int, sa: int | None = None, *, timeout: float | None = None) -> None: ...
    def unlisten(self, *, timeout=None) -> None: ...
    def untalk(self, *, timeout=None) -> None: ...
    def open(self, dev: int, sa: int, name: bytes = b"", *, timeout=None) -> None: ...
    def close(self, dev: int, sa: int, *, timeout=None) -> None: ...
    def write(self, data: bytes, *, eoi: bool = True, timeout=None) -> int: ...
    def read(self, max_len: int = 65536, *, timeout=None) -> tuple[bytes, bool]: ...  # (data, eoi)
    def atn(self, commands: bytes, *, after: str = "talker", timeout=None) -> None: ...
```

dev 4-30, sa 0-15. `open` and `write` apply the [safety rules](#safety)
when the target is a disk drive's command channel or a write channel.

## DOS helpers

```python
class Dos:
    def drives(self, devices: Iterable[int] = range(8, 31), *, hash_rom: bool = True,
               progress: Progress | None = None, timeout: float | None = None) -> list[DriveInfo]: ...
    def status(self, dev: int, *, timeout=None) -> DosStatus: ...          # code, text, track, sector
    def command(self, dev: int, cmd: str | bytes, *, allow_disk_write: bool = False,
                confirm: bool = False, timeout=None) -> DosStatus: ...
    def directory(self, dev: int, *, timeout=None) -> Directory: ...
    def read_file(self, dev: int, name: str | bytes, *, progress=None, timeout=None) -> bytes: ...
    def read_sector(self, dev: int, track: int, sector: int, *, timeout=None) -> bytes: ...
    def read_d64(self, dev: int, *, progress: Progress | None = None,
                 error_info: bool = True, timeout=None) -> D64Result: ...
    def write_protected(self, dev: int, *, timeout=None) -> bool: ...
    def read_memory(self, dev: int, addr: int, length: int, *, allow_io: bool = False,
                    progress=None, timeout=None) -> bytes: ...
    def write_memory(self, dev: int, addr: int, data: bytes, *, allow_io: bool = False,
                     allow_disk_write: bool = False, confirm: bool = False, timeout=None) -> None: ...
    def write_verified(self, dev: int, addr: int, data: bytes, *, timeout=None) -> None: ...
    def execute(self, dev: int, addr: int, *, timeout=None) -> None: ...
    def upload_and_run(self, dev: int, addr: int, code: bytes, *, entry: int | None = None,
                       timeout=None) -> None: ...
```

- `drives()`: for each device, a presence probe (talk to channel 15, read
  the status to EOI, untalk; see [iec](iec.md#presence)). With `hash_rom`,
  it reads the drive's ROM over memory-read and compares the SHA-256 with
  the digests in `vagrant_moses.roms.DRIVE_ROMS`, reading the top `size`
  bytes ending at 0xFFFF for each candidate size. `DriveInfo`: device,
  status at probe, ROM name or `None`, sha256, model (from the matched ROM,
  else from the drive's 73 power-up text, else `None`).
  Standard IEC memory-read moves a few hundred bytes per second, so a
  16 KiB ROM takes tens of seconds. `progress` reports it. Results are
  cached for the adapter session, keyed by device and the SHA-256 of the
  ROM's last 256 bytes, so later calls take one page read per drive.
- `status`: DOS status codes 0-19 are not errors. 20 and up raise
  `DriveError(code, text)` only where an operation needs success
  (`read_file`, `read_sector`, `command`). `status` itself returns them.
- `directory`: header name, id, entries (blocks, name, type, closed,
  locked), blocks free. Load of `$` on secondary 0, parsed by the layout in
  [directory listing](#directory-listing).
- `read_sector`: opens a `#` buffer and reads one 256-byte sector with the
  DOS block-read user command. Never writes.
- `read_d64`: 1541 and 1571 single-sided images, 35 tracks / 683 sectors.
  Per-sector DOS status gives the error-info table. A 1581 raises
  `NotSupported`.
- `read_memory` and `write_memory` never send a count byte of 13 (0x0D): DOS ends a command string at a carriage return, so `M-R lo hi 13` is read as `M-R lo hi` with the count defaulting to 1. Nor a count of 12, whose reply (12 bytes and a CR) is as long as the status `00, OK,00,00`. A chunk of 12 or 13 bytes is split (11 + the rest).
- A drive can lose a command-channel string: it answers the next talk with its status, and a lost memory-write leaves memory as it was. `read_memory` sends a memory-read again while its reply is not the count's bytes and a CR, up to 3 times in all, then raises `TransferError` with the last reply. `write_verified` writes, reads the range back and writes each chunk that differs again, up to 3 writes of a chunk in all, then raises `TransferError`. Each repeat is a `command lost` event (device, command, and the reply's length or the bytes that differ).
- `read_memory`: memory-read in chunks, none of which crosses a 256-byte
  page boundary: a DOS memory-read advances only the low byte of its
  address, so a chunk that crosses a page reads the start of the same page
  again (found at stage 3 on a 1541: an M-R of 0xC000 for more than 256
  bytes returned page 0xC0 again at 0xC100, while the monitor's R read the
  ROM). `write_memory` chunks follow the same rule. Refuses ranges that touch the
  drive's I/O space unless `allow_io=True`, because reading some I/O
  registers clears their flags:

| Model | Refused without `allow_io` | Devices in it |
|---|---|---|
| 1541 | any address with A15 = 0 and A11 or A12 set | VIA1 0x1800-0x180F, VIA2 0x1C00-0x1C0F, and whatever mirrors the decoding gives them |
| 1571 | 0x0800-0x7FFF | VIA1 select 0x1800-0x1BFF, VIA2 select 0x1C00-0x1FFF, WD1770 select 0x2000-0x3FFF, CIA select 0x4000-0x7FFF |
| 1581 | 0x2000-0x7FFF | 8520A CIA at 0x4000, WD177x 0x6000-0x6003 |

  Sources: 1541 VIA addresses: Commodore 1541 drive memory map
  (<https://sta.c64.org/cbm1541mem.html>) and the 1541 service manual
  (VIA2 UC3 at 0x1C00-0x1C0F); 1571 selects: the decode map of the 1571
  service manual's address selector, which decodes A10 and A12-A15
  (<http://www.zimmers.net/anonftp/pub/cbm/schematics/drives/new/1571/manual/04.html>);
  1581: the 1581 service manual's I/O memory map (8K RAM to 0x1FFF, 8520A
  at 0x4000, WD1770 at 0x6000-0x6003, ROM 0x8000-0xFFFF). nybulah's drive
  code uses the same base addresses. The extent of the 1541's mirrors is
  not in these sources, so its rule refuses every address below 0x8000
  that is outside the RAM pattern, whatever the mirrors are. The 1581 rule
  covers the undecoded gap above its RAM as well.

  The model comes from `drives()`. An unknown model counts as the union.
  The VIA range 0x1800-0x1C0F, read with `allow_io=True`, is the common
  case.
- `write_memory`: RAM only by default (1541/1571 0x0000-0x07FF, 1581
  0x0000-0x1FFF). Other addresses need `allow_io=True`. The DOS job queue
  and its buffers can make the drive write the disk, so writes to the job
  queue (conservatively 0x0000–0x00FF on every model) need
  `allow_disk_write=True, confirm=True`. Refused I/O reads and writes
  raise `SafetyRefused`.
- `execute`: memory-execute at addr. `upload_and_run`: write_verified of
  `code` at `addr`, then execute at `entry` (default `addr`). Uploaded code
  is the caller's responsibility. These two do not inspect it.

- If a directory or file load raises TransferError before the first byte,
  read the error channel. Raise DriveError from that transfer error for
  DOS status ≥ 20, otherwise propagate the transfer error. A silent talker
  after EOI acknowledgement still produces `frame`.
- `D64Result.to_image()` appends the error table when error info was
  requested, including for a clean image.

## Transports

```python
class XB:           # also Srq, same shape; both split into 64-byte bursts
    def open(self, *, timeout: float) -> None: ...       # fast_open
    def close(self, *, timeout: float) -> None: ...      # fast_close
    def read(self, n: int, *, timeout: float, progress=None) -> bytes: ...
    def write(self, data: bytes, *, timeout: float, progress=None) -> None: ...

def stream.parse(raw: np.ndarray | bytes) -> StreamResult: ...
```

- Transports move bytes only. Drive code, command formats and block checks
  belong to the client.
- A failed transfer raises `XumerTimeout` or `TransferError` with
  `.partial` (the bytes moved) and `.status`.
- IN packets the adapter sent can fail to reach the host. When the IN data
  of a command ends short in that command's own status block, or its status
  counts more IN bytes than came, the host raises `InDataLost` with the
  bytes that came and that status, and emits an `in data lost` event (op,
  bytes lost). The status is not read again, so no wait for it expires.
- For a stream end other than done, `srq_stream` raises `TransferError`
  with the parsed result as `.partial`. Drive end names are `done`,
  "no_index_or_timeout" and `atn`. Limit the length to stop early.
  Live libusb queues reads, and so does recording, which records each
  transfer as the serial read a replay makes. Replay and simulation use
  serial reads.
- `StreamResult`: raw bytes, data bytes (`uint8` array), metadata
  positions and values, the terminal status name, the terminal unit's
  counts, and the drive end name. The parser follows
  [transports](transports.md#decoding): whole-array numpy operations, no
  per-byte loop. A missing or inconsistent terminal unit raises
  `ProtocolError`.

## Safety

Disk-changing operations are refused with `SafetyRefused` (a
`PermissionError`) unless the call has both `allow_disk_write=True` and
`confirm=True`. Each call checks before sending its own bytes. A preceding low-level
listen may already have reached the bus. Secondary 1 includes ATN bytes
0x61 and 0xF1. Channel 15 writes undergo DOS command checks.

| Refused without both flags | How it is recognised |
|---|---|
| DOS commands that change a disk | command channel strings starting `N`, `S`, `R`, `C`, `V`, `B-W`, `B-A`, `B-F`, `U2`, `UB`, `M-W` into the job queue, `&` |
| opening a file for writing | `open` name containing `,W`, `,A` or `,M`, a leading `@`, secondary address 1, or a `#` buffer followed by a block-write |
| writes to the job queue | `write_memory` as above |

- Before any allowed disk write, the library reads the drive's
  write-protect sense. If it is protected, it raises
  `DriveError(26, "WRITE PROTECT ON")` without writing. `write_protected()`
  exposes the same check, a memory-read of one byte:

  | Model | Register | Bit | Protected when |
  |---|---|---|---|
  | 1541, 1571 | VIA2 port B, 0x1C00 | 4 | 0 |
  | 1581 | 8520A CIA port B, 0x4001 | 6 (/WPRT) | 0 |

  Sources: 1541: the Commodore 1541 drive memory map ("0 = write protect
  tab covered, disk protected"); 1541 and 1571: nybulah's `drive/track.s`
  (VIA2 PB4, 0 = protected); 1581: nybulah's `drive/mfm.inc` (CIA PB6
  /WPRT in, citing the 1581 service manual and DOS source). The 1581
  service manual's text confirms that write protect reaches the WD1770's
  WPRT pin; the CIA bit is not in its text and is checked at stage 2. The
  read uses `allow_io` internally.
- Every call has a timeout. The defaults come from `[host.defaults]`.
- No silent retries of anything that changes state. Read-only helpers may
  re-read a block only when the caller passes `retries=`.
- Long operations take a `progress` callback, `Callable[[int, int | None],
  None]` (done, total), called at least every `progress_interval_s`.

## Errors

| Exception | Base | When |
|---|---|---|
| `XumerError` | `Exception` | base |
| `XumerTimeout` | `XumerError`, `TimeoutError` | status `timeout`, or no status in time; `.partial` |
| `DriveError(code, text)` | `XumerError` | DOS status ≥ 20 where success was needed |
| `NotSupported` | `XumerError` | capability missing, protocol mismatch, unsupported model |
| `DeviceNotPresent` | `XumerError` | `no_device` |
| `TransferError` | `XumerError` | `frame`, `sync_lost`, `out_underrun`, `stream_end`; `.partial`, `.status` |
| `InDataLost` | `TransferError` | the status counts IN bytes that never came ([transports](#transports)); `.partial`, `.status` |
| `BusBusy` | `XumerError` | `bus_busy`; its message says "bus unpowered: no pull-ups" when the status lines show ATN, CLK and DATA asserted ([hardware](hardware.md#no-pull-ups-on-the-board)) |
| `SafetyRefused` | `XumerError`, `PermissionError` | safety rules |
| `Disconnected` | `XumerError` | the device left the bus (watchdog, unplug, reboot) |
| `InBootloader` | `XumerError` | only 03eb:2ff0 found |
| `Busy` | `XumerError` | interface claimed elsewhere or command pending |
| `ProtocolError` | `XumerError` | bad magic, tag mismatch, malformed reply |
| `Stalled` | `ProtocolError` | the device answered a request with a STALL |
| `AdapterNotFound` | `XumerError`, `LookupError` | no xumer adapter and no bootloader found, or several adapters and no `serial` |
| `AccessDenied` | `XumerError`, `PermissionError` | the device exists but the process may not open it (no udev rule or permission) |
| `DfuError` | `XumerError` | the DFU bootloader reported an error status, or a flash step failed |
| `ReplayMismatch` | `XumerError` | replay saw a request that differs from the recording |

## Record and replay

`Adapter.open(record=path)` writes every USB exchange to a session file.
`Adapter.open(replay=path)` serves a recorded session without hardware.

- Format: JSON lines. The first line is a header: format name
  `xumer-session`, format version 1, library version, spec digest, the
  identify block (hex), and the start time. An open record follows each
  time a device is opened: VID, PID, bus, address, product and serial
  strings. Then one line per exchange: monotonic time offset (s), the
  device it went to (application or bootloader, from the last open
  record), kind (`ctrl_in`, `ctrl_out`, `bulk_out`, `bulk_in`), request
  fields (bRequest, wValue, wIndex, wLength, or endpoint and length),
  payload (hex), and either the result bytes or, for a failed exchange,
  the exception name under `error`. A session that moves between the
  application and the bootloader (a flash) therefore replays.
- Replay matches each request against the next recorded one (kind,
  request fields, OUT payload). Any difference raises `ReplayMismatch`.
  Timing is not reproduced.
- Recording never changes behaviour.
- Flush each exchange immediately. Until close fills in the identify block, its header field is null. An interrupted recording can replay its complete exchanges.
- Memory operations use the command timeout (5 s per IEC operation). On a raw adapter a memory read that fails with CLK held by a drive (CLK asserted on the bus and not among the adapter's outputs) triggers UNTALK and a 100 ms release wait, then reset by state if needed. After a successful read the adapter holds CLK itself, so a drive's CLK is not seen; the next ATN phase ends a drive left talking. Retry a failed read once after clearing the talker. The adapter reports timeout and recovery events to its event callback.
- While no exchange ends for 60 s, write the stack of every thread to `SESSION.stacks` beside the session file, and again every 60 s after. close removes an empty stacks file.

## FakeAdapter

`FakeAdapter` is a `Backend` that runs the device side of this protocol
against a simulated bus of transaction-level drives, so the whole host stack
(framing, status, errors, safety, DOS helpers) runs in tests without
hardware. Contract:

1. **Same backend interface** as the libusb backend: control IN/OUT and
   bulk IN/OUT with timeouts. It answers identify with a configurable
   identity and capability set.
2. **Bus**: DOS-like drives on one simulated IEC bus, at transaction
   level, with synthetic disks and ROM images generated by the tests. Raw
   ops and bus_reset see the adapter's outputs and inputs as in
   [iec](iec.md#lines).
3. **Timed transports** (XB, SRQ, stream) are served by pluggable models
   registered per op. Without a model, the matching capability bits are
   clear. Clients (nybulah) register their own line-level models from
   their side. The fake defines only the plug-in interface:
   `model(op, flags, out_data, in_len, bus) -> (in_data, status)`.
4. **Deterministic**: a virtual clock and a seed. No wall-clock sleeps.
5. **Fault injection**: drop or delay a status, stall OUT, force any status
   code, hold a line, unplug (raises `Disconnected`), watchdog reset, and
   boot into "bootloader" (answers as 03eb:2ff0 with DFU requests
   recorded), so the flash flow is testable.
6. **Trace**: active traces and sniff produce records from the simulated
   bus edges, in the [trace](trace.md) format.

### Client drive models

Use `FakeBoard.full()` for a powered board on a virtual clock. Before
opening the Adapter call `board.register(dev, drive, models)`. The IEC
device implements FakeDrive's reset, open_start, close, receive, unlisten
and talk_bytes methods. Raw lines use FakeIec (held, hung, boot and edge
schedule) shared by all devices. The optional models mapping assigns
timed Op keys to callbacks as above. Timed commands carry no IEC address.
The last registration selects the active mapping. Call `board.select(dev)`
to switch before identification, or between commands on boards with the
same capabilities. IEC addressing remains independent.

A callback returns bytes and an Outcome. seconds advances virtual time
(timeout uses the command deadline), count reports bytes moved, detail
reports bursts or the stream end code, and flags reports status flags.
The callback may change bus.iec.held for the sampled lines. Stream data
includes the terminal unit and counts it in the transfer. Use
`Recording(model)` to retain timed requests, replies and held lines.
`recording.replay()` gives a fresh callback that requires the same op,
flags, OUT bytes, IN budget and initial held lines in order. A mismatch
raises `ReplayMismatch`. Check `replay.complete()` after the last operation
to detect unconsumed events. Replay uses the same IEC fixture
and raw schedule and does not rerun drive code.

## Directory listing

The `$` listing is a BASIC program, but it must be parsed by its fixed
layout, not by searching for quotes or zero bytes: names may contain
quotes, zero bytes and control characters (cursor and delete codes), and an
entry may be named to look like the closing line. Found at stage 2 on a
commercial disk in a 1571: a name with a quote in it, names made of delete
codes, and a 0-block-looking entry named `BLOCKS FREE.` with zero bytes in
its name field. Layout, offsets in bytes:

1. A 2-byte load address.
2. Every line: a 2-byte link, which the drive fills with placeholder
   values (not a length or address), then a 2-byte little-endian line
   number, then text.
3. Header line: text is 0x12, a quote, a 16-byte name field, a quote, a
   space, the 2-byte disk id, a space, the 2-byte DOS type, and 0x00. The
   header name is the 16-byte field with trailing spaces removed.
4. Entry line: 32 bytes in all. The line number is the block count. The
   text is 28 bytes: one to three spaces (fewer for larger block
   counts; values above 999 still get one), the opening quote, the 16-byte
   name field, the
   closing-quote column, the splat column (`*` when not closed), the
   3-letter type, the lock column (`<` when locked), spaces, and 0x00 as
   the last byte. The name is the field up to its first quote, or all 16
   bytes when it has none; bytes after that quote are display text, not
   part of the name. A quote or 0x00 inside the field does not end it.
5. A line is an entry when its first non-space text byte is a quote. The
   first line that is not an entry is the closing line: its line number is
   the blocks free, and it is followed by a 2-byte zero link that ends the
   listing.
6. Names, the header and the id keep every byte as received.

