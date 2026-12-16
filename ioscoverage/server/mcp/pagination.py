"""Signed continuation cursors bound to account, query and immutable presentation."""
import base64
import hashlib
import hmac
import json
from datetime import datetime, timezone
from ioscoverage.storage.coverage_store import CoverageStoreError


def timestamp(value):
    """Normalizes time filters so lexicographic storage comparisons remain correct."""
    try:
        parsed=datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            raise ValueError()
        return parsed.astimezone(timezone.utc).isoformat()
    except (ValueError,TypeError):
        raise CoverageStoreError('invalid_fields','time filters require timezone-aware ISO timestamps')


def binding(user, name, arguments):
    """Excludes page size so clients can safely lower it on continuation."""
    return hashlib.sha256(json.dumps([user,name,{k:v for k,v in arguments.items() if k not in ('cursor','limit')}],
                                     sort_keys=True,separators=(',',':')).encode()).hexdigest()


def encode(key, bound, position):
    """Signs only query identity and coordinates; no source or paths go in cursors."""
    raw=json.dumps([bound,position],separators=(',',':')).encode()
    signature=hmac.new(key.encode(),b'mcp-cursor/1:'+raw,hashlib.sha256).digest()
    return base64.urlsafe_b64encode(signature+raw).decode().rstrip('=')


def decode(key, bound, cursor, default):
    """Rejects tampering and cross-user/tool/filter/presentation cursor reuse."""
    if cursor is None:
        return default
    try:
        raw=base64.b64decode(cursor+'='*(-len(cursor)%4),altchars=b'-_',validate=True)
        expected=hmac.new(key.encode(),b'mcp-cursor/1:'+raw[32:],hashlib.sha256).digest()
        if not hmac.compare_digest(expected,raw[:32]):
            raise ValueError()
        query,position=json.loads(raw[32:])
        if query != bound:
            raise ValueError()
        return position
    except (ValueError,TypeError,UnicodeError):
        raise CoverageStoreError('invalid_fields','cursor does not belong to this query')


def page(items, limit, start, key, bound, project=None):
    """Bounds records and serialized bytes while retaining a continuation for every row."""
    if type(start) is not int or not 0 <= start <= len(items):
        raise CoverageStoreError('invalid_fields','cursor position is invalid')
    selected=[]; size=0
    for raw in items[start:start+limit]:
        item=project(raw) if project is not None else raw
        length=len(json.dumps(item,ensure_ascii=False).encode())
        if length > 100000:
            raise CoverageStoreError('response_too_large','record exceeds page budget')
        if size+length > 100000:
            break
        selected.append(item); size+=length
    end=start+len(selected)
    return selected,encode(key,bound,end) if end<len(items) else None
