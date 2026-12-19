"""Independent-review counterexamples: bounded consumers, orphan scope and round recovery."""

import json
import threading
import unittest
import uuid
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from ioscoverage.lifecycle.mr_retirement import MRRoundRetirement
from ioscoverage.lifecycle.mr_round_inventory import MRRoundInventory
from ioscoverage.lifecycle.mr_retirement_claims import RetirementClaims
from ioscoverage.lifecycle.cleanup import RuntimeCleanupError
from ioscoverage.lifecycle.reader_gate import ReaderGateError, RuntimeReaderGate
from ioscoverage.lifecycle.secure_delete import SecureRuntimeDeletion
from ioscoverage.storage.mr_archive import MRArchiveStore
from tests.lifecycle import test_mr_automatic_retirement as fixtures


class ReviewRegressionTests(unittest.TestCase):
    setUp = fixtures.AutomaticRetirementTests.setUp
    diff = fixtures.AutomaticRetirementTests.diff
    new_resolver = fixtures.AutomaticRetirementTests.new_resolver
    register = fixtures.AutomaticRetirementTests.register
    upload = fixtures.AutomaticRetirementTests.upload
    close = fixtures.AutomaticRetirementTests.close
    archive = fixtures.AutomaticRetirementTests.archive
    formal = fixtures.AutomaticRetirementTests.formal
    independent = fixtures.AutomaticRetirementTests.independent
    retire = fixtures.AutomaticRetirementTests.retire
    service = fixtures.AutomaticRetirementTests.service

    def test_unregistered_staged_build_is_retired_and_scope_rechecks_actual_files(self):
        self.archive()
        orphan = self.paths.data_dir / '.staging' / 'build-interrupted'
        orphan.mkdir(parents=True)
        manifest = dict(cycle_id=self.cycle, build_id=str(uuid.uuid4()))
        (orphan / 'manifest.json').write_text(json.dumps(manifest))
        (orphan / 'binary').write_bytes(b'x' * 1024 * 1024)
        result = self.retire()
        self.assertTrue(result['verification']['complete'])
        self.assertFalse(orphan.exists())
        self.assertIn(orphan.relative_to(self.paths.root).as_posix(), [a['path'] for a in result['attempt_audit']])
        # A residual pass must find actual scratch even if candidate selection
        # accidentally omits it, including a fictional foreign owner claim.
        orphan.mkdir()
        (orphan / 'manifest.json').write_text(json.dumps({**manifest, 'cycle_id':str(uuid.uuid4())}))
        (orphan / 'binary').write_bytes(b'x' * 1024 * 1024)
        cleaner = MRRoundRetirement(self.paths, automatic=True)
        with patch.object(MRRoundInventory, 'attempts', return_value=([], [])):
            proof = cleaner._verify_remaining(result)
        self.assertFalse(proof['complete'])
        self.assertIn(orphan.relative_to(self.paths.root).as_posix(), proof['unattributed'])
        self.assertGreaterEqual(proof['categories_bytes']['residual'], 1024 * 1024)

    def test_interrupted_old_round_resumes_with_new_round_evidence_and_formal_after_restart(self):
        manifest, _, _ = self.register()
        self.upload(manifest['build_id'])
        self.formal(manifest['build_id'])
        self.archive()
        original = SecureRuntimeDeletion._observe_operation
        interrupted = []
        def interrupt(secure, stage):
            original(secure, stage)
            if stage == 'validated' and not interrupted:
                interrupted.append(True)
                raise OSError('interrupted after isolation validation')
        with patch.object(SecureRuntimeDeletion, '_observe_operation', interrupt):
            with self.assertRaises(Exception):
                self.retire()
        self.assertTrue(interrupted)
        with self.store._database() as db:
            prior = json.loads(db.execute('SELECT plan_json FROM retirement_records').fetchone()[0])
        self.client.merge_request = replace(self.client.merge_request, state='opened')
        current = self.store.observe_mr_lifecycle(self.cycle, self.finalizer.observation(
            self.client.merge_request, self.client.fetch_latest_version('unused')))
        new, _, _ = self.register(confirmation=current['confirmation'])
        self.upload(new['build_id'])
        self.independent(new)
        from tests.web.test_report_ui import ReportFixture
        publish = ReportFixture._publish_orchestration_result
        def new_identity(fixture):
            fixture.orchestration_sha = 'd' * 64
            fixture.orchestration_directory = fixture.orchestration_directory.with_name(fixture.orchestration_sha)
            return publish(fixture)
        with patch.object(ReportFixture, '_publish_orchestration_result', new_identity):
            self.formal(new['build_id'])
        failed = self.paths.analysis_dir/'cycle-latest'/'.failed'/self.cycle/'new-round-attempt'
        failed.mkdir(parents=True)
        (failed/'failure.json').write_text(json.dumps(dict(cycle_id=self.cycle,current_build_id=new['build_id'],error='new_round_failure')))
        state = self.states.get_state(self.cycle)
        pointer = self.paths.analysis_dir / 'build-evidence' / self.cycle / (new['build_id'] + '.json')
        pointer_bytes = pointer.read_bytes()
        self.finalizer.retirement = MRRoundRetirement(self.paths)
        # A fresh background owner performs the recovery; no reviewed-plan edit.
        self.service()._retire_archived_rounds(self.cycle)
        self.assertEqual(self.store.retirement_status(self.store.get_round(self.cycle, 1)), 'complete')
        self.assertEqual(pointer.read_bytes(), pointer_bytes)
        self.assertTrue(failed.exists())
        self.assertEqual(self.states.get_state(self.cycle), state)
        self.assertEqual(self.store.get_round(self.cycle)['lifecycle'], 'active')
        self.assertTrue(self.new_resolver().resolve_cycle_presentation(self.cycle)['projection']['files'])
        self.service()._retire_archived_rounds(self.cycle)
        self.assertEqual(self.store.retirement_status(self.store.get_round(self.cycle, 1)), 'complete')
        with self.store._database() as db:
            latest = json.loads(db.execute('SELECT plan_json FROM retirement_records').fetchone()[0])
        latest_paths = {c['path'] for c in latest['candidates']}
        self.assertTrue({c['path'] for c in prior['candidates']} <= latest_paths)

    def test_unregistered_evidence_pointer_is_not_exempted_as_another_round(self):
        self.archive()
        pointer=self.paths.analysis_dir/'build-evidence'/self.cycle/(str(uuid.uuid4())+'.json')
        pointer.parent.mkdir(parents=True)
        pointer.write_text('{}')
        with self.assertRaises(Exception):
            self.retire()
        with self.store._database() as db:
            progress=json.loads(db.execute('SELECT progress_json FROM retirement_records').fetchone()[0])
        proof=progress['_verification']
        self.assertFalse(proof['complete'])
        self.assertIn(pointer.relative_to(self.paths.root).as_posix(),proof['residual'])

    def test_new_round_retires_before_interrupted_old_journal_recovers(self):
        """A transient first-round failure must not let the next scan strand its keepers."""
        self._cross_round_recovery()

    def test_preexisting_duplicate_claim_recovers_only_from_exact_peer_deletion(self):
        """Repair a journal pair already written by the older all-archived planner."""
        self._cross_round_recovery(legacy_overlap=True)

    def test_missing_keeper_without_matching_peer_identity_still_stops_deletion(self):
        self._cross_round_recovery(tamper='identity')

    def test_peer_deletion_with_damaged_archive_still_stops_deletion(self):
        self._cross_round_recovery(tamper='archive')

    def test_unacknowledged_peer_deletion_still_stops_deletion(self):
        self._cross_round_recovery(tamper='progress')

    def test_preexisting_duplicate_requires_matching_candidate_identity(self):
        self._cross_round_recovery(legacy_overlap=True, tamper='candidate_identity')

    def _cross_round_recovery(self, legacy_overlap=False, tamper=None):
        """Exercise actual archive publication, durable journals and the periodic scan."""
        old, _, _ = self.register()
        self.upload(old['build_id'])
        self.formal(old['build_id'])
        self.archive()
        self.client.merge_request = replace(self.client.merge_request, state='opened')
        current = self.store.observe_mr_lifecycle(self.cycle, self.finalizer.observation(
            self.client.merge_request, self.client.fetch_latest_version('unused')))
        new, _, _ = self.register(confirmation=current['confirmation'])
        self.upload(new['build_id'])
        from tests.web.test_report_ui import ReportFixture
        publish = ReportFixture._publish_orchestration_result
        def new_identity(fixture):
            fixture.orchestration_sha = 'd' * 64
            fixture.orchestration_directory = fixture.orchestration_directory.with_name(fixture.orchestration_sha)
            return publish(fixture)
        with patch.object(ReportFixture, '_publish_orchestration_result', new_identity):
            self.formal(new['build_id'])
        original = SecureRuntimeDeletion._observe_operation
        interrupted = []
        def interrupt(secure, stage):
            original(secure, stage)
            if stage == 'validated' and not interrupted:
                interrupted.append(True)
                raise OSError('interrupted after isolation validation')
        with patch.object(SecureRuntimeDeletion, '_observe_operation', interrupt):
            with self.assertRaises(OSError):
                self.retire()
        self.assertTrue(interrupted)
        with self.store._database() as db:
            prior = json.loads(db.execute('SELECT plan_json FROM retirement_records').fetchone()[0])
        self.close()
        self.finalizer.finalize(self.cycle, 2)
        apply = MRRoundRetirement._apply
        def transient(cleaner, plan, progress):
            if plan['round_number'] == 1:
                raise OSError('temporary read failure')
            return apply(cleaner, plan, progress)
        if legacy_overlap:
            duplicate = next(c for c in prior['candidates'] if (self.paths.root/c['path']).exists())
            claims = RetirementClaims(MRRoundRetirement(self.paths), self.store.get_round(self.cycle, 2)['task_id'])
            # Exact, parent and child claims must all be refused before admission.
            for target in (duplicate, dict(path=str(Path(duplicate['path']).parent),kind='tree'),
                           dict(path=duplicate['path']+'/nested',kind='file')):
                with self.assertRaises(RuntimeCleanupError) as caught:
                    claims.admit([target])
                self.assertEqual(caught.exception.code, 'mr_retirement_claim_conflict')
            plan_method = MRRoundRetirement.plan
            def legacy_plan(cleaner, cycle, number):
                result = plan_method(cleaner, cycle, number)
                if number == 2:
                    result['candidates'].append(duplicate)
                    result['keepers'] = [k for k in result['keepers'] if k['path'] != duplicate['path']]
                return result
            # Reconstruct a pre-fix journal; normal admission must reject this.
            with patch.object(MRRoundRetirement, 'plan', legacy_plan), patch.object(RetirementClaims, 'admit'):
                with patch.object(MRRoundRetirement, '_apply', transient):
                    self.service()._retire_archived_rounds(self.cycle)
        else:
            with patch.object(MRRoundRetirement, '_apply', transient):
                self.service()._retire_archived_rounds(self.cycle)
        self.assertEqual(self.store.retirement_status(self.store.get_round(self.cycle, 2)), 'complete')
        if tamper:
            owner = self.store.get_round(self.cycle, 2)
            if tamper == 'archive':
                (MRArchiveStore(self.paths.analysis_dir).directory(owner)/'manifest.json').write_text('{}')
            elif tamper == 'progress':
                with self.store._database() as db:
                    row = db.execute('SELECT progress_json FROM retirement_records WHERE task_id=?', (owner['task_id'],)).fetchone()
                    changed = json.loads(row[0])
                    for keeper in prior['keepers'][1:]:
                        if keeper['path'] in changed:
                            changed[keeper['path']]['stage'] = 'validated'
                    db.execute('UPDATE retirement_records SET progress_json=? WHERE task_id=?', (json.dumps(changed),owner['task_id']))
            else:
                with self.store._database() as db:
                    row = db.execute('SELECT plan_json FROM retirement_records WHERE task_id=?', (owner['task_id'],)).fetchone()
                    changed = json.loads(row[0])
                    for candidate in changed['candidates']:
                        if (candidate['path'] == duplicate['path'] if tamper == 'candidate_identity'
                                else candidate['path'] in {k['path'] for k in prior['keepers'][1:]}):
                            if candidate['kind'] == 'tree':
                                candidate['tree_sha256'] = '0'*64
                            else:
                                candidate['sha256'] = '0'*64
                    db.execute('UPDATE retirement_records SET plan_json=? WHERE task_id=?', (json.dumps(changed),owner['task_id']))
            with self.assertRaises(Exception):
                self.retire()
            self.assertEqual(self.store.retirement_status(self.store.get_round(self.cycle, 1)), 'failed')
            # The interrupted candidate remains quarantined; no unproved release.
            with self.store._database() as db:
                progress = json.loads(db.execute('SELECT progress_json FROM retirement_records WHERE task_id=?', (prior['task_id'],)).fetchone()[0])
            self.assertTrue(any(p.get('quarantine') and (self.paths.root/p['quarantine']).exists()
                for p in progress.values() if isinstance(p,dict)))
            return
        # A new owner and empty resolver caches resume from durable journals.
        self.finalizer.retirement = MRRoundRetirement(self.paths)
        for _ in range(2):
            self.service()._retire_archived_rounds(self.cycle)
        for number in (1, 2):
            owner = self.store.get_round(self.cycle, number)
            self.assertEqual(self.store.retirement_status(owner), 'complete', owner['blocked_reason'])
            document = MRArchiveStore(self.paths.analysis_dir).load(owner)
            self.assertTrue(document['snapshot']['files'])
        with self.store._database() as db:
            plans = [json.loads(r[0]) for r in db.execute('SELECT plan_json FROM retirement_records')]
        claimed = [c['path'] for p in plans for c in p['candidates']]
        if not legacy_overlap:
            self.assertEqual(len(claimed), len(set(claimed)))
        else:
            with self.store._database() as db:
                progress = json.loads(db.execute('SELECT progress_json FROM retirement_records WHERE task_id=?', (prior['task_id'],)).fetchone()[0])
            self.assertTrue(any(p['role']=='candidate' for p in progress['_peer_deletions']))
        self.assertFalse([p for root in self.paths.analysis_dir.glob('.cleanup-quarantine-*')
                          for p in root.rglob('*') if p.is_file()])

    def test_live_reader_timeout_aborts_without_deletion_then_background_retry_succeeds(self):
        manifest, _, _ = self.register()
        self.upload(manifest['build_id'])
        self.formal(manifest['build_id'])
        self.archive()
        self.store.reader_gate.wait_seconds = .1
        entered, release = threading.Event(), threading.Event()
        def reader():
            with self.store.reader_gate.read():
                entered.set()
                release.wait(5)
        thread = threading.Thread(target=reader)
        thread.start()
        self.assertTrue(entered.wait(2))
        try:
            with self.assertRaises(ReaderGateError) as caught:
                self.retire()
            self.assertEqual(caught.exception.code, 'reader_drain_timeout')
            self.assertFalse(self.scheduler._paused)
            self.assertFalse(self.store.reader_gate._closing)
            self.assertTrue((self.paths.data_dir/'cycles'/self.cycle/'builds'/manifest['build_id']/'artifacts').exists())
            with self.store._database() as db:
                self.assertIsNone(db.execute('SELECT * FROM retirement_records').fetchone())
        finally:
            release.set()
            thread.join(5)
        self.assertTrue(self.retire()['verification']['complete'])

    def test_waiting_reader_times_out_without_entering_exclusive_window(self):
        gate = RuntimeReaderGate(wait_seconds=.05)
        errors = []
        def reader():
            try:
                with gate.read():
                    errors.append('entered exclusive window')
            except ReaderGateError as error:
                errors.append(error.code)
        with gate.drain():
            thread = threading.Thread(target=reader)
            thread.start()
            thread.join(2)
            self.assertEqual(errors, ['reader_maintenance_busy'])
            self.assertEqual(gate._readers, 0)
        with gate.read():
            self.assertEqual(gate._readers, 1)

    def test_repair_reacquisition_timeout_preserves_reader_accounting(self):
        gate = RuntimeReaderGate(wait_seconds=.05)
        suspended, release, finished = threading.Event(), threading.Event(), threading.Event()
        errors = []
        def caller():
            try:
                with gate.read():
                    with gate.suspend_for_repository_repair():
                        suspended.set()
                        release.wait(2)
                    errors.append('entered maintenance window')
            except ReaderGateError as error:
                errors.append(error.code)
            finally:
                finished.set()
        thread = threading.Thread(target=caller)
        thread.start()
        self.assertTrue(suspended.wait(2))
        with gate.drain():
            release.set()
            self.assertTrue(finished.wait(2))
            self.assertEqual(gate._readers, 0)
        thread.join(2)
        self.assertEqual(errors, ['reader_maintenance_busy'])
        with gate.read():
            self.assertEqual(gate._readers, 1)
