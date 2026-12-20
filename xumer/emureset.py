"""Board-local RESET conditioning for the native IEC drives (docs/spec/drive-interface.md)."""

import math
from dataclasses import dataclass, replace

SUPPLY = 5.0


@dataclass(frozen=True)
class ResetCircuit:
    """RC node in volts, ohms, microfarads and microseconds.

    An open-collector sink discharges the node through a series resistor
    or directly at a specified current. The input has separate trip points.
    """

    pullup: float
    capacitance: float
    falling: float = 0.8
    rising: float = 1.6
    series: float = 0.0
    sink_amps: float = 0.04

    def __post_init__(self):
        if not (
            0 < self.falling <= self.rising < SUPPLY
            and 0 < self.pullup < math.inf
            and 0 < self.capacitance < math.inf
            and 0 <= self.series < math.inf
            and 0 < self.sink_amps < math.inf
            and self.response(True)[0] < self.falling
        ):
            raise ValueError("invalid reset circuit or unreachable threshold")

    def response(self, asserted):
        """Asymptotic voltage and time constant for a fixed RESET level."""
        if not asserted:
            return SUPPLY, self.pullup * self.capacitance
        if self.series:
            ratio = self.series / (self.series + self.pullup)
            return SUPPLY * ratio, self.pullup * ratio * self.capacitance
        return SUPPLY - self.sink_amps * self.pullup, self.pullup * self.capacitance

    def voltage(self, asserted, initial, elapsed):
        target, tau = self.response(asserted)
        return max(0.0, initial + (initial - target) * math.expm1(-elapsed / tau))

    def delay(self, asserted, initial):
        """Time to the next trip point with RESET held at this level."""
        target, tau = self.response(asserted)
        trip = self.falling if asserted else self.rising
        return tau * math.log((initial - target) / (trip - target))


REFERENCE = {
    "1541": ResetCircuit(4700, 10, falling=1.4, rising=1.4, series=220),
    "1571": ResetCircuit(4700, 47),
    "1581": ResetCircuit(2700, 47),
}


@dataclass(frozen=True)
class ResetState:
    """Capacitor voltages at the last connector edge and pending local trips."""

    at: float
    volts: tuple
    held: frozenset = frozenset()
    events: tuple = ()

    def switch(self, circuits, now, asserted):
        volts = []
        events = []
        for (unit, circuit), initial in zip(circuits.items(), self.volts, strict=True):
            voltage = circuit.voltage(not asserted, initial, now - self.at)
            volts.append(voltage)
            if asserted != (unit in self.held):
                events.append((now + circuit.delay(asserted, voltage), unit))
        return ResetState(now, tuple(volts), self.held, tuple(sorted(events)))

    def trip(self, drives):
        """Hold the native reset pin state until the board releases its CPU."""
        _, unit = self.events[0]
        drive = drives[unit]
        if unit in self.held:
            drive.halted = False
        else:
            drive.reset()
            drive.halted = True
        return replace(self, held=self.held ^ {unit}, events=self.events[1:])
