"""Shared fixtures: fake boards, images and their hex files."""

import pytest

from tests.helpers import BUILD_A, BUILD_B, image_data, write_hex
from xumer import hexfile
from xumer.fake import FakeBackend, FakeBoard, FakeClock


@pytest.fixture(name="clock")
def fixture_clock():
    return FakeClock()


@pytest.fixture(name="hex_a")
def fixture_hex_a(tmp_path):
    return write_hex(tmp_path / "a.hex", image_data(BUILD_A))


@pytest.fixture(name="hex_b")
def fixture_hex_b(tmp_path):
    return write_hex(tmp_path / "b.hex", image_data(BUILD_B))


@pytest.fixture(name="board")
def fixture_board(clock):
    """A board running build A's minimal image."""
    return FakeBoard(clock, image=hexfile.parse(hexfile.dump(image_data(BUILD_A))))


@pytest.fixture(name="backend")
def fixture_backend(clock, board):
    return FakeBackend(clock, [board])
