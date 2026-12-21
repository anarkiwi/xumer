"""Exceptions of the host library (docs/spec/host-api.md#errors)."""


class XumerError(Exception):
    """Base of every xumer error."""


class XumerTimeout(XumerError, TimeoutError):
    """A transfer or command did not complete in time."""

    def __init__(self, message="timeout", partial=b"", lines=None):
        super().__init__(message)
        self.partial = partial
        self.lines = lines


class ResetFailed(XumerTimeout):
    """A reset by state whose boot did not start or finish; failed: (attempt, lines)."""

    def __init__(self, message, lines=None, failed=()):
        super().__init__(message, lines=lines)
        self.failed = failed


class NotSupported(XumerError):
    """A capability is missing or the protocol major differs."""

    def __init__(self, message, identity=None):
        super().__init__(message)
        self.identity = identity


class BusBusy(XumerError):
    """ATN or RESET was held by someone else when the op started."""

    def __init__(self, message, lines=0):
        super().__init__(message)
        self.lines = lines


class Disconnected(XumerError):
    """The device left the bus."""


class InBootloader(XumerError):
    """Only the DFU bootloader is present."""


class Busy(XumerError):
    """The interface is claimed elsewhere or a bulk command is pending."""


class ProtocolError(XumerError):
    """Bad magic, tag mismatch or a malformed reply."""


class Stalled(ProtocolError):
    """The device answered a request with a STALL."""


class ReplayMismatch(XumerError):
    """Replay saw a request that differs from the recording."""


class AdapterNotFound(XumerError, LookupError):
    """No device matched."""


class AccessDenied(XumerError, PermissionError):
    """The operating system refused access to the device."""


class DfuError(XumerError):
    """The bootloader reported an error or misbehaved."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class DriveError(XumerError):
    """A DOS status of 20 or more where the operation needed success."""

    def __init__(self, code, text, track=0, sector=0):
        super().__init__(f"{code:02d}, {text},{track:02d},{sector:02d}")
        self.code = code
        self.text = text
        self.track = track
        self.sector = sector


class DeviceNotPresent(XumerError):
    """No device answered: status no_device."""


class TransferError(XumerError):
    """A transfer failed on the bus: frame, sync_lost, out_underrun or stream_end."""

    def __init__(self, message, partial=b"", status=None):
        super().__init__(message)
        self.partial = partial
        self.status = status


class InDataLost(TransferError):
    """IN packets the adapter sent never reached the host; its status came within the data."""


class SafetyRefused(XumerError, PermissionError):
    """A disk-changing operation without allow_disk_write=True and confirm=True."""
