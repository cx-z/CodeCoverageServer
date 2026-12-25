# Web module

## Responsibility

Render the data-free authentication, authenticated Cycle workbench, admin user management, Cycle report, and Safari probe shells from trusted templates and separated CSS/JavaScript. Escape the small probe metadata projection and validate canonical Cycle IDs before embedding them as JSON.

## Non-responsibility

No SQLite, password hashing, Token file, Mach-O, dSYM, profraw, Git object, analysis-result path, arbitrary file, or GitLab access. Browser code obtains data only from same-origin APIs and never reads or stores machine credentials or the HttpOnly Session.

## Entry files

- `ioscoverage/web/assets.py`: fixed-name template/static loader.
- `pages/login.py`, `pages/cycles.py`, `pages/users.py`, `pages/report.py`, `pages/probe.py`: bounded projection functions.
- `templates/*.html`, `static/*.css`, `static/*.js`: presentation assets.

The server routes call these renderers. `/login/` defaults to login and switches to registration without showing both forms; the existing registration response sets the Session Cookie before navigation to `/cycles/`. The workbench has no authentication forms and is served only to an active Web Session; expired sessions return to `/login/`. Server-provided usernames and fields are assigned through `textContent`; password inputs are cleared after requests or mode changes. Tests are in `tests/web/` and the page-related server tests.

Both Cycle ID copy controls use the same browser helper in `static/cycles.js`: prefer the Clipboard API, then use a selected temporary textarea with `execCommand('copy')` when the API is unavailable (including LAN HTTP) or rejects the write. The temporary field is removed and focus restored even on failure. The workbench announces success or a manual-copy fallback through a fixed bottom status notice that stays visible while scrolling. Success lasts three seconds, failure eight seconds; each result replaces the previous dismissal timer. It never reports success when both copy methods fail.

The Cycle header groups Memory Monitoring and Manage Users inside an admin-only
Admin tools disclosure, separate from account identity, API Key and Log Out.
Native `details/summary` supplies keyboard disclosure; outside clicks dismiss it,
and Escape closes it and restores focus to its summary. Role changes and login
redirects close and hide the group. The popover uses the page's light/dark tokens
and stays anchored within the account toolbar at narrow widths. Authorization
remains owned by the existing destination routes.

The Cycle report shell reads the latest MR presentation through a same-origin Cycle-scoped read endpoint. Its file list, summary and source rows share one issued snapshot; presentation changes invalidate selections and in-flight details. Formal Build identity and report time remain separately labeled. When MR and Build base/start/head refs all match, the page shows only the primary coverage ratio; a different diff retains the separately labeled formal percentage. This also avoids duplicate ratios while legacy formal results await reanalysis. With a successful report, the MR percentage uses its own `covered / (covered + uncovered)` counts, including after commit updates; a zero denominator remains empty. Mapped MR counts never acquire the old compiled denominator. Non-MR Cycles keep formal report rendering. Closed/merged MRs and temporarily unavailable projections also preserve formal report browsing via an independent `/report` read with an explicit fallback notice. Expired details join any active refresh and retry the requested file once, including same-ID recreation, without overriding a newer click. Browser regressions: `tests/web/cycle_report.test.js`.

Cycles without a successful report can render a verified `diff_only` snapshot with `report: null`. The page labels absent packages separately from pending/failed Build analysis, leaves coverage percentage/report time empty, and never claims Build evidence. Summary refresh and detail binding tolerate the later transition to a first formal report.

Mutable Build metadata is rendered on every successful summary refresh independently of presentation identity. First package registration can change `build_count` without changing the diff snapshot; it updates the no-package/no-report wording without clearing selected files or invalidating pending details.

The MR header dates `projection.updated_at` as Coverage evidence updated, including later independent Build analysis. The formal report's `updated_at` remains with its Build metadata. Failed-attempt and polling times never replace either completion time; source-only views show no evidence time, while formal report fallbacks retain the Build report updated label.

The current MR shows Marked Unreachable as a badge within uncovered rows. MR and file totals include the same marked subset, and the uncovered filter keeps those rows. The Cycle response supplies operation permission and row eligibility. After a write, the page refreshes the presentation and reloads the latest requested file when it still belongs to that view, including a file chosen while the write was pending.

The Cycle Uncovered card displays the MR-wide partial coverage count alongside the Marked Unreachable count. Both are subsets of its uncovered total. The detail renders a row with `partially_covered: true` as Partially Covered and keeps it in the Uncovered filter.

`reader_maintenance_busy` is a temporary barrier shared by MR and formal reads,
so it never triggers formal-report fallback. Background maintenance failures keep
the issued view, counts, annotations, selected rows and pending file request, with
a visible maintenance notice until a successful poll. First-load failures show
the notice and retry through normal polling. A new file selection highlights
immediately and displays Loading code until its bound detail arrives; reloading
an already displayed file retains its rows. Failed file reads explain the delay
and permit selecting the file again.
If expiry recovery cannot refresh the view, or a returned detail fails identity
validation, the owning request ends its loader with a retry notice. A later
same-identity poll cannot leave a loader with no request. Terminal cleanup uses
both request and selection identities, so older recovery cannot end a newer
selection's loading state. Non-maintenance refresh failures invalidate pending
details and end their loading state before hiding the view.

The Cycle detail shell and its dynamic labels, analysis states, fallback/no-report notices and annotation feedback use English. The document declares `lang="en"`; timestamps use `en-US` formatting in the browser’s local time zone. Source text and repository paths retain their original contents.

The Cycle report preserves Session-first startup: only after the Session read
settles (success or failure) does it enable visibility handling and immediately
start its first refresh. Visibility changes during initialization cannot start
report reads or automatic timers. Recursive `setTimeout`
schedules the next automatic refresh after the entire round completes, including
the administrator's sequential `/analysis` read: active views wait 5 seconds when
visible and 30 seconds when hidden (`document.hidden`, Page Visibility API);
archived views wait 60 seconds in either state. Actual request spacing includes
the round's duration, and browser background throttling may extend the wait.
There is no fixed cadence or catch-up polling.

Hiding the tab replaces any pending timer using the current lifecycle. Returning
to the tab refreshes immediately, including an archive reopening check. Visibility,
interaction and expired-detail recovery refreshes join the same in-flight promise
without starting concurrent rounds or cancelling requests. Starting a round clears
the pending timer; visibility changes during report or admin reads leave scheduling
to that round's completion, which uses the latest visibility and lifecycle. At
most one automatic timer remains. Errors use the last known lifecycle and current
visibility (5/30 seconds before any successful view); observing a newly active
round restores the 5/30-second rules. Annotation and manual operations retain
their immediate reads. Other pages and the extension keep their own timers.

Analysis labels prefer the server's additive `display_status`: Waiting for Build and Waiting for Test Data use the waiting color and retain available coverage/source details. Both ordinary Cycle polling and the administrator's analysis refresh use this field. Raw failed attempts keep diagnostic errors without presenting expected input waits as execution failures; genuine failures still display Failed.

The Cycle workbench uses English throughout its shell, submission feedback and clipboard notices, with `MR Code Coverage` as both its heading and browser title. It declares `lang="en"` and formats update timestamps with `en-US` in the browser’s local time zone.

The Cycle workbench and report use the available viewport width with shared header/body gutters that scale from 16 to 40 CSS pixels. Typography stays at its existing size. The workbench table scrolls within its panel when columns cannot fit. In the report, the file sidebar uses 32% of the viewport width, bounded to 300–580 CSS pixels, and remaining width goes to source details; at 1100 CSS pixels or below the workspace stacks vertically. Summary cards switch to two columns at 850 pixels and one at 480 pixels. Long identifiers and metadata wrap without widening the page.

The Cycle account area contains an **API Key** button opening a native modal
`dialog`. `templates/api_key_dialog.html` and `static/mcp_tokens.{css,js}` own the
shared management UI; the asset renderer embeds it into the workbench and legacy
`/settings/mcp/` shell. New keys default to no expiry and read-only scope, with
optional lifetime and line-annotation permission. Administrators can list/revoke
all users' keys. Creation/revocation requests prevent accidental modal dismissal;
request generations reject results belonging to a closed/reopened dialog. Closing,
hiding or leaving clears the one-time secret. Clipboard copy supports LAN HTTP
fallback; no browser storage is used. Server fields use `textContent`.

API Key history uses bounded Previous/Next pages, replacing the list DOM for each
page. The server supplies usernames with each record; there is no all-account
lookup dependency. View/request generations reject late successes and failures,
and navigation remains disabled during in-flight paging or mutation.

## Final archive display

The same Cycle shell renders read-only final MR snapshots and links earlier
round archives via `?round_number=N`. It labels archive time separately, suppresses
formal fallback for retired/damaged archives, and uses a 60-second reopening
refresh instead of normal analysis polling. Full Build source lists are absent
from final archives.

Coverage-unavailable archives label the final evidence as unverifiable, rather
than claiming a successful report never existed. Unknown/null results remain
read only and retain their visible failure notice; ordinary never-tested
archives keep their separate no-report wording.

## Memory administrator view

`templates/memory.html` and `static/memory.{css,js}` are a data-free admin shell. The Cycle workbench exposes its Memory Monitoring link only for an admin Session. `static/memory_charts.js`, inlined before the page controller by `assets.py`, owns the shared SVG display model, local-time/MB/GB axes, legends, hover/keyboard inspection and optional threshold scale. The same-origin API supplies bounded peak-preserving curves and stage/context summaries; actual run changes and invalid samples break lines. Hidden tabs pause polling, and generation checks prevent stale list/detail requests from replacing newer selections. Scope and permission owner: [memory](memory.md).

The monitoring list defaults to one row per Cycle (`?view=cycles`). Archived
Cycles show `Archived` in the list's status column using the current `cycle_status`;
active Cycles keep their latest execution label. Individual execution outcomes
remain available in the technical details. Selecting a
Cycle shows its retained execution timeline and aggregate observations; individual
execution inspection, stage paging, raw export and task-scoped diagnostics sit in
a collapsed disclosure. Cycle details refresh at most every five seconds during
ordinary polling. Cycle and execution requests have separate generation tokens;
changing Cycle/filter hides previous execution controls before new data arrives.
Execution picker refresh keys include observation state, so polling updates live
to interrupted labels even when execution identity, result and generation stay
unchanged, while preserving the selected execution.
