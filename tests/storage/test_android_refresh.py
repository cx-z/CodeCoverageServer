"""Exercise the actual CLI against model-only, multi-round discovery."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import unittest
import uuid

from ioscoverage.lifecycle.runtime_lock import RuntimeProcessLock
from ioscoverage.runtime import RuntimePaths
from ioscoverage.storage import android_measurability as ctx
from tests.storage import test_android_measurability as storage
from refresh_android_materials import refresh


class RefreshTests(unittest.TestCase):
    def setUp(self):
        case = storage.AndroidModelIntakeTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.model = case.model
        f = self.f = case.fixture
        self.paths = RuntimePaths.from_root(f.root)
        self.paths.prepare_directories()
        self.paths.projects_file.write_text(json.dumps(f.registry_doc))
        with f.store._database() as db:
            import sqlite3
            with sqlite3.connect(self.paths.database) as dest:
                db.backup(dest)
        self.old = 'e'*64
        self.cycle = f.cycle['id']
        self.root = self.paths.analysis_dir

    def add(self, variant, sha=None, marker='a'):
        sha = sha or self.f.sha
        model = copy.deepcopy(self.model)
        model.update(variant=variant, git_sha=sha)
        model['roots'][0]['commit'] = sha
        model['components'][0].update(variant=variant, name=variant, commit=sha)
        model['exporter']['init_sha256'] = marker*64
        doc = storage.create(project='android', git_sha=sha, variant=variant, scope=model)
        doc['classifier_sha256'] = self.old
        ref = ctx.publish_context(self.root, self.cycle, doc)
        ctx.publish_head(self.root, self.cycle, doc, ref)
        return doc

    def test_discover_without_build_and_keep_ambiguity(self):
        self.add('primaryDebug')
        latest = self.add('primaryDebug', marker='b')
        self.add('otherDebug')
        self.add('primaryDebug', 'f'*40)
        before = {p:p.read_bytes() for p in self.root.rglob('*.json')}
        dry = refresh(self.paths, self.old)
        self.assertEqual(dry['heads'], 3)
        self.assertEqual(dry['builds'], 0)
        self.assertEqual(before, {p:p.read_bytes() for p in self.root.rglob('*.json')})
        for _ in range(2):
            self.assertEqual(refresh(self.paths, self.old, True), dry)
        facts = dict(project='android', git_sha=self.f.sha)
        self.assertIsNone(ctx.head_reference(self.root, self.cycle, **facts))
        ref = ctx.head_reference(self.root, self.cycle, variant='primaryDebug', **facts)
        self.assertEqual(ctx.head_context(self.root, self.cycle, ref, **facts)['scope'], latest['scope'])
        for path, raw in before.items():
            self.assertEqual(path.read_bytes(), raw)
        self.add('primaryDebug', marker='c')
        with self.assertRaises(ValueError):
            refresh(self.paths, self.old)

    def test_one_live_round_and_corrupt_ref(self):
        import sqlite3
        self.add('primaryDebug')
        with sqlite3.connect(self.paths.database) as db:
            db.execute("UPDATE cycle_rounds SET lifecycle='archived'")
        self.assertEqual(refresh(self.paths, self.old)['heads'], 0)
        with sqlite3.connect(self.paths.database) as db:
            db.execute("""INSERT INTO cycle_rounds(cycle_id,round_number,task_id,confirmation,lifecycle,head_sha)
                VALUES(?,2,?,'second','active',?)""", (self.cycle,str(uuid.uuid4()),self.f.sha))
        self.assertEqual(refresh(self.paths, self.old)['heads'], 1)
        ref = next(self.root.glob('android-measurability/*/heads/*/*.json'))
        ref.rename(ref.with_name('0'*64+'.json'))
        with self.assertRaises(ValueError):
            refresh(self.paths, self.old, True)

    def test_cli_lock_and_process_interruption(self):
        self.add('primaryDebug')
        cmd = [sys.executable, str(Path(__file__).resolve().parents[2]/'refresh_android_materials.py'),
               '--runtime', str(self.paths.root), '--source-policy', self.old, '--apply']
        with RuntimeProcessLock(self.paths.server_lock):
            self.assertNotEqual(subprocess.run(cmd, capture_output=True, timeout=15).returncode, 0)
        code = """import os,runpy,sys
from ioscoverage.storage import android_measurability as ctx
sys.argv = sys.argv[1:]
original = ctx._publish_reference
def interrupt(*a, **kw):
    original(*a, **kw)
    os._exit(71)
ctx._publish_reference = interrupt
runpy.run_path(sys.argv[0],run_name='__main__')
"""
        self.assertEqual(subprocess.run([cmd[0], '-c', code, *cmd[1:]], cwd=Path(cmd[1]).parent).returncode, 71)
        subprocess.run(cmd, check=True, stdout=subprocess.PIPE)
        self.assertEqual(refresh(self.paths,self.old)['heads'], 1)
