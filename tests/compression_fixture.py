"""Generated native coverage fixture for real APFS/LLVM pipeline verification."""

import hashlib
import json
import os
import re
import subprocess
import uuid
import zipfile
from contextlib import ExitStack
from pathlib import Path

from ioscoverage.integrations.xcode_artifacts import XcodeArtifactValidator
from ioscoverage.runtime import RuntimePaths
from ioscoverage.storage.coverage_store import CoverageStore
from tests.helpers import project_registry


def create_workspace(root, padding_bytes=2*1024*1024):
    """Register generated immutable Build/Run inputs; no production data is referenced."""

    root = Path(root)
    repository = root/'ExampleApp'
    repository.mkdir()
    env = dict(os.environ, DEVELOPER_DIR='/Applications/Xcode263.app/Contents/Developer')
    def run(*args, **kwargs):
        return subprocess.run(args, check=True, env=env, capture_output=True, text=True, **kwargs).stdout.strip()
    def git(*args):
        return run('git', '-C', str(repository), *args)
    def identity(path):
        h = hashlib.sha256()
        with path.open('rb') as source:
            for b in iter(lambda: source.read(1024*1024), b''):
                h.update(b)
        return dict(size=path.stat().st_size, sha256=h.hexdigest(), filename=path.name)
    git('init')
    git('config', 'user.name', 'Coverage Tests')
    git('config', 'user.email', 'coverage@example.invalid')
    source = repository/'main.c'
    source.write_text('int main(void) { return 0; }\n')
    git('add', '.')
    git('commit', '-m', 'base')
    base = git('rev-parse', 'HEAD')
    source.write_text(
        'volatile const unsigned char padding['+str(padding_bytes)+'] = {1};\n'
        'int main(int argc, char **argv) {\n'
        '  if (argc > 1) return padding[argc];\n'
        '  return 0;\n}\n')
    git('add', '.')
    git('commit', '-m', 'instrumented fixture')
    head = git('rev-parse', 'HEAD')
    binary = root/'fixture.bin'
    run('xcrun', 'clang', '-g', '-fprofile-instr-generate', '-fcoverage-mapping',
        '-o', str(binary), 'main.c', cwd=repository)
    dsym = root/'fixture.dSYM'
    run('xcrun', 'dsymutil', str(binary), '-o', str(dsym))
    archive = root/'fixture.dSYM.zip'
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as target:
        for p in dsym.rglob('*'):
            if p.is_file():target.write(p, p.relative_to(root))
    raw = root/'run.profraw'
    subprocess.run([str(binary)], check=True, env=dict(env, LLVM_PROFILE_FILE=str(raw)))
    uuid_value = re.search(r'UUID:\s+([A-Fa-f0-9-]{36})',run('xcrun','dwarfdump','--uuid',str(binary)))[1].lower()
    paths = RuntimePaths.from_root(root/'runtime')
    paths.prepare_directories()
    registry = project_registry(repository)
    paths.projects_file.write_text(json.dumps(registry.to_document()))
    store = CoverageStore(paths.database, paths.data_dir, registry, XcodeArtifactValidator())
    cycle = store.create_cycle(dict(schema_version=1, project='ExampleApp', mr_iid='1',
        mr_url='https://git.example.test/mobile/ExampleApp/merge_requests/1',target_branch='main',
        base_sha=base, head_sha=head))
    bid = str(uuid.uuid4());rid = str(uuid.uuid4())
    manifest = dict(schema_version=1, build_id=bid, cycle_id=cycle['id'],git_sha=head,
        target_sha_at_build=base, merge_base_sha=base, coverage_binary='main_executable',
        bundle_id='com.example.coverage',app_version='1',bundle_version='1',xcode_version='26.3',
        swift_version='6.2',macho_uuids=dict(main_executable=[uuid_value],dsym=[uuid_value]),
        artifacts=dict(main_executable=identity(binary),dsym=dict(identity(archive),archive_format='zip')))
    with ExitStack() as stack:
        store.register_build(manifest,{role:(p.name,stack.enter_context(p.open('rb')))
            for role,p in [('main_executable',binary),('dsym',archive)]},512*1024*1024)
    metadata = dict(schema_version=1,run_id=rid,cycle_id=cycle['id'],build_id=bid,
        device_id=str(uuid.uuid4()),process_id=1,launch_id=str(uuid.uuid4()),
        captured_at='2026-01-01T00:00:00Z',app_state='active',trigger_reason='user_upload')
    with raw.open('rb') as stream:
        store.save_run(metadata,identity(raw)['sha256'],rid+'.profraw',stream,1024*1024)
    return paths, cycle['id'], bid
