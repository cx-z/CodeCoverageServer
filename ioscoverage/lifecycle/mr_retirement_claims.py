"""Cross-journal candidate authority and exact evidence of earlier peer deletion."""

import hashlib
import json
from pathlib import Path

from ioscoverage.lifecycle.cleanup import RuntimeCleanupError
from ioscoverage.storage.cycle_rounds import canonical, CycleRoundMixin


def _overlaps(left, right):
    a, b = Path(left['path']), Path(right['path'])
    return a == b or left['kind'] == 'tree' and b.is_relative_to(a) or right['kind'] == 'tree' and a.is_relative_to(b)


def _identity(item):
    if item['kind'] == 'file':
        digest = item['sha256']
    else:
        digest = (hashlib.sha256(canonical(item['tree']).encode()).hexdigest()
                  if 'tree' in item else item['tree_sha256'])
    return item['path'], item['kind'], item['size'], digest


class RetirementClaims:
    """Read durable peer journals under the caller's exclusive maintenance boundary."""

    def __init__(self, retirement, task_id):
        self.retirement = retirement
        with retirement._database() as db:
            self.peers = [(json.loads(r[0]), json.loads(r[1])) for r in db.execute(
                'SELECT plan_json,progress_json FROM retirement_records WHERE task_id<>?', (task_id,))]

    def admit(self, candidates):
        """Do not grant a second journal authority over the same name or subtree."""
        for plan, _ in self.peers:
            if any(_overlaps(candidate, peer) for candidate in candidates for peer in plan['candidates']):
                raise RuntimeCleanupError('mr_retirement_claim_conflict',
                    'Another retirement journal owns this candidate scope; retry its journal first')

    @staticmethod
    def invalidate_shared_verifications(retirement, plan, progress):
        """Requeue completed shared owners before this journal can release a consumer.

        Online callers hold the maintenance guard; offline apply holds the runtime
        lease. Both commit before isolation so interruption cannot strand evidence.
        Existing consumer markers are Cycle-wide and omit recovery bindings, so
        they cannot safely narrow which shared owners need another scope proof.
        """
        if not any(progress.get(c['path'], {}).get('stage') != 'deleted' for c in plan['candidates']):
            return
        with retirement._database(write=True) as db:
            # Only same-Cycle evidence can participate in the Android history closure.
            rows = db.execute(
                'SELECT j.task_id,j.progress_json FROM retirement_records j '
                'JOIN cycle_rounds r ON r.task_id=j.task_id '
                "WHERE r.cycle_id=? AND r.lifecycle='archived' AND j.task_id<>?",
                (plan['cycle_id'], plan['task_id'])).fetchall()
            for task_id, raw in rows:
                peer = json.loads(raw)
                verification = peer.get('_verification', {})
                if not verification.get('complete'):
                    continue
                if not (verification.get('shared_consumers') or
                        verification.get('categories_bytes', {}).get('shared', 0)):
                    continue
                verification['complete'] = False
                verification['reason'] = 'shared_consumer_retiring'
                db.execute('UPDATE retirement_records SET progress_json=? WHERE task_id=?',
                           (canonical(peer), task_id))

    def deletion(self, item):
        """Absence alone proves nothing: require exact identity, durable deletion and archive."""
        source = self.retirement.paths.root / item['path']
        if source.exists() or source.is_symlink():
            return None
        for plan, progress in self.peers:
            for candidate in plan['candidates']:
                if _identity(candidate) != _identity(item):
                    continue
                record = progress.get(candidate['path'], {})
                if record.get('stage') != 'deleted':
                    continue
                quarantine = record.get('quarantine')
                if quarantine:
                    isolated = self.retirement.paths.root / quarantine
                    if isolated.exists() or isolated.is_symlink():
                        raise ValueError('peer deletion still has isolated material')
                with self.retirement._database() as db:
                    owner = dict(db.execute('SELECT * FROM cycle_rounds WHERE task_id=?', (plan['task_id'],)).fetchone())
                    receipts = CycleRoundMixin.input_inventory(db, owner['cycle_id'], owner['round_number'])
                if (owner['lifecycle'] != 'archived' or owner['archive_id'] != plan['archive_id']
                        or owner['revision'] != plan['revision']):
                    raise ValueError('peer deletion lifecycle changed')
                document = self.retirement.archives.load(owner)
                if document['receipts'] != receipts or receipts != json.loads(owner['cutoff_json']):
                    raise ValueError('peer deletion cutoff changed')
                return dict(path=item['path'], task_id=plan['task_id'], archive_id=plan['archive_id'],
                            identity_sha256=hashlib.sha256(canonical(_identity(item)).encode()).hexdigest())
        return None
