"""Cycle-bounded model-only intake with no Build/Run/scheduler mutation."""

import copy
import json
from zipfile import ZipFile

from ioscoverage.analysis.android.measurability import create
from ioscoverage.storage.android_measurability import publish_context, publish_head
from ioscoverage.storage.android_source_scope import _hash, COMMIT
from ioscoverage.storage.common import CoverageStoreError
from ioscoverage.integrations.git_repository import GitRepositoryError


class SourceScopeStoreMixin:
    def _scope_build_inputs(self,cycle,model):
        """Select only ready Builds at this round/head and the exact target variant."""
        with self._database() as db:
            rows=db.execute("SELECT id,manifest_json,manifest_sha256 FROM builds WHERE cycle_id=? AND round_number=? AND git_sha=? AND artifact_state='ready' ORDER BY id",
                (cycle['id'],cycle['round_number'],model['git_sha'])).fetchall()
        return [(dict(row),json.loads(row['manifest_json'])) for row in rows if
                json.loads(row['manifest_json']).get('variant')==model['variant']]

    def register_source_scope(self, cycle_id, model):
        """Validate fixed Git facts outside the writer guard, then publish under it."""
        cycle = self.get_cycle(cycle_id)
        definition = self.project_definition(cycle['project'])
        if definition.platform != 'android':
            raise CoverageStoreError('source_scope_platform_mismatch', 'Source scope requires an Android Cycle')
        repository = self.project_registry.repository(cycle['project'])
        try:
            if not isinstance(model, dict) or model.get('compiler_inputs') != []:
                raise ValueError('model-only import cannot claim observed compilation')
            _hash(model['git_sha'],COMMIT)
            if repository._run(['cat-file', '-t', model['git_sha']]).stdout.strip() != 'commit':
                raise ValueError('source scope commit is unavailable')
            if model['toolchain'] != dict(agp='8.10.1', gradle='8.13', kotlin='1.8.10', jdk='21'):
                raise ValueError('unsupported source scope toolchain')
            if model['application_id'] not in definition.allowed_application_ids:
                raise ValueError('source scope application identity is not registered')
            document = create(project=definition.project, git_sha=model['git_sha'], variant=model['variant'],
                rules=definition.coverage_classification, scope=model, repository=repository)
            builds=self._scope_build_inputs(cycle,model)
            for build,manifest in builds:
                if manifest['application_id']!=model['application_id']:
                    raise ValueError('source scope application differs from the existing Build')
                descriptor=manifest['artifacts']['analysis_bundle']
                path=self._build_directory(cycle['id'],build['id'])/'artifacts'/descriptor['filename']
                self._verify_persisted_file(path,descriptor['size'],descriptor['sha256'])
                with ZipFile(path) as bundle:
                    from .android_bundle import document as parse_document
                    index=parse_document(bundle.read('source-index.json'))
                checked=copy.deepcopy(model)
                checked['compiler_inputs']=[{k:s[k] for k in ('source_root_id','module_id','path','sha256')} for s in index['files']]
                # Known same-head App inputs veto a contradictory model even
                # without an applicable Run or instruction row. They do not turn
                # a model-only context into a compilation or hit declaration.
                create(project=definition.project,git_sha=model['git_sha'],variant=model['variant'],
                    rules=definition.coverage_classification,scope=checked,source_index=index)
        except (ValueError, KeyError, TypeError, GitRepositoryError) as error:
            raise CoverageStoreError('invalid_android_source_scope', 'Source scope is invalid or conflicts with App inputs') from error
        with self._mutation_lock:
            current = self.get_cycle(cycle_id)
            if current.get('lifecycle', 'active') != 'active' or current.get('status') != 'active':
                raise CoverageStoreError('cycle_round_ended', 'Source scope cannot update an ended Cycle')
            if self._scope_build_inputs(current,model)!=builds:
                raise CoverageStoreError('source_scope_inputs_changed','App inputs changed during scope validation; retry the import')
            reference = publish_context(self.data_dir.parent/'analysis', cycle['id'], document,
                                        evidence_database=self.database_path)
            publish_head(self.data_dir.parent/'analysis', cycle['id'], document, reference,
                         database_path=self.database_path)
        return reference
