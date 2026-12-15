"""Immutable Android result publication using the existing completion contract."""

import hashlib
import json
import os
from contextlib import nullcontext
from pathlib import Path

from ioscoverage.storage.database import sqlite_write_lock


def encoded(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()


def identity(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def file_identity(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("analysis input is missing or unsafe")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            raw = stream.read(1024*1024)
            if not raw:
                break
            digest.update(raw)
    return dict(size=path.stat().st_size,sha256=digest.hexdigest())


def write(path,value):
    with path.open("xb") as output:
        output.write(encoded(value)+b"\n")
        output.flush()
        os.fsync(output.fileno())


def sync(path):
    descriptor = os.open(path,os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def publish(staging,destination,identity_field,value, *, evidence_database=None):
    """Sync all output bytes and ancestry; never replace an existing result."""
    outputs = {}
    for path in sorted(staging.rglob("*")):
        if path.is_symlink():
            raise ValueError("unsafe staged output")
        if path.is_file():
            with path.open("rb") as stream:
                os.fsync(stream.fileno())
            outputs[path.relative_to(staging).as_posix()] = file_identity(path)
    write(staging / "complete.json",dict(status="complete",schema_version=1,outputs=outputs,**{identity_field:value}))
    for directory in sorted((p for p in staging.rglob("*") if p.is_dir()),key=lambda p:len(p.parts),reverse=True):
        sync(directory)
    sync(staging)
    destination.parent.mkdir(parents=True,exist_ok=True)
    # For independent evidence, the rename is what makes the completion discoverable.
    with sqlite_write_lock(evidence_database) if evidence_database is not None else nullcontext():
        if destination.exists():
            raise ValueError("immutable result already exists")
        os.rename(staging,destination)
    parent = destination.parent
    while True:
        sync(parent)
        if parent.parent == parent:
            break
        parent = parent.parent


def reference(directory,identity_field,value):
    """Bind immutable result bytes using a path relative to the analysis root."""
    from ioscoverage.storage.analysis_paths import relative_result_path
    return dict(output_directory=relative_result_path(directory.parents[3], directory),completion=file_identity(directory / "complete.json"),
                summary=file_identity(directory / "summary.json"),**{identity_field:value})


def sync_result(directory):
    """Re-establish durability after verified publication replay before referencing it."""
    for path in sorted(directory.rglob('*')):
        if path.is_symlink():
            raise ValueError('unsafe replay output')
        if path.is_file():
            sync(path)
    for path in sorted((p for p in directory.rglob('*') if p.is_dir()),key=lambda p:len(p.parts),reverse=True):
        sync(path)
    parent = directory
    while True:
        sync(parent)
        if parent.parent == parent:
            break
        parent = parent.parent
