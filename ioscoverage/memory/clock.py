"""A common monotonic epoch, including macOS Python 3.9's process-relative timer."""
import time


def monotonic():
    # time.monotonic() on macOS Python <3.10 has a process-local origin.
    # CLOCK_MONOTONIC lets lifecycle events and samples share one host epoch.
    return time.clock_gettime(time.CLOCK_MONOTONIC)
