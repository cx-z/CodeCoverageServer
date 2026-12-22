# Optional memory observation

`ioscoverage/memory/` is a side channel, never an analysis/cleanup/lock authority.
`config.py` contains pure validated deployment values; common imports and disabled
paths never load Darwin APIs. Schema 1/2 accept the optional strict section.
Linux enabled monitoring rejects during read-only configuration validation.
Deployment fields `samples_quota_bytes` and `catalog_quota_bytes` default to
2 GiB and 256 MiB and remain independently overridable. Store limits use the
validated configuration snapshot and apply across all instances in one runtime;
the 8 MiB/15-minute segment rotation and retention periods are independent.

Bootstrap creates one `MemoryMonitor` for its RuntimePaths/instance and injects it
into the process adapter, cleanup, resolver and HTTP config. `ProbeHTTPServer`
starts it after dependency preparation and binding, before startup cleanup and
workers; construction failure unwinds it. Original owners finish shutdown before
monitor shutdown, whose failure does not change business exit semantics.

`controller.py` owns the supervisor lock, immutable startup snapshot, task ledger,
nonblocking control sender and one restart. `collector.py` owns a separate event
loop and all mutable sampling/catalog state. Only collector imports `native.py`.
`sampling.py` attributes by registered PGID and native birth, never executable
name. `events.py` contains explicit context-local spans and stage-only worker
senders. Collector has no runtime lease; worker/tool inheritance remains owned
by the original process adapter and runtime lock module.
Completed executions retire their stage-source sequence baselines. Late or
unauthorized stage packets cannot recreate them. Tracking saturation or a
previously unobserved source prefix is a quality limitation, not a fabricated
packet-loss count. Known gaps close preceding spans before applying the new event.

`clock.py` supplies a common CLOCK_MONOTONIC epoch across processes, including
macOS Python 3.9. `summary.py` owns left-hold validity/threshold algorithms and
stage interval clipping. Near-peak finalization rereads bounded batches without
stalling live sampling. Collector loss/restart is a visible observation gap.

`store.py` alone writes the private, finite monitoring catalog and rotated JSONL;
`reader.py` reads only durable watermarks, streams bounded lines and preserves
min/max plus contiguous-run/gap information for display. No coverage DB tables,
manifest members or result identities contain runtime monitoring fields.
Raw reads use bounded 64 KiB blocks and close descriptors before yielding;
readers never pin an evicted segment for the lifetime of an HTTP export.
Continuity compares adjacent raw samples; bucket extrema must not overwrite the
previous-sample reference. Descending values in one bucket remain one run while
invalid samples, clock discontinuities and real sampling delays split runs.
`export.py` serves the same task summary/curve source to local CLI and HTTP.

`cycles.py` owns a request-confined, read-only Cycle projection. SQL groups
matching execution records before Cycle pagination. The monitoring writer adds
`record_scan(kind,started,id)` on creation/reopen for chronological keyset reads.
Cycle summaries stream without full execution-header/navigation arrays;
navigation is a separate bounded query, and only curve requests retain ownership
sets. Sequential summary peaks take the maximum, threshold totals
sum valid execution intervals, and longest runs never bridge executions. Input
counts use the latest snapshot rather than summing cumulative counts. A combined
raw curve scans each selected instance once and preserves execution, instance,
clock and invalid-sample boundaries through the common display bucketer. It is
bounded to 2,000 display points, a 31-day view and one million scanned samples.
Overlapping execution windows have no synchronized total: those curve intervals
and Cycle peak/duration totals are unavailable. Different threshold configurations
also leave combined threshold durations unavailable. Shared main/host memory
is never added to Cycle totals. No business schema or collector record is rewritten.

`status.py` supplies presentation-only liveness: unfinished records require a
fresh, non-orphan collector observation to display as live. Interrupted, missing
or stale observation stays unknown; `ended` is never invented. Cycle output
separates `observed_until` from nullable `ended` and counts unknown executions.
These hints never authorize termination, lock release or business state changes.
HTML export uses the same monotonic/wall-clock consistency rule as summaries and
display curves. Existing default-threshold fallback for absent instance records
remains unchanged; it does not prove the original retained threshold configuration.

`http/routes/memory.py` requires an administrator Web Session and same-origin
writes. It never uses anonymous report or operator compatibility access. Data-free
`web/templates/memory.html`, `static/memory.{css,js}` and `static/memory_charts.js`
render the UI with explicit time/memory axes and preserved observation gaps. CLI
`memory_monitor.py` uses the common selected deployment, performs no dependency
assembly and never creates an absent catalog or acquires server.lock.

The Cycle list route adds `cycle_status` using one indexed storage query for only
the current page's Cycle IDs. Archived Cycles display `Archived` instead of the
latest execution outcome; reopening restores normal execution labels on polling.
Collector records, result filters and individual execution details retain their
original outcomes. This label needs no archive files or coverage report reads.

Android independent/formal boundary spans modify the real analyzer source and
therefore honestly create new policy-source identities and potential fixed/raw
object coexistence; the source inventory is unchanged. Sampling on/off in one
source version does not change producer inputs. Detailed contracts, permissions,
limits and rollback: [operator guide](../../docs/memory_monitoring.md).

Tests: `tests/memory/`, existing platform/process/scheduler/startup, Android identity
and resolver/cleanup suites. Synthetic/OS-emulated checks do not prove Linux,
complex-load capacity, device acceptance or production deployment.
