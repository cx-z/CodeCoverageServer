"""Android projection boundaries over real fixed Git objects."""
import copy
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from . import test_mr_presentation as harness
from ioscoverage.analysis.mr_presentation import MergeRequestPresentation
from ioscoverage.analysis.android.history import source_mapping


class AndroidHistoryTests(unittest.TestCase):
    def test_mapping_digest_reuses_snapshot_and_invalidates_new_source_pairs(self):
        """Memoization preserves the exact evidence digest as lazy mappings grow."""
        from unittest.mock import patch
        from ioscoverage.analysis.android.correspondence import SourceCorrespondence
        from ioscoverage.analysis.android.publication import identity
        files = [dict(source_root_id='main',module_id=':app',path=path,archive_path=path,sha256='a'*64)
                 for path in ('One.kt','Two.kt')]
        bundle = {'source-index.json':json.dumps(dict(roots=[dict(source_root_id='main',kind='main')],files=files)).encode(),
                  'One.kt':b'one\n', 'Two.kt':b'two\n'}
        mapping = SourceCorrespondence(bundle,bundle,source_mapping)
        with patch('ioscoverage.analysis.android.correspondence.identity', wraps=identity) as hashed:
            empty = mapping.digest()
            self.assertEqual(mapping.digest(),empty)
            mapping.get(('main','One.kt',1))
            first = mapping.digest()
            self.assertNotEqual(first,empty)
            self.assertEqual(mapping.digest(),first)
            mapping.get(('main','Two.kt',1))
            second = mapping.digest()
            self.assertNotEqual(second,first)
            self.assertEqual(mapping.digest(),second)
            self.assertEqual(hashed.call_count,3)
        expected = identity([dict(root='main',path=f['path'],mapping=[(1,1)],old=f,historical_path=f['path'],current=f)
                             for f in files])
        self.assertEqual(second,expected)

    def setUp(self):
        """Reuse the isolated Git harness, with independent Android line evidence."""
        self.f = harness.MRPresentationTests()
        self.f.setUp()
        self.addCleanup(self.f.tearDown)
        self.f.projector = MergeRequestPresentation(self.f.repository,SimpleNamespace(platform='android'),
            SimpleNamespace(get_build=lambda key:self.f.builds[key]))
        self.old = self.evidence()

    def evidence(self,misses=()):
        """Compiler/exec proof has its separate real helper verifier."""
        f = self.f
        entry = f.make_evidence(f.a,f.original)
        build = f.builds[entry['build_id']]
        # Match CoverageStore.get_build: the public facade exposes parsed manifest.
        build['manifest'] = dict(variant='debug',application_id='fixture',process_scope='main',scope_policy='all',jacoco_version='0.8.16')
        entry['inputs'] = dict(cycle_id=f.cycle,build_id=build['id'],manifest_sha256=build['manifest_sha256'])
        entry['payload'] = dict(coverage_engine='jacoco',lines={('File.swift',i):dict(line=i,source_root_id='main',
            covered=1,missed=int(i in misses),state='uncovered' if i in misses else 'covered') for i in range(1,14)})
        return entry

    def test_edit_shift_restore_and_partial(self):
        """Each old snapshot maps directly to current; partial cannot turn green."""
        f = self.f
        old = self.evidence((2,))
        sha = f.commit({'File.swift':'\n'+f.original.replace('execute_08()','changed_08()')})
        states,_ = f.project(sha,[old])
        self.assertEqual([states['File.swift'][i] for i in (2,3,9)],['covered','uncovered','uncovered'])
        sha = f.commit({'File.swift':f.original})
        self.assertEqual(f.project(sha,[old])[0]['File.swift'][8],'covered')

    def test_exact_current_zero_does_not_erase_old_hit(self):
        """Both evidence orders retain the independently complete old hit."""
        current = self.evidence(range(1,14))
        for evidence in ([current,self.old],[self.old,current]):
            self.assertTrue(all(v == 'covered' for v in self.f.project(self.f.a,evidence)[0]['File.swift'].values()))

    def test_copy_and_unique_rename(self):
        """Matching copied text cannot create Git identity."""
        f = self.f
        sha = f.commit({'Copy.swift':f.original})
        self.assertTrue(all(v == 'uncovered' for v in f.project(sha,[self.old])[0]['Copy.swift'].values()))
        f.git('rm','Copy.swift'); f.git('mv','File.swift','Renamed.swift'); f.git('commit','-qm','rename')
        self.assertTrue(all(v == 'covered' for v in f.project(f.git('rev-parse','HEAD'),[self.old])[0]['Renamed.swift'].values()))

    def test_ambiguity_and_newline_bytes(self):
        """Repeated rows and changed newline bytes do not silently inherit."""
        valid,ambiguous = source_mapping('same\nsame\n','same\n')
        self.assertFalse(valid); self.assertTrue(ambiguous)
        self.assertFalse(source_mapping('code\r\n','code\n')[0])

    def test_published_variant_and_module_are_bound(self):
        """A same-text Build from another variant or module cannot supply green."""
        f=self.f
        current=self.evidence(range(1,14))
        published=dict(build_id=current['build_id'],details={})
        for entry in (self.old,current):
            entry['payload']['source_bindings']={'File.swift':dict(source_root_id='main',module_id=':app')}
        old_build=f.builds[self.old['build_id']]
        manifest=old_build['manifest'];manifest['variant']='otherDebug'
        diff=dict(base_sha=f.base,start_sha=f.base,head_sha=f.a)
        result=f.projector.project(f.cycle,diff,[self.old,current],published)
        self.assertFalse(any(l['state']=='covered' for d in result['details'].values() for l in d['lines']))
        manifest['variant']='debug'
        self.old['payload']['source_bindings']['File.swift']['module_id']=':other'
        result=f.projector.project(f.cycle,diff,[self.old,current],published)
        self.assertFalse(any(l['state']=='covered' for d in result['details'].values() for l in d['lines']))

    def test_public_build_manifest_preserves_hits_and_marks_modified_lines_red(self):
        """Production's parsed manifest must not degrade every independent input."""
        f = self.f
        for build in f.builds.values():
            build.pop('manifest_json', None)
        sha = f.commit({'File.swift':f.original.replace('execute_08()', 'changed_08()')})
        result = f.projector.project(f.cycle, dict(base_sha=f.base,start_sha=f.base,head_sha=sha),
                                     [self.old], dict(build_id=self.old['build_id'],details={}))
        lines = next(iter(result['details'].values()))['lines']
        self.assertEqual(next(l for l in lines if l['new_line_number']==8)['state'], 'uncovered')
        self.assertEqual(next(l for l in lines if l['new_line_number']==7)['state'], 'covered')

    def test_unavailable_source_does_not_erase_valid_complete_hit(self):
        """One broken independent export remains a local unknown beside valid history."""
        missing=dict(build_id=self.old['build_id'],payload=None,error='evidence_unavailable')
        states,_=self.f.project(self.f.a,[missing,self.old])
        self.assertTrue(all(value=='covered' for value in states['File.swift'].values()))

    def java_evidence(self):
        """Bind two measured Java rows to the current fixed source and public Build shape."""
        f = self.f
        f.git('rm','File.swift')
        sha = f.commit({'Model.java': 'class Model {\n static int a() { return 1; }\n'
            ' static int b(boolean flag) { return flag ? 1 : 2; }\n}\n'})
        entry = self.evidence()
        f.builds[entry['build_id']]['git_sha'] = sha
        entry['payload'] = dict(coverage_engine='jacoco',
            source_bindings={'Model.java': dict(source_root_id='main',module_id=':app')},
            lines={('Model.java',number):dict(line=number,source_root_id='main',covered=1,
                missed=int(number==3),state='uncovered' if number==3 else 'covered') for number in (2,3)})
        return entry,dict(base_sha=f.base,start_sha=f.base,head_sha=sha)

    def test_current_partial_stays_red_with_missing_or_unavailable_history(self):
        """An unrelated historical failure cannot remove a proven current row from the ratio."""
        current,diff = self.java_evidence()
        old = self.evidence()
        old['payload'] = copy.deepcopy(current['payload'])
        self.f.builds[old['build_id']]['git_sha'] = diff['head_sha']
        del old['payload']['lines']['Model.java',3]
        unavailable = dict(build_id=old['build_id'],payload=None,error='evidence_unavailable')
        published = dict(build_id=current['build_id'],details={})
        baseline = self.f.projector.project(self.f.cycle,diff,[current],published)
        self.assertEqual((baseline['summary']['measurable'],baseline['summary']['covered'],
                          baseline['summary']['uncovered'],baseline['summary']['changed_line_coverage_percent']),
                         (4,1,3,25.0))
        for covered,missed in ((1,1),(0,2)):
            current['payload']['lines']['Model.java',3].update(covered=covered,missed=missed)
            for history in (old,unavailable):
                for entries in ([history,current],[current,history]):
                    with self.subTest(covered=covered,unavailable=history is unavailable,order=entries[0] is current):
                        result = self.f.projector.project(self.f.cycle,diff,entries,published)
                        self.assertEqual(result['summary'],baseline['summary'])
                        rows = next(d['lines'] for d in result['details'].values()
                                    if d['file']['repo_relative_path']=='Model.java')
                        self.assertEqual(next(l['state'] for l in rows if l['new_line_number']==3),'uncovered')

    def test_valid_history_still_completes_current_partial_but_wrong_binding_cannot(self):
        """Only a bound historical complete hit can replace current red, in either order."""
        current,diff = self.java_evidence()
        old = self.evidence()
        old['payload'] = copy.deepcopy(current['payload'])
        self.f.builds[old['build_id']]['git_sha'] = diff['head_sha']
        old['payload']['lines']['Model.java',3].update(missed=0,state='covered')
        wrong = copy.deepcopy(old)
        wrong['payload']['source_bindings']['Model.java']['module_id'] = ':other'
        published = dict(build_id=current['build_id'],details={})
        for history,expected in ((old,'covered'),(wrong,'uncovered')):
            for entries in ([history,current],[current,history]):
                result = self.f.projector.project(self.f.cycle,diff,entries,published)
                rows = next(d['lines'] for d in result['details'].values()
                            if d['file']['repo_relative_path']=='Model.java')
                self.assertEqual(next(l['state'] for l in rows if l['new_line_number']==3),expected)

    def test_published_current_partial_stays_red_when_independent_evidence_is_unavailable(self):
        """Completion-verified current raw counters also survive an independent read failure."""
        current,diff = self.java_evidence()
        published = dict(build_id=current['build_id'],details={'model':dict(
            file=dict(repo_relative_path='Model.java'),lines=[dict(coverage_engine='jacoco',
                new_line_number=3,state='uncovered',source_text=' static int b(boolean flag) { return flag ? 1 : 2; }',
                instruction_evidence=dict(covered=1,missed=1))])})
        unavailable = dict(build_id=current['build_id'],payload=None,error='evidence_unavailable')
        result = self.f.projector.project(self.f.cycle,diff,[unavailable],published)
        rows = next(d['lines'] for d in result['details'].values()
                    if d['file']['repo_relative_path']=='Model.java')
        self.assertEqual(next(l['state'] for l in rows if l['new_line_number']==3),'uncovered')

    def test_snapshot_diff_ignores_git_color_configuration(self):
        """Use real Git with process-local configuration, without changing any Git config file."""
        with patch.dict(os.environ,{'GIT_CONFIG_COUNT':'1','GIT_CONFIG_KEY_0':'color.ui',
                                    'GIT_CONFIG_VALUE_0':'always'}):
            self.assertEqual(source_mapping('one\ntwo\n','one\nchanged\n'),({1:1},set()))

    def test_new_text_alone_cannot_supply_history(self):
        """Without a completed same-Build hit, identical current text stays red."""
        states,_=self.f.project(self.f.a,[self.evidence(range(1,14))])
        self.assertFalse(any(value=='covered' for value in states['File.swift'].values()))

    def test_legacy_reference_shape_and_optional_transport_labels(self):
        """Old exact-key JSON remains intact; optional labels cannot inject headers."""
        from ioscoverage.server.mr_coverage_resolver import extension_transport
        report=dict(generation=1,updated_at='2026-01-01T00:00:00Z',current_build_id=self.old['build_id'],
            summary=dict(covered=1),build_diff=dict(head_sha=self.f.a),summary_api='/fixture',
            coverage_engine='jacoco',platform='android',variant='primaryDebug',build_source_files=[])
        original=json.loads(json.dumps(report))
        compatible,headers=extension_transport(dict(report=report))
        self.assertEqual(set(compatible['report']),{'generation','updated_at','current_build_id','summary','build_diff','summary_api'})
        self.assertEqual(headers['X-Coverage-Engine'],'jacoco')
        self.assertEqual(headers['X-Coverage-Variant'],'primaryDebug')
        self.assertEqual(report,original)
        report['variant']='unsafe\r\nheader'
        self.assertNotIn('X-Coverage-Variant',extension_transport(dict(report=report))[1])

    def test_compiler_origin_cannot_alias_a_user_source_root(self):
        """A user root resembling a compiler tag still requires fixed-source proof."""
        from ioscoverage.analysis.android.correspondence import SourceCorrespondence
        index=json.dumps(dict(roots=[],files=[])).encode()
        mapping=SourceCorrespondence({'source-index.json':index},{'source-index.json':index},source_mapping)
        self.assertIsNone(mapping.get(('@compiler','no_line',1)))

    def test_formal_source_rename_uses_fixed_git_identity(self):
        """A unique main-tree rename maps sources; copying another file supplies no identity."""
        from ioscoverage.analysis.android.renames import unique_paths
        from ioscoverage.analysis.android.correspondence import SourceCorrespondence
        f=self.f
        f.git('mv','File.swift','Renamed.swift');f.git('commit','-qm','unique rename')
        sha=f.git('rev-parse','HEAD')
        renames=unique_paths(f.repository,f.a,sha)
        self.assertEqual(renames,{'Renamed.swift':'File.swift'})
        def bundle(path):
            return {'source-index.json':json.dumps(dict(roots=[dict(source_root_id='main',kind='main')],
                files=[dict(source_root_id='main',module_id=':app',path=path,archive_path='source',sha256='a'*64)])).encode(),
                'source':f.original.encode()}
        mapping=SourceCorrespondence(bundle('File.swift'),bundle('Renamed.swift'),source_mapping,renames)
        self.assertEqual(mapping.get(('main','Renamed.swift',1)),('main','File.swift',1))
        sha=f.commit({'Copy.swift':f.original})
        self.assertNotIn('Copy.swift',unique_paths(f.repository,f.a,sha))
