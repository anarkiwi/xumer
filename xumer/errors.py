"""Exceptions of the host library (docs/spec/host-api.md#errors)."""


class XumerError(Exception):
    """Base of every xumer error."""


class XumerTimeout(XumerError, TimeoutError):
    """A transfer or command did not complete in time."""

    def __init__(self, message="timeout", partial=b""):
        super().__init__(message)
        self.partial = partial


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
    """The interface is claimed elsewhere."""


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
