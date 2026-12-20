# Run upload workflow

1. **Entry:** operator or restricted iOS Token on `POST /api/v1/runs`.
2. **Call chain:** router -> Run auth scope -> `RunRoutesMixin` -> `decoded_run_body` (identity/gzip) -> bounded multipart parser -> `CoverageStore.save_run`.
   The Run boundary bounds both encoded and decoded multipart bytes, validates gzip framing/CRC and closes temporary files. It accepts only one gzip member and rejects trailing data, transfer coding and ambiguous lengths. The parser uses decoded length. New SDKs always gzip in every network environment; identity remains accepted for existing clients. Deploy the local server first; `/health` is unchanged.
3. **Persistence:** metadata/profile/SHA stage, validate raw/indexed format and bounded canonical provenance, fsync, and atomically publish under the original Cycle/Run directory; metadata enters `runs`.
4. **Background trigger:** on both platforms, a newly created analyzable Run and one generation request commit together. The HTTP route then calls `notify_persisted`. Pending Runs and exact replays add zero generations.
5. **Success:** HTTP 200/201/202 means durable receipt and does not wait for LLVM. Indexed objects additionally echo indexed format and canonical metadata SHA; raw responses remain unchanged. The client must durably commit its strict receipt before completing source obligations.
6. **Failure:** request/identity/integrity errors leave no successful Run; later analysis failure never reverses an accepted Run.
7. **After compaction:** an identical replay still validates the submitted bytes and succeeds only when retained Build evidence proves the missing server-side payload was intentionally incorporated. An unexplained missing payload remains an integrity error.

Tests: `tests/server/test_probes.py`, `test_api_contracts.py`, `test_automatic_analysis.py`. Contract: `docs/api.md`.

Android schema 2 uses jacoco_exec and fixed payload.exec, including bounded block framing checks. Receipts include profile_format and canonical metadata SHA. Pending Runs are revalidated on Build promotion; conflicting identities remain pending with run_build_mismatch. Replays do not schedule again. Android input uses the installed JaCoCo engine. A missing or invalid engine produces the explicit dispatch failure. See `docs/android_protocol.md`; iOS raw/indexed/provenance remain unchanged.

Startup discovers queued work even if the service exits before HTTP wakeup or receipt. Both platforms recover an exact orphan left after file publication and before the SQLite commit. Replay compares the complete validated staging tree, re-fsyncs the matching files and directory ancestry, and resumes the original write. Conflicting or unsafe paths return `storage_conflict` and remain on disk. Registered Android replay also verifies persisted bytes.

Android schema 2 additionally accepts bounded optional `aggregation` under
`android-run-aggregation/1`. `android_contract.validate_run_aggregation` applies
Android's exact source-field grammar and reuses `run_aggregation` source bounds;
ordinary metadata receives no defaults. The payload is still jacoco_exec and its
strict canonical metadata echo includes provenance. No virtual source Run, source
cleanup authority, DB migration or analysis change is added. Packaging freezes
capabilities into a new APK; runtime does not query capabilities. Tests:
`tests/storage/test_android_aggregation.py`, `tests/server/test_android_aggregation.py`.
