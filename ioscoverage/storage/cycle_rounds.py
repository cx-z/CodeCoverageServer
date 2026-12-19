"""Durable lifecycle, cutoff ordering and scoped round ownership."""

import copy
import hashlib
import json
import uuid

from ioscoverage.storage.common import CoverageStoreError


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def round_row(connection, cycle_id, number=None):
    """Resolve a current or explicitly bound round on the caller's SQLite snapshot."""
    return connection.execute(
        "SELECT r.* FROM cycle_rounds r JOIN coverage_cycles c ON c.id=r.cycle_id "
        "WHERE r.cycle_id=? AND r.round_number=COALESCE(?,c.current_round)", (cycle_id, number)).fetchone()


class CycleRoundMixin:
    """Lifecycle writes share the input mutation guard and SQLite writer boundary."""

    def for_round(self, cycle_id, number):
        scoped = copy.copy(self)
        scoped.round_context = (cycle_id, number)
        scoped.analysis_state_store = self.analysis_state_store.for_task(self.get_round(cycle_id, number)['task_id'])
        return scoped

    def get_round(self, cycle_id, number=None):
        context = getattr(self, 'round_context', None)
        if number is None and context is not None and context[0] == cycle_id:
            number = context[1]
        with self._database() as connection:
            row = round_row(connection, cycle_id, number)
        if row is None:
            raise CoverageStoreError('cycle_not_found', 'Cycle round is not registered')
        return dict(row)

    def list_rounds(self, cycle_id):
        with self._database() as connection:
            return [dict(r) for r in connection.execute(
                'SELECT * FROM cycle_rounds WHERE cycle_id=? ORDER BY round_number', (cycle_id,))]

    def archive_history(self,cycle_id):
        """Safe read locations, without cutoff receipts or internal control credentials."""
        return [dict(round_number=r['round_number'],archive_id=r['archive_id'],archived_at=r['archived_at'],
                     web_url='/cycles/'+cycle_id+'?round_number='+str(r['round_number']))
                for r in self.list_rounds(cycle_id) if r['lifecycle']=='archived']

    def retirement_status(self,row):
        owner=self.get_round(row['cycle_id'],row['round_number'])
        if owner['lifecycle']!='archived':
            return 'not_eligible'
        if owner['blocked_reason'] and owner['blocked_reason'].startswith('retirement:'):
            return 'failed'
        with self._database() as connection:
            record=connection.execute('SELECT progress_json,plan_json FROM retirement_records WHERE task_id=?',(owner['task_id'],)).fetchone()
        if record is None:
            return 'pending'
        progress=json.loads(record['progress_json'])
        if not all(progress.get(c['path'],{}).get('stage')=='deleted' for c in json.loads(record['plan_json'])['candidates']):
            return 'prepared'
        return 'complete' if progress.get('_verification',{}).get('complete') else 'verification_pending'

    @staticmethod
    def input_inventory(connection, cycle_id, number):
        """Bind exact received identities, including unresolved pending Runs."""
        builds = [dict(r) for r in connection.execute(
            'SELECT id,manifest_sha256 FROM builds WHERE cycle_id=? AND round_number=? ORDER BY id', (cycle_id,number))]
        runs = [dict(r) for r in connection.execute(
            'SELECT id,build_id,metadata_sha256,payload_sha256,payload_size FROM runs WHERE cycle_id=? AND round_number=? ORDER BY id', (cycle_id,number))]
        return {'builds':builds,'runs':runs}

    def observe_mr_lifecycle(self, cycle_id, observation):
        """Durably close intake before any Git fetch; reopening never reuses a cutoff."""
        if observation['state'] not in ('opened','closed','merged'):
            raise CoverageStoreError('invalid_mr_state','MR state is unsupported')
        with self._mutation_lock, self._database() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row = round_row(connection, cycle_id)
            if row is None:
                raise CoverageStoreError('cycle_not_found','Cycle is not registered')
            number = row['round_number']
            now = self._utc_now()
            if observation['state'] == 'opened':
                if row['lifecycle']=='active':
                    connection.execute("UPDATE coverage_cycles SET status='active' WHERE id=? AND status!='active'",(cycle_id,))
                if row['lifecycle'] != 'active':
                    number += 1
                    connection.execute('INSERT INTO cycle_rounds(cycle_id,round_number,task_id,confirmation,lifecycle,head_sha) VALUES(?,?,?,?,?,?)',
                        (cycle_id,number,str(uuid.uuid4()),uuid.uuid4().hex,'active',observation['diff']['head_sha']))
                    connection.execute("UPDATE coverage_cycles SET current_round=?,status='active',head_sha=?,updated_at=? WHERE id=?",
                        (number,observation['diff']['head_sha'],now,cycle_id))
            elif row['lifecycle']=='archived' and row['observed_json'] and observation.get('page_version') is not None and (
                    json.loads(row['observed_json']).get('page_version')!=observation['page_version'] or
                    json.loads(row['observed_json'])['diff']!=observation['diff']):
                number+=1
                connection.execute("INSERT INTO cycle_rounds(cycle_id,round_number,task_id,confirmation,lifecycle,head_sha,observed_json,cutoff_json,cutoff_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (cycle_id,number,str(uuid.uuid4()),uuid.uuid4().hex,'finalizing',observation['diff']['head_sha'],canonical(observation),canonical({'builds':[],'runs':[]}),now))
                connection.execute("UPDATE coverage_cycles SET current_round=?,status='active',head_sha=?,updated_at=? WHERE id=?",
                    (number,observation['diff']['head_sha'],now,cycle_id))
            elif row['lifecycle'] == 'active':
                cutoff = self.input_inventory(connection,cycle_id,number)
                connection.execute("UPDATE cycle_rounds SET lifecycle='finalizing',revision=revision+1,observed_json=?,cutoff_json=?,cutoff_at=?,head_sha=? WHERE task_id=?",
                    (canonical(observation),canonical(cutoff),now,observation['diff']['head_sha'],row['task_id']))
            elif row['lifecycle'] == 'finalizing' and row['observed_json'] != canonical(observation):
                connection.execute('UPDATE cycle_rounds SET observed_json=?,head_sha=?,revision=revision+1 WHERE task_id=?',
                    (canonical(observation),observation['diff']['head_sha'],row['task_id']))
        return self.get_round(cycle_id,number)

    def _check_round_input(self, connection, cycle_id, *, build_id=None, confirmation=None, manifest_sha=None):
        """Called again at the final input transaction, after upload validation."""
        row = round_row(connection,cycle_id)
        if row is None:
            raise CoverageStoreError('cycle_not_found','Cycle is not registered')
        if manifest_sha is not None:
            repair = connection.execute("SELECT r.* FROM cycle_rounds r JOIN round_build_exceptions e ON e.task_id=r.task_id WHERE r.cycle_id=? AND e.build_id=? AND e.manifest_sha256=? AND r.lifecycle='finalizing'",(cycle_id,build_id,manifest_sha)).fetchone()
            if repair is not None:
                row = repair
            # An accepted pending receipt reserves its Build identity to that round.
            # Only the exact operator repair above can select an older cutoff owner.
            if connection.execute(
                    'SELECT 1 FROM runs WHERE cycle_id=? AND build_id=? AND round_number<>? LIMIT 1',
                    (cycle_id,build_id,row['round_number'])).fetchone():
                raise CoverageStoreError('build_round_conflict','Accepted Runs reserve this Build identity to another testing round')
            if repair is not None:
                return row
        if row['lifecycle'] != 'active':
            exception = connection.execute('SELECT 1 FROM round_build_exceptions WHERE task_id=? AND build_id=? AND manifest_sha256=?',
                (row['task_id'],build_id,manifest_sha)).fetchone() if manifest_sha else None
            if row['lifecycle'] != 'finalizing' or exception is None:
                raise CoverageStoreError('cycle_round_ended','This testing round has ended; view the MR archive')
        elif row['round_number'] > 1:
            if manifest_sha is not None:
                if confirmation != row['confirmation']:
                    raise CoverageStoreError('round_confirmation_required','Fetch the current Cycle round and register a newly built package with its confirmation')
            else:
                build = connection.execute('SELECT round_number FROM builds WHERE id=? AND cycle_id=?',(build_id,cycle_id)).fetchone()
                if build is None or build['round_number'] != row['round_number']:
                    raise CoverageStoreError('round_build_required','Register a new Build in the current round before uploading Runs')
        return row

    def authorize_pending_build(self, cycle_id, number, build_id, manifest_sha256, actor):
        """Operator-only exact repair exception; never opens general late intake."""
        with self._mutation_lock, self._database() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row = round_row(connection,cycle_id,number)
            pending = connection.execute("SELECT 1 FROM runs WHERE cycle_id=? AND round_number=? AND build_id=? AND state='pending_build'",(cycle_id,number,build_id)).fetchone()
            if row is None or row['lifecycle'] != 'finalizing' or not pending:
                raise CoverageStoreError('pending_build_required','An exact cutoff pending Build is required')
            if not isinstance(manifest_sha256,str) or len(manifest_sha256)!=64 or any(c not in '0123456789abcdef' for c in manifest_sha256):
                raise CoverageStoreError('invalid_sha256','An exact manifest SHA-256 is required')
            connection.execute('INSERT INTO round_build_exceptions VALUES(?,?,?,?,?)',(row['task_id'],build_id,manifest_sha256,actor,self._utc_now()))
            connection.execute('UPDATE cycle_rounds SET revision=revision+1 WHERE task_id=?',(row['task_id'],))

    def archived_receipt(self, kind, row):
        """Archive binds exact original receipts; retirement ledger explains missing bytes."""
        state = self.get_round(row['cycle_id'],row['round_number'])
        if state['lifecycle'] != 'archived':
            return False
        from ioscoverage.storage.mr_archive import MRArchiveStore
        archive = MRArchiveStore(self.data_dir.parent / 'analysis').load(state)
        key = 'builds' if kind == 'build' else 'runs'
        return any(item['id'] == row['id'] and all(row[k] == v for k,v in item.items()) for item in archive['receipts'][key])

    def retired_path(self, row, relative_path):
        """Only a prepared exact candidate can explain expected retirement."""
        state = self.get_round(row['cycle_id'],row['round_number'])
        if not self.archived_receipt('build' if 'manifest_sha256' in row.keys() else 'run',row):
            return False
        with self._database() as connection:
            record = connection.execute('SELECT plan_json FROM retirement_records WHERE task_id=?',(state['task_id'],)).fetchone()
        if record is None:
            return False
        plan=json.loads(record[0])
        return any(item['path']==relative_path for item in plan['candidates']+plan.get('missing_inputs',[]))
