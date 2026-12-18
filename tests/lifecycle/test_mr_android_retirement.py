"""Real Android formal/raw/fixed closure through the MR retirement branch."""

import json
import unittest

from ioscoverage.lifecycle.mr_retirement import MRRoundRetirement
from ioscoverage.storage.android_formal_contract import FIXED_FORMAT
from ioscoverage.storage.reports import CoverageReportStore
from tests.lifecycle import test_android_shared_fixed as fixtures


class AndroidMRRetirementTests(unittest.TestCase):
    def setUp(self):
        self.fixture=fixtures.AndroidSharedFixedTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.f=self.fixture.f
        self.cleaner=MRRoundRetirement(self.f.paths)

    def candidates(self,retiring):
        candidates,keepers,retained,blocked=[],[],[],[]
        self.cleaner._android(self.f.cycle,{self.f.build},retiring,candidates,keepers,retained,blocked)
        return candidates,keepers,retained,blocked

    def test_surviving_formal_protects_current_raw_and_shared_fixed(self):
        directory,_=self.fixture.publisher.formal(self.f.new)
        candidates,keepers,retained,blocked=self.candidates([])
        self.assertIn('android_surviving_formal_or_recovery',blocked)
        self.assertIn(self.f.new.relative_to(self.f.paths.root).as_posix(),[p['path'] for p in keepers])
        self.assertNotIn(self.fixture.fixed['directory'].relative_to(self.f.paths.root).as_posix(),[p['path'] for p in candidates])
        self.assertEqual(retained[0]['reason'],'shared_fixed_consumer')
        CoverageReportStore(self.f.paths.analysis_dir,None)._load_state(self.f.cycle,self.fixture.publisher.state(directory))

    def test_releasing_all_formals_selects_complete_raw_and_exact_fixed_object(self):
        directory,_=self.fixture.publisher.formal(self.f.new)
        candidates,keepers,retained,blocked=self.candidates({directory})
        self.assertFalse(blocked)
        paths={p['path'] for p in candidates}
        self.assertEqual(paths,{p.relative_to(self.f.paths.root).as_posix() for p in (self.f.old,self.f.new,self.fixture.fixed['directory'])})
        self.assertFalse(keepers)
        self.assertFalse(retained)
        self.assertTrue(all(any(row[0]=='complete.json' for row in p['tree']) for p in candidates))

    def test_unattributed_recovery_directory_blocks_retirement(self):
        unknown=self.f.paths.analysis_dir/'android-build'/self.f.cycle/self.f.build/('d'*64)
        unknown.mkdir()
        _,_,_,blocked=self.candidates([])
        self.assertIn('unknown_android_recovery',blocked)

    def test_external_fixed_damage_never_releases_the_closure(self):
        directory,_=self.fixture.publisher.formal(self.f.new)
        role=self.fixture.fixed['directory']/'source-index.json'
        role.write_bytes(b'corrupt')
        with self.assertRaises(Exception):
            self.candidates({directory})
