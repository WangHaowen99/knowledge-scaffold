"""Signals shared by queue handlers and parsers running outside the worker."""


class Defer(Exception):
    """Requeue a busy job without consuming an attempt."""

    def __init__(self, delay_s: float = 15.0) -> None:
        super().__init__(f"deferred {delay_s}s")
        self.delay_s = delay_s
