"""Error hierarchy (02 §5.1). Every runtime error raised by this package subclasses TAError."""

from __future__ import annotations


class TAError(Exception):
    """Base class for all trading-system errors."""


class ConfigError(TAError):
    """Invalid or unsafe configuration; the process must refuse to start."""


class ClockRegression(TAError):
    """A replay clock was asked to move backwards."""


class CausalityViolation(TAError):
    """A feature carries information from after the decision time (lookahead)."""


class SnapshotInvalid(TAError):
    """A snapshot cannot be built or sent (stale, missing, warm-up incomplete, over budget)."""


class TokenBudgetExceeded(SnapshotInvalid):
    """Serialized state exceeds the 360-token budget (L6)."""


class MalformedReflexResponse(TAError):
    """A Jev response violates the expected typed answer contract."""


class LiveGuardError(TAError):
    """Live order routing was attempted without every live precondition satisfied."""


class KillSwitchError(TAError):
    """The kill switch cannot be armed (path missing / not writable)."""


class ReconciliationMismatch(TAError):
    """Local and venue state disagree."""


class OrderRejected(TAError):
    """The venue (or paper simulator) rejected an order."""


class BackpressureOverflow(TAError):
    """An internal queue overflowed."""


class DataIntegrityError(TAError):
    """A recorded event file failed its integrity check (sha256 / gzip / schema)."""
