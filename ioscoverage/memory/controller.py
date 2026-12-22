"""Parent-owned collector supervisor. Telemetry never decides business ownership."""

import json
import os
import socket
import subprocess
import sys
import threading
import time
from .clock import monotonic
import uuid
from dataclasses import asdict

from ioscoverage.source_paths import REPOSITORY_ROOT
from ioscoverage.lifecycle.runtime_lock import RUNTIME_LOCK_LEASE_FD_ENV
from .events import EventSender, FD_ENV, TASK_ENV, TOKEN_ENV


class MemoryMonitor:
    def __init__(self, paths, instance, configuration):
        self.root = paths.logs_dir / 'memory'
        self.instance = instance
        self.configuration = configuration.validate()
        self.lock = threading.RLock()
        self.tasks = {}
        self.recent = {}
        self.process = None
        self.control = self.event_rx = self.event_tx = self.sender = None
        self.worker = None
        self.stop_event = threading.Event()
        self.restarts = 0
        self.error = None
        self.updated = None
        self.collector_health = None
        self.started_mono = None

    @property
    def error(self):
        with self.lock:
            return self._error

    @error.setter
    def error(self, value):
        with self.lock:
            self._error = value

    def start(self):
        if not self.configuration.enabled or self.worker is not None or self.stop_event.is_set():
            return
        try:
            self.event_rx, self.event_tx = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
            for sock in (self.event_rx, self.event_tx):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 128 << 10)
                sock.setblocking(False)
            if self._spawn() is False:
                return
            self.worker = threading.Thread(target=self._supervise, name='memory-monitor-supervisor', daemon=True)
            self.worker.start()
        except Exception:
            self.error = 'collector_start_failed'
            self._close_channels()

    def _spawn(self):
        with self.lock:
            if self.stop_event.is_set() or self.event_rx is None:
                return False
            receive_fd = os.dup(self.event_rx.fileno())
        parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        allowed = {'PATH','LANG','LC_ALL','LC_CTYPE','TZ','TMPDIR','PYTHONPYCACHEPREFIX','PYTHONDONTWRITEBYTECODE'}
        environment = {key:value for key,value in os.environ.items() if key in allowed}
        for key in (RUNTIME_LOCK_LEASE_FD_ENV, 'IOS_COVERAGE_ANDROID_ATTEMPT', 'COVERAGE_ROUND_NUMBER',
                    'DEVELOPER_DIR', 'PYTHONPATH', 'PYTHONHOME'):
            environment.pop(key, None)
        process = None
        try:
            process = subprocess.Popen(
                [sys.executable, '-m', 'ioscoverage.memory.collector', '--control-fd', str(child.fileno()),
                 '--events-fd', str(receive_fd)], cwd=REPOSITORY_ROOT,
                close_fds=True, pass_fds=(child.fileno(), receive_fd),
                env=environment, start_new_session=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            snapshot = {'root': str(self.root), 'instance': self.instance, 'parent_pid': os.getpid(),
                        'configuration': asdict(self.configuration), 'restart': self.restarts}
            parent.send(json.dumps(snapshot).encode())
            parent.setblocking(False)
            with self.lock:
                if self.stop_event.is_set():
                    # Shutdown may have closed the old channels while Popen ran.
                    # This new collector gets its own stop, never business signals.
                    EventSender(parent,self.instance).send('stop')
                    parent.close()
                    try:
                        process.wait(timeout=1)
                    except (OSError,subprocess.TimeoutExpired):
                        self.error = 'collector_shutdown_timeout'
                    return False
                if self.control:
                    self.control.close()
                self.control = parent
                self.sender = EventSender(parent, self.instance)
                self.process = process
                self.started_mono = monotonic()
                self.updated = None
                self.collector_health = None
                return True
        except BaseException:
            parent.close()
            if process is not None and process.poll() is None:
                try:
                    process.terminate()  # Only the new collector PID, never a business PGID.
                    process.wait(timeout=1)
                except (OSError,subprocess.TimeoutExpired):
                    pass
            raise
        finally:
            child.close()
            os.close(receive_fd)

    def _supervise(self):
        while not self.stop_event.wait(2):
            try:
                if self.process.poll() is not None:
                    self.error = 'collector_restarted_with_gap' if self.restarts == 0 else 'collector_disabled_after_repeated_failure'
                    if self.restarts:
                        return
                    self.restarts += 1
                    if self._spawn() is False:
                        return
                with self.lock:
                    for _ in range(16):
                        try:
                            response = json.loads(self.control.recv(4096))
                            self.updated = response.get('updated')
                            self.collector_health = response.get('health')
                        except BlockingIOError:
                            break
                    for identity, task in self.tasks.items():
                        self.sender.send('register', id=identity, **task)
                    for identity, task in list(self.recent.items()):
                        self.sender.send('finish', id=identity, result=task['result'], ended=task['ended'])
                        if time.time() - task['ended'] > 60:
                            self.recent.pop(identity, None)
            except Exception:
                self.error = 'collector_channel_unavailable'

    def send(self, kind, **values):
        with self.lock:
            if self.sender and not self.stop_event.is_set():
                return self.sender.send(kind, **values)
        return False

    def worker_channel(self, attempt):
        """Return a stage-only duplicate. The shared control socket is never passed."""
        with self.lock:
            if not self.configuration.enabled or self.event_tx is None or self.stop_event.is_set():
                return None, {}
            try:
                descriptor = os.dup(self.event_tx.fileno())
                os.set_inheritable(descriptor, False)
                token = uuid.uuid4().hex
                return descriptor, {FD_ENV: str(descriptor), TASK_ENV: attempt, TOKEN_ENV: token}
            except OSError:
                self.error = 'worker_stage_channel_unavailable'
                return None, {}

    def begin(self, attempt, pid, metadata, token):
        try:
            with self.lock:
                if len(self.tasks) >= 16:
                    self.error = 'registration_limit'
                    return
                record = dict(metadata, pgid=pid, started=time.time(), started_mono=monotonic())
                token = token or uuid.uuid4().hex
                self.tasks[attempt] = {'record': record, 'token': token}
                self.send('register', id=attempt, record=record, token=token)
        except Exception:
            self.error = 'registration_failed'

    def finish(self, attempt, result):
        with self.lock:
            self.tasks.pop(attempt, None)
            self.recent[attempt] = {'result': result, 'ended': time.time()}
            if len(self.recent) > 32:
                self.recent.pop(next(iter(self.recent)))
            self.send('finish', id=attempt, **self.recent[attempt])

    def diagnostic(self, identity, seconds):
        if type(seconds) is not int or not 1 <= seconds <= 900:
            raise ValueError('diagnostic duration must be 1..900 seconds')
        with self.lock:
            if identity not in self.tasks or not self.process or self.process.poll() is not None:
                raise ValueError('diagnostic requires an active collected task')
            if not self.send('diagnostic', id=identity, seconds=seconds):
                raise ValueError('diagnostic channel unavailable')
        return {'requested': True, 'id': identity, 'seconds': seconds,
                'note': 'Confirm active lease and expiry in task detail; this never starts analysis.'}

    def status(self):
        import platform
        with self.lock:
            return {'capability': 'supported' if platform.system() == 'Darwin' else 'unsupported_os',
                    'collection': ('disabled' if not self.configuration.enabled else
                                   'degraded' if self.error or self.collector_health != 'recording' or self.updated is None or time.time()-self.updated > 10 else 'recording'),
                    'error': self.error, 'heartbeat': self.updated, 'instance': self.instance,
                    'metrics': None if not self.configuration.enabled else 'see_catalog'}

    def shutdown(self):
        with self.lock:
            if self.stop_event.is_set():
                return
            self.send('stop')
            self.stop_event.set()
            process = self.process
        deadline = monotonic() + 5
        try:
            if process:
                process.wait(timeout=max(0, deadline-monotonic()))
        except (OSError, subprocess.TimeoutExpired):
            # No killpg, business signals, runtime lock release, or exit error here.
            self.error = 'collector_shutdown_timeout'
        if self.worker and self.worker is not threading.current_thread():
            self.worker.join(timeout=max(0, deadline-monotonic()))
        self._close_channels()

    def _close_channels(self):
        with self.lock:
            for sock in (self.control, self.event_rx, self.event_tx):
                if sock:
                    try:
                        sock.close()
                    except OSError:
                        pass
            self.control = self.event_rx = self.event_tx = self.sender = None
