"""Run actual monitor programs over the emulated bus."""

import os

import numpy as np
import pytest
from vagrant_moses.drive import Drive

from tests.test_emubus import stock_roms
from xumer.drivecode import DriveCode
from xumer.emubus import BOOT_US, RISE_US
from xumer.emufast import EmuFast, start_monitor
from xumer.monitor import BLOCK_MAX, MonitorError, OP_Q, TRANSFER_S


@pytest.mark.skipif(not os.getenv("XUMER_DRIVE_CODE"), reason="set XUMER_DRIVE_CODE")
@pytest.mark.parametrize("model", ["1541", "1571", "1581"])
@pytest.mark.parametrize("rise", [0.0, RISE_US])
def test_monitor(model, rise):
    code = DriveCode.load(os.environ["XUMER_DRIVE_CODE"])
    drive = Drive(model, rise_us=rise, rom=stock_roms()[model], expansion=[(0xC000, 0xE000)])
    drive.run_until((), until_us=BOOT_US)
    monitor = start_monitor(drive, code)
    clocks = (1, 2, 1) if model == "1571" else (monitor.mhz,)
    for clock in clocks:
        monitor.set_clock(clock)
        assert drive.hz == clock * 1000000
        rng = np.random.default_rng(clock)
        for size in (1, 31, 32, 33, 63, 64, 65, 256, BLOCK_MAX):
            address = 0xC000 + (7 * size) % 64
            data = rng.bytes(size)
            monitor.write(address, data)
            assert drive.read(address, size) == data
            assert monitor.read(address, size) == data
        assert not monitor.retries
    monitor.send_command(0, 0, OP_Q)
    monitor.link.handshake()
    assert drive.run_until_halted(int(TRANSFER_S * drive.hz))


def test_missing_monitor():
    drive = Drive("1541", rom=stock_roms()["1541"])
    drive.run_until((), until_us=BOOT_US)
    link = EmuFast(drive, 1)
    with pytest.raises(MonitorError, match="handshake"):
        link.handshake()
    with pytest.raises(MonitorError, match="timeout"):
        link.read(1, timeout=TRANSFER_S)
    assert not any(drive.host_lines.values())
