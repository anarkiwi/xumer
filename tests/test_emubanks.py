"""Exact service boundaries of the capture stream IN banks."""

import pytest

from xumer.constants import BANK_BYTES
from xumer.emubanks import Drain, StreamBanks
from xumer.stream import PAYLOAD


@pytest.mark.parametrize("extra", [-1, 0, 1])
def test_first_reuse(extra):
    # Constant twenty microsecond SRQ byte spacing. RWAL read is six clocks
    # from framing and first commit sixteen clocks from framing.
    spacing = 320
    duration = (PAYLOAD + 1 - BANK_BYTES) * spacing - 10
    banks = StreamBanks(Drain(packet_clocks=duration + extra))
    assert banks.accept(BANK_BYTES, BANK_BYTES * spacing)
    assert banks.accept(PAYLOAD, PAYLOAD * spacing)
    assert banks.batch(PAYLOAD, PAYLOAD * spacing) == 1
    assert banks.accept(PAYLOAD + 1, (PAYLOAD + 1) * spacing) == (extra <= 0)
    if extra > 0:
        assert banks.overrun == banks.acks[0] - extra
    else:
        assert banks.batch(PAYLOAD + 1, (PAYLOAD + 1) * spacing) == BANK_BYTES - 1


def test_resume_after_ack_and_tail():
    banks = StreamBanks(Drain(packet_clocks=500, pause_after=1, pause_clocks=2000))
    assert banks.accept(BANK_BYTES, 10000)
    assert banks.accept(PAYLOAD, 11000)
    assert banks.commits == [10272, 11292]
    assert banks.acks == [10772, 13272]
    assert banks.finish(PAYLOAD, 12000) == 14272
    assert banks.commits[2:] == [12000, 13272]


@pytest.mark.parametrize("args", [(0,), (1, -1), (1, None, 1), (1, 0, -1)])
def test_bad_schedule(args):
    with pytest.raises(ValueError):
        Drain(*args)
