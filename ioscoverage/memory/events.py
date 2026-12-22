"""Best-effort, bounded stage events. Tools inherit neither this FD nor its environment."""

import contextvars
import functools
import json
import os
import socket
import threading
import time
from .clock import monotonic
import uuid
from contextlib import contextmanager

FD_ENV = 'COVERAGE_MEMORY_STAGE_FD'
TASK_ENV = 'COVERAGE_MEMORY_TASK'
TOKEN_ENV = 'COVERAGE_MEMORY_STAGE_TOKEN'
ENV_KEYS = (FD_ENV, TASK_ENV, TOKEN_ENV)
_current = contextvars.ContextVar('memory_observer', default=None)
_worker = None
_execution = contextvars.ContextVar('memory_execution', default={})


def clean_environment(environment):
    for key in ENV_KEYS:
        environment.pop(key, None)
    return environment


class EventSender:
    """One lock covers sequence allocation and send; no retries or unbounded queue."""
    def __init__(self, sock, instance, task=None, token=None):
        self.socket = sock
        self.socket.setblocking(False)
        self.instance = instance
        self.task = task
        self.token = token
        self.sequence = 0
        self.lost = 0
        self.lock = threading.Lock()
        self.source = uuid.uuid4().hex

    def send(self, kind, **values):
        with self.lock:
            self.sequence += 1
            event = dict(v=1, instance=self.instance, source=self.source, seq=self.sequence,
                         mono=monotonic(), utc=time.time(), kind=kind, **values)
            if self.task:
                event.update(task=self.task, token=self.token)
            try:
                data = json.dumps(event, separators=(',', ':'), allow_nan=False).encode()
                if len(data) > 4096:
                    raise ValueError('event_too_large')
                self.socket.send(data)
                return True
            except (OSError, ValueError, TypeError):
                self.lost += 1
                return False


def configure_worker():
    global _worker
    try:
        descriptor = int(os.environ[FD_ENV])
        sock = socket.socket(fileno=descriptor)
        os.set_inheritable(descriptor, False)
        _worker = EventSender(sock, '', os.environ[TASK_ENV], os.environ[TOKEN_ENV])
    except (KeyError, OSError, ValueError):
        _worker = None
    finally:
        clean_environment(os.environ)


def observer():
    return _current.get() or _worker


def fact(**values):
    sink = observer()
    if sink:
        try:
            sink.send('facts', values=values)
        except Exception:
            pass


@contextmanager
def span(label, sink=None):
    sink = sink or observer()
    if sink is None or (hasattr(sink, "configuration") and not sink.configuration.enabled):
        yield
        return
    token = _current.set(sink)
    identity = uuid.uuid4().hex
    try:
        if sink:
            try:
                sink.send('span_start', span=identity, label=label, thread=threading.get_ident())
            except Exception:
                pass
        yield
    finally:
        if sink:
            try:
                sink.send('span_end', span=identity, label=label)
            except Exception:
                pass
        _current.reset(token)


def observed(label):
    """Explicit boundary instrumentation; never intercepts unrelated functions."""
    def decorate(function):
        @functools.wraps(function)
        def wrapped(self, *args, **kwargs):
            sink = getattr(self, 'memory_monitor', None)
            if sink is None:
                sink = getattr(getattr(self, 'config', None), 'memory_monitor', None)
            with span(label, sink):
                return function(self, *args, **kwargs)
        return wrapped
    return decorate


@contextmanager
def execution(generation, owner):
    token = _execution.set({'generation': generation, 'round': owner['round_number']})
    try:
        yield
    finally:
        _execution.reset(token)


def execution_metadata():
    return dict(_execution.get())
