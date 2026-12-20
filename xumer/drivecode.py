"""A drive code directory from `nybulah drivecode --out DIR` (docs/spec/drivecode.md#the-directory).

The programs are data: loaded where the manifest says, never inspected.
"""

import dataclasses
import hashlib
import json
import pathlib

from xumer.errors import XumerError

MANIFEST = "manifest.json"
FORMAT = 1


class DriveCodeError(XumerError):
    """A drive code directory that is missing, malformed or does not match its manifest."""


@dataclasses.dataclass(frozen=True)
class Segment:
    """File bytes offset to offset + size - 1, loaded at address."""

    address: int
    offset: int
    size: int


@dataclasses.dataclass(frozen=True)
class Program:  # pylint: disable=too-many-instance-attributes
    """One program of the manifest with its bytes."""

    file: str
    data: bytes
    model: str
    transport: str
    clock: tuple
    purpose: str
    load: int
    entry: int
    entries: dict
    segments: tuple
    params: dict
    target_mhz: int | None = None

    def parts(self):
        """(address, bytes) of each segment in load order."""
        return [(s.address, self.data[s.offset : s.offset + s.size]) for s in self.segments]


def _program(directory, item):
    path = directory / item["file"]
    if not path.is_file():
        raise DriveCodeError(f"{path}: missing")
    data = path.read_bytes()
    return program_from_bytes(item, data)


def program_from_bytes(item, data):
    """Validate a manifest row against its program, including in-memory exports."""
    path = item["file"]
    target = item.get("target_mhz")
    if item["purpose"] == "clock" and target not in (1, 2):
        raise DriveCodeError(f"{path}: expected target_mhz 1 or 2")
    digest = hashlib.sha256(data).hexdigest()
    if digest != item["sha256"] or len(data) != item["size"]:
        raise DriveCodeError(f"{path}: sha256 {digest}, {len(data)} bytes: not the manifest's")
    segments = tuple(Segment(s["address"], s["offset"], s["size"]) for s in item["segments"])
    if any(s.offset + s.size > len(data) for s in segments):
        raise DriveCodeError(f"{path}: a segment runs past the file")
    return Program(
        target_mhz=target,
        file=item["file"],
        data=data,
        model=str(item["model"]),
        transport=item["transport"],
        clock=tuple(item["clock"]),
        purpose=item["purpose"],
        load=item["load"],
        entry=item["entry"],
        entries=dict(item["entries"]),
        segments=segments,
        params=dict(item.get("params", {})),
    )


@dataclasses.dataclass(frozen=True)
class DriveCode:
    """Every program of a drive code directory, checked against its manifest."""

    directory: pathlib.Path
    programs: tuple

    @classmethod
    def load(cls, directory):
        """Read and check DIR/manifest.json and every file it names."""
        directory = pathlib.Path(directory)
        try:
            manifest = json.loads((directory / MANIFEST).read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:
            raise DriveCodeError(f"{directory / MANIFEST}: {err}") from err
        if manifest.get("format") != FORMAT:
            raise DriveCodeError(f"{directory / MANIFEST}: format {manifest.get('format')}")
        try:
            programs = tuple(_program(directory, item) for item in manifest["programs"])
        except (KeyError, TypeError) as err:
            raise DriveCodeError(f"{directory / MANIFEST}: malformed: {err}") from err
        return cls(directory, programs)

    def find(self, model, purpose):
        """The first program for model and purpose; DriveCodeError if there is none."""
        for program in self.programs:
            if program.model == model and program.purpose == purpose:
                return program
        raise DriveCodeError(f"no {purpose} program for the {model} in {self.directory}")

    def has(self, model, purpose):
        """Whether find() has a program."""
        try:
            self.find(model, purpose)
        except DriveCodeError:
            return False
        return True
