"""Bounded per-tool counters; logging consumes immutable snapshots outside the lock."""
import threading


class MCPMetrics:
    """Owns only aggregate protocol metrics, never request bodies or credentials."""

    def __init__(self):
        """Initializes independent counters for the fixed discoverable tool vocabulary."""
        self._lock=threading.Lock()
        self._tools={}

    def record(self,name,failed,duration,truncated):
        """Atomically increments count/error/time/page and mark outcome metrics."""
        with self._lock:
            old=self._tools.get(name,dict(calls=0,errors=0,duration_ms_total=0.0,truncated_pages=0,
                                         marks_succeeded=0,marks_rejected=0))
            current=dict(calls=old['calls']+1,errors=old['errors']+int(failed),
                duration_ms_total=round(old['duration_ms_total']+duration,2),
                truncated_pages=old['truncated_pages']+int(truncated),
                marks_succeeded=old['marks_succeeded']+int(name=='set_line_unreachable' and not failed),
                marks_rejected=old['marks_rejected']+int(name=='set_line_unreachable' and failed))
            self._tools[name]=current
            return dict(current)
