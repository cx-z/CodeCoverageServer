"""Drain request consumers before releasing an archived round's old dependencies."""

import threading
import time
from contextlib import contextmanager
from functools import wraps
from http import HTTPStatus


DEFAULT_READER_WAIT_SECONDS = 5.0


class ReaderGateError(RuntimeError):
    """A wait failed before obtaining authority to read or delete anything."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def request_reader(method):
    """Lease only an authorized coverage consumer, through its materialized response."""
    @wraps(method)
    def leased(self, *args, **kwargs):
        gate = getattr(getattr(self, 'server', None), 'reader_gate', None)
        if gate is None:
            return method(self, *args, **kwargs)
        try:
            with gate.read():
                return method(self, *args, **kwargs)
        except ReaderGateError as error:
            self.close_connection = True
            self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {'error': error.code}, {'Retry-After': '5'})
    return leased


class RuntimeReaderGate:
    """Writer-preferring barrier shared by HTTP, MCP and lifecycle maintenance.

    Request nesting is thread-local: an MCP tool inside HTTP is one consumer.
    The exclusive owner must enter before acquiring the storage mutation guard.
    """

    def __init__(self, wait_seconds=DEFAULT_READER_WAIT_SECONDS):
        if wait_seconds <= 0:
            raise ValueError('reader wait must be positive')
        self.wait_seconds = wait_seconds
        self._condition = threading.Condition()
        self._local = threading.local()
        self._readers = 0
        self._closing = False

    @contextmanager
    def read(self):
        depth = getattr(self._local, 'depth', 0)
        if not depth:
            with self._condition:
                deadline = time.monotonic() + self.wait_seconds
                while self._closing:
                    self._wait(deadline, 'reader_maintenance_busy')
                self._readers += 1
                self._local.registered = True
        self._local.depth = depth + 1
        try:
            yield
        finally:
            self._local.depth -= 1
            if not depth:
                with self._condition:
                    if self._local.registered:
                        self._readers -= 1
                        self._local.registered = False
                    self._condition.notify_all()

    @contextmanager
    def suspend_for_repository_repair(self):
        """A Build repair waits without old-data access; registration rechecks intake afterward.

        Releasing this request's lease avoids waiting on the serial repository
        owner while that same owner waits for request consumers to drain.
        """
        depth=getattr(self._local,'depth',0)
        if not depth:
            yield
            return
        self._local.depth=0
        with self._condition:
            self._readers-=1
            self._local.registered=False
            self._condition.notify_all()
        try:
            yield
        finally:
            with self._condition:
                deadline = time.monotonic() + self.wait_seconds
                try:
                    while self._closing:
                        self._wait(deadline, 'reader_maintenance_busy')
                    self._readers+=1
                    self._local.registered=True
                finally:
                    # A timeout unwinds the outer context without decrementing
                    # any consumer or obtaining access to the exclusive window.
                    self._local.depth=depth

    @contextmanager
    def drain(self, cancellation_event=None):
        """Cancel only the wait; never interrupt a destructive exclusive window."""
        with self._condition:
            deadline = time.monotonic() + self.wait_seconds
            while self._closing:
                self._check_cancelled(cancellation_event)
                self._wait(deadline, 'reader_drain_timeout')
            self._closing = True
            try:
                while self._readers:
                    self._check_cancelled(cancellation_event)
                    self._wait(deadline, 'reader_drain_timeout')
                self._check_cancelled(cancellation_event)
            except BaseException:
                self._closing = False
                self._condition.notify_all()
                raise
        try:
            yield
        finally:
            with self._condition:
                self._closing = False
                self._condition.notify_all()

    @staticmethod
    def _check_cancelled(event):
        if event is not None and event.is_set():
            raise RuntimeError('reader_drain_cancelled')

    def _wait(self, deadline, code):
        """A deadline aborts this maintenance attempt; it never expires a live reader."""
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ReaderGateError(code)
        self._condition.wait(min(.1, remaining))
