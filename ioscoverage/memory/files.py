"""Private monitoring-only path access. No business path or lock is opened here."""

import json
import os
import stat
from pathlib import Path


def private_directory(path, create=False):
    path = Path(path).absolute()
    # Check every existing ancestor, including logs; never resolve away a symlink.
    for part in reversed([path] + list(path.parents)):
        if part.is_symlink():
            raise OSError('monitoring_symlink_refused')
    if create:
        path.mkdir(parents=True, mode=0o700, exist_ok=True)
    if not path.is_dir():
        raise FileNotFoundError('not_collected')
    info = path.stat()
    if info.st_uid != os.getuid():
        raise OSError('monitoring_owner_mismatch')
    if create:
        os.chmod(path, 0o700)
    elif stat.S_IMODE(info.st_mode) & 0o077:
        raise OSError('monitoring_permissions_invalid')
    return path


def safe_file(path, flags, mode=0o600):
    fd = os.open(str(path), flags | os.O_NOFOLLOW, mode)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        os.close(fd)
        raise OSError('monitoring_file_unsafe')
    return fd


def write_json(path, value):
    temporary = path.with_name(path.name + '.tmp')
    fd = safe_file(temporary, os.O_CREAT | os.O_TRUNC | os.O_WRONLY)
    with os.fdopen(fd, 'w') as stream:
        json.dump(value, stream, separators=(',', ':'), allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def read_json(path):
    with os.fdopen(safe_file(path, os.O_RDONLY), 'r') as stream:
        data = stream.read(65537)
    if len(data) > 65536:
        raise ValueError('monitoring_metadata_too_large')
    return json.loads(data)
