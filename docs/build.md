# Build, test and flash

## Firmware

The toolchain is pinned in the `Dockerfile`: Alpine's `gcc-avr` 16.2.0,
`avr-libc` 2.3.1 and `binutils-avr` 2.45.1, checked against
`firmware/toolchain.sha256`, and LUFA-210130 (commit `fa2cc3e`) checked by
archive SHA-256.

```sh
docker build --target firmware-out --output artifacts/firmware \
  --build-arg GIT_COMMIT=$(git rev-parse HEAD) \
  --build-arg GIT_DIRTY=$(git diff --quiet HEAD && echo 0 || echo 1) .
```

writes `minimal.hex`, `minimal.elf` and the cycle checker report to
`artifacts/firmware/` (gitignored). The build fails if the image does not fit
the application area, if any instruction addresses the IEC ports
(`tools/portcheck.py`), or if the cycle checker fails (`tools/cyclecheck.py`;
the minimal image has no timed sections).

`firmware/gen/xumer_spec.h` and `xumer/spec.py` are generated from
`spec/xumer.toml` by `python tools/gen_spec.py`; CI fails when they are stale.
`tools/buildinfo.py` writes the build id, dirty flag and firmware version at
build time.

| Source | Role |
|---|---|
| `firmware/src/main.c` | AVR glue: clock, watchdog, timer, LUFA callbacks, DFU jump |
| `firmware/src/usb_poll.c` | LUFA's USB general events, polled with interrupts off |
| `firmware/src/{descriptors,identify,control,command,guards}.c` | portable logic, unit-tested on the host |

## Tests and lint

`docker build --target check .` runs everything CI runs: the spec check,
generator check, black, pylint, `pysayme check --behaviour`, clang-format
(LLVM), the firmware unit tests on the host with a coverage gate, the built
hex's identify block, and pytest with xdist and coverage.

Locally, with `pip install -r requirements-dev.txt` and `pip install -e .`:

```sh
pytest                       # host package and tools, against xumer.fake
make -C firmware test        # portable firmware modules, gcc + gcovr
```

## Host tool

```sh
pip install .
xumer udev --install         # as root: rule for 1209:0001 (xumer) and 03eb:2ff0
xumer identify
xumer flash artifacts/firmware/minimal.hex
xumer flash --enter-only     # to the DFU bootloader
xumer flash --start-only     # back to the application
xumer verify --stage 0 --hex artifacts/firmware/minimal.hex \
  --v14-hex V14.hex --v14-tool TOOL --v14-enter "CMD" --v14-check "CMD"
```

`xumer verify` writes a JSON lines record and a recorded USB session to
`artifacts/`.

### Where to run `xumer verify`

`verify` runs the v14 enter and check commands and `dfu-programmer` itself,
in its own environment, so each must be runnable where `xumer` runs. Run it:

- on the hardware host, after `pip install .`, with the v14 tools and
  `dfu-programmer` installed there; or
- in a container that has the v14 tools and `dfu-programmer` installed in it,
  started with `--privileged -v /dev/bus/usb:/dev/bus/usb`.

Do not pass `docker run ...` as `--v14-enter` or `--v14-check` from inside a
container: the container has no Docker. On the host, wrappers that call
Docker are fine. For example, on the host:

```sh
xumer verify --stage 0 --hex artifacts/firmware/minimal.hex \
  --v14-hex /opt/v14/v14.hex --v14-tool /opt/v14/bin/TOOL \
  --v14-enter "/opt/v14/bin/enter-dfu" --v14-check "/opt/v14/bin/check"
```

The tool rescans USB with a new libusb context at every poll, so it sees
devices re-enumerate without udev, as in a container. Restoring the previous firmware:
[hardware](spec/hardware.md#restore-to-the-previous-firmware).
