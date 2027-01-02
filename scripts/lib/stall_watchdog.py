"""Ends the process if a download stops making progress."""

import os
import sys
import threading
import time
from collections.abc import Callable, Hashable

POLL_S = 10


class StallWatchdog:
    """Context manager that exits the process if ``probe`` stays unchanged for ``timeout_s`` seconds.

    For network calls without a timeout of their own: a dead connection blocks
    its thread forever, and a blocked thread cannot be cancelled, so the only
    way out is ending the process. ``probe`` returns any value that changes
    while work gets done; a constant probe makes the timeout a deadline for the
    whole block.
    """

    def __init__(self, label: str, probe: Callable[[], Hashable], timeout_s: float, poll_s: float = POLL_S):
        self.label, self.probe, self.timeout_s, self.poll_s = label, probe, timeout_s, poll_s
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._watch, daemon=True)

    def __enter__(self) -> "StallWatchdog":
        self._thread.start()
        return self

    def __exit__(self, *exc_info) -> None:
        self._done.set()
        self._thread.join()

    def _watch(self) -> None:
        last, changed = self.probe(), time.monotonic()
        while not self._done.wait(self.poll_s):
            current = self.probe()
            if current != last:
                last, changed = current, time.monotonic()
            elif time.monotonic() - changed >= self.timeout_s:
                # stdout, because the caller may have muted stderr.
                print(f"{self.label}: no progress for {self.timeout_s:.0f}s, aborting", file=sys.stdout, flush=True)
                # Not sys.exit: it would only end this thread, and a regular shutdown waits for the blocked ones.
                os._exit(1)
