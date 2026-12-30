"""Bounded, non-extracting validation of immutable Android analysis archives."""

from contextlib import contextmanager
from collections.abc import Mapping
import hashlib
import json
import stat
import zlib
from pathlib import PurePosixPath
from zipfile import ZipFile, BadZipFile

from .android_class import class_identity, jacoco_class_id
from .android_apk import package_identity
from .android_dex import defined_classes
from .android_d8_policy import generated_origin,validate_generated
from .android_agp_policy import exclusion_reason
from .android_source_mapping import source_mappings
from . import MaterialError, GIT_SHA_PATTERN, SHA256_PATTERN


def invalid():
    """Avoids reflecting attacker-controlled archive data or credentials in errors."""
    raise MaterialError("invalid_android_bundle", "Android artifact identity or archive is invalid")


class _Entries(Mapping):
    """Keep the directory, not the uncompressed APK and all class bytes."""
    def __init__(self, archive, infos):
        self.archive = archive
        self.entries = {i.filename: i for i in infos if not i.is_dir()}
        self.unread = set(self.entries)

    def __len__(self):
        return len(self.entries)

    def __iter__(self):
        return iter(self.entries)

    def __getitem__(self, name):
        self.unread.discard(name)
        return self.archive.read(self.entries[name])

    def verify_remaining(self):
        for name in self.unread:
            with self.archive.open(self.entries[name]) as stream:
                while stream.read(1024 * 1024):
                    pass


def read_archive(path, budget):
    """Materialize only for consumers that explicitly need a full snapshot."""
    with _open_archive(path, budget) as entries:
        return dict(entries)


@contextmanager
def _open_archive(path, budget):
    """Checks every entry before reading; ZIP paths never reach the filesystem."""
    try:
        with ZipFile(path) as archive:
            infos = archive.infolist()
            if len(infos) > 200000 or sum(i.file_size for i in infos) > budget:
                invalid()
            names = set()
            for item in infos:
                name = item.filename
                mode = item.external_attr >> 16
                if (name in names or not name or name.startswith("/") or "\\" in name or "\x00" in name
                    or any(p in ("", ".", "..") for p in name.rstrip("/").split("/"))
                    or stat.S_ISLNK(mode) or (stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR))
                    or item.compress_type not in (0, 8)
                    or item.flag_bits & 1 or item.file_size > max(1, item.compress_size) * 200):
                    invalid()
                names.add(name)
            entries = _Entries(archive, infos)
            yield entries
            entries.verify_remaining()
    except (BadZipFile, OSError, RuntimeError, ValueError, OverflowError, zlib.error, NotImplementedError, EOFError):
        invalid()


def document(raw, maximum_bytes=64 * 1024 * 1024):
    """Rejects duplicate JSON keys in security-sensitive archive indexes."""
    if len(raw) > maximum_bytes:
        invalid()
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                invalid()
            result[key] = value
        return result
    try:
        return json.loads(raw, object_pairs_hook=pairs)
    except (ValueError, UnicodeError, TypeError, RecursionError):
        invalid()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def validate_bundle(paths, manifest, repository, budget, *, receipt=None):
    """Binds package metadata, exact snapshots and pre-JaCoCo bytes to one Build."""
    with _open_archive(paths["apk"], budget) as apk, _open_archive(paths["analysis_bundle"], budget) as bundle:
        return _validate(apk, bundle, manifest, repository, receipt)


def _validate(apk, bundle, manifest, repository, receipt):
    scope = None
    try:
        metadata = document(apk["assets/coverage/build.json"], 65536)
        identity = {k: manifest[k] for k in ("schema_version", "platform", "coverage_engine", "build_id", "cycle_id", "git_sha", "target_sha_at_build", "merge_base_sha", "application_id", "variant", "version_name", "version_code", "jacoco_version", "process_scope")}
        if not isinstance(metadata, dict) or any(metadata.get(k) != v for k, v in identity.items()):
            invalid()
        if set(metadata) - set(identity) - {"server_url", "run_upload_token", "run_aggregation_contract"}:
            invalid()
        if "run_aggregation_contract" in metadata and metadata["run_aggregation_contract"] != "android-run-aggregation/1":
            invalid()
        if "AndroidManifest.xml" not in apk or not any(n.startswith("classes") and n.endswith(".dex") for n in apk):
            invalid()
        package = package_identity(apk["AndroidManifest.xml"])
        if package != {"package": manifest["application_id"], "versionName": manifest["version_name"], "versionCode": manifest["version_code"]}:
            invalid()
        source_bytes = bundle["source-index.json"]
        source_sha = digest(source_bytes)
        sources = document(source_bytes)
        del source_bytes
        classes = document(bundle["class-index.json"])
        pipeline = document(bundle["build-chain.json"])
        if set(sources) != {"schema_version", "roots", "files"} or type(sources["schema_version"]) is not int or sources["schema_version"] not in (1,2):
            invalid()
        if set(classes) != {"schema_version", "classes"} or type(classes["schema_version"]) is not int or classes["schema_version"] not in (1,2) or not classes["classes"]:
            invalid()
        pipeline_fields = {"schema_version", "build_id", "variant", "modules", "source_before_sha256", "source_after_sha256", "transforms", "dex_generated", "instrumentation_exclusions"}
        version = pipeline.get("schema_version")
        if version in (2, 3):
            pipeline_fields.add("pipeline")
        if version == 3:
            pipeline_fields.add('source_scope_sha256')
        if set(pipeline) != pipeline_fields or type(version) is not int or version not in (1,2,3) or pipeline["build_id"] != manifest["build_id"] or pipeline["variant"] != manifest["variant"]:
            invalid()
        if version in (2, 3):
            proof = pipeline["pipeline"]
            if set(proof) != {"toolchain","plugins","artifacts","modules"} or proof["toolchain"] != manifest["toolchain"] or not isinstance(proof["plugins"],list) or not proof["plugins"] or not isinstance(proof["artifacts"],list) or not isinstance(proof['modules'],list):
                invalid()
            for plugin in proof["plugins"]:
                if set(plugin) != {"type","filename","sha256"} or not isinstance(plugin["type"],str) or not plugin["type"]:
                    invalid()
                if plugin["sha256"] is not None and (not isinstance(plugin["sha256"],str) or not SHA256_PATTERN.fullmatch(plugin["sha256"])):
                    invalid()
            for artifact in proof["artifacts"]:
                if set(artifact) != {"component","filename","sha256","namespace"} or not artifact["component"] or not artifact["filename"] or not SHA256_PATTERN.fullmatch(artifact["sha256"]):
                    invalid()
        if pipeline["source_before_sha256"] != source_sha or pipeline["source_after_sha256"] != pipeline["source_before_sha256"]:
            invalid()
        if not isinstance(pipeline["transforms"], dict) or not isinstance(pipeline["dex_generated"], list):
            invalid()
        roots = {}
        for root in sources["roots"]:
            fields = {"source_root_id", "kind", "commit", "gitlink_path"}
            if sources["schema_version"] == 2 and root.get("kind") in ("main","embedded"):
                fields.add("gitlinks")
                if "gitlink_parent_source_root_id" in root:
                    fields.add("gitlink_parent_source_root_id")
            if sources["schema_version"] == 2 and root.get("kind") == "generated":
                fields.update(("parent_source_root_id","generation"))
            if set(root) != fields or root["source_root_id"] in roots or root["kind"] not in (("main","embedded","generated") if sources["schema_version"] == 2 else ("main", "embedded")):
                invalid()
            if not isinstance(root["source_root_id"], str) or not root["source_root_id"] or len(root["source_root_id"]) > 128:
                invalid()
            if not isinstance(root["commit"], str) or not GIT_SHA_PATTERN.fullmatch(root["commit"]):
                invalid()
            if root["kind"] == "main" and (root["commit"] != manifest["git_sha"] or root["gitlink_path"] is not None):
                invalid()
            if root["kind"] == "embedded" and root["gitlink_path"] is not None:
                # Verify the parent tree's gitlink, never expand it into the MR diff.
                if "gitlink_parent_source_root_id" not in root and repository.gitlink_commit(manifest["git_sha"], root["gitlink_path"]) != root["commit"]:
                    invalid()
            roots[root["source_root_id"]] = root
        project_modules = {}
        if version in (2, 3):
            for module in pipeline['pipeline']['modules']:
                fields = {'module_id','namespace','variant','source_root_id','commit'}
                if 'kind' in module:
                    fields.add('kind')
                if set(module) != fields or module.get('kind','source') not in ('source','precompiled') or not module['variant'] or module['module_id'] in project_modules:
                    invalid()
                root = roots[module['source_root_id']]
                if root['kind'] == 'generated' or module['commit'] != root['commit']:
                    invalid()
                project_modules[module['module_id']] = module
        for root in roots.values():
            if sources["schema_version"] == 2 and root["kind"] in ("main","embedded"):
                if not isinstance(root["gitlinks"],dict):
                    invalid()
                for path,commit in root["gitlinks"].items():
                    if not isinstance(path,str) or PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts or not isinstance(commit,str) or not GIT_SHA_PATTERN.fullmatch(commit):
                        invalid()
                    if root["kind"] == "main" and repository.gitlink_commit(manifest["git_sha"],path) != commit:
                        invalid()
                if "gitlink_parent_source_root_id" in root:
                    parent = roots[root["gitlink_parent_source_root_id"]]
                    if parent["kind"] != "embedded" or parent["gitlinks"].get(root["gitlink_path"]) != root["commit"]:
                        invalid()
            if root["kind"] == "generated":
                parent = roots[root["parent_source_root_id"]]
                if version not in (2, 3) or parent["kind"] == "generated" or root["commit"] != parent["commit"] or root["gitlink_path"] is not None:
                    invalid()
                module = project_modules[root['generation']['module_id']]
                if module['source_root_id'] != root['parent_source_root_id']:
                    invalid()
        files = {}
        expected = {"source-index.json", "class-index.json", "build-chain.json"}
        if version == 3:
            from .android_source_scope import validate as validate_scope
            scope_bytes = bundle['source-scope.json']
            scope = document(scope_bytes)
            if pipeline['source_scope_sha256'] != digest(scope_bytes):
                invalid()
            validate_scope(scope, git_sha=manifest['git_sha'], variant=manifest['variant'],
                           application_id=manifest['application_id'],
                           toolchain=manifest['toolchain'], repository=repository, source_index=sources)
            expected.add('source-scope.json')
        for source in sources["files"]:
            if set(source) != {"source_root_id", "path", "archive_path", "sha256", "module_id"}:
                invalid()
            if not isinstance(source["module_id"], str) or not source["module_id"] or len(source["module_id"]) > 255:
                invalid()
            key = (source["source_root_id"], source["path"])
            path = source["path"]
            if any(char in path for char in ("\0", "\n", "\r", "\t", "\\")):
                invalid()
            if key in files or path.startswith("/") or str(PurePosixPath(path)) != path or ".." in PurePosixPath(path).parts:
                invalid()
            root = roots[source["source_root_id"]]
            raw = bundle[source["archive_path"]]
            if source["archive_path"] in expected or digest(raw) != source["sha256"]:
                invalid()
            expected.add(source["archive_path"])
            if root["kind"] == "main" and repository.source_bytes(manifest["git_sha"], path) != raw:
                invalid()
            files[key] = source
        for root_id,root in roots.items():
            if root["kind"] != "generated":
                continue
            generation = root["generation"]
            if set(generation) != {"module_id","tasks"} or not generation["module_id"] or not generation["tasks"]:
                invalid()
            outputs = {}
            for task in generation["tasks"]:
                if set(task) != {"task","inputs_sha256","outputs"} or not task["task"].startswith(generation["module_id"]+":") or not SHA256_PATTERN.fullmatch(task["inputs_sha256"]):
                    invalid()
                for path,sha in task["outputs"].items():
                    if path in outputs and outputs[path] != sha:
                        invalid()
                    outputs[path] = sha
            actual = {path:source["sha256"] for (candidate,path),source in files.items() if candidate == root_id and source["module_id"] == generation["module_id"]}
            if outputs != actual or not actual:
                invalid()
        names, modules = set(), set()
        artifact_components = {a["component"] for a in pipeline.get("pipeline", {}).get("artifacts", [])}
        for item in classes["classes"]:
            fields = {"name", "archive_path", "sha256", "compiler_path", "compiler_sha256", "module_id", "source_root_id", "source_path", "source_status", "class_id", "probe_count"}
            if classes['schema_version'] == 2:
                fields.update(('source_module_id','source_mappings','artifact_origins'))
            if set(item) != fields:
                invalid()
            if not isinstance(item["module_id"], str) or not item["module_id"] or len(item["module_id"]) > 255:
                invalid()
            if item["name"] in names:
                invalid()
            names.add(item["name"])
            modules.add(item["module_id"])
            for name, sha in ((item["archive_path"], item["sha256"]), (item["compiler_path"], item["compiler_sha256"])):
                raw = bundle[name]
                if not raw.startswith(b"\xca\xfe\xba\xbe") or digest(raw) != sha or b"$jacocoInit" in raw:
                    invalid()
                expected.add(name)
            if item["sha256"] != item["compiler_sha256"]:
                # Actual before/after bytes and ordered transitions are mandatory;
                # a free-form pipeline_id never authorizes a mismatch.
                chain = pipeline["transforms"].get(item["name"])
                if not chain or chain[0]["before"] != item["compiler_sha256"] or chain[-1]["after"] != item["sha256"]:
                    invalid()
                for previous, following in zip(chain, chain[1:]):
                    if previous["after"] != following["before"]:
                        invalid()
                for step in chain:
                    if set(step) != {"transform", "before", "after"} or not step["transform"]:
                        invalid()
            actual_name, source_file = class_identity(bundle[item["archive_path"]])
            compiler_name, compiler_source = class_identity(bundle[item["compiler_path"]])
            if actual_name != item["name"] or compiler_name != actual_name or compiler_source != source_file:
                invalid()
            if item["source_status"] == "bound":
                source = files[(item["source_root_id"], item["source_path"])]
                if source["module_id"] != item.get('source_module_id',item["module_id"]) or PurePosixPath(source["path"]).name != source_file:
                    invalid()
                if classes['schema_version'] == 2 and project_modules[source['module_id']].get('kind','source') != 'source':
                    invalid()
            elif item["source_status"] == "generated/no_source" and version in (2, 3):
                basename = item["name"].rsplit('/',1)[-1].split('$',1)[0]
                if basename not in ('R','BuildConfig','Manifest') or source_file not in (None,basename+'.java') or item["source_root_id"] is not None or item["source_path"] is not None or not exclusion_reason(item["name"],manifest["toolchain"]["agp"]):
                    invalid()
                namespace = item['name'].rsplit('/',1)[0].replace('/','.')
                if item['module_id'].startswith('external:'):
                    if not any(artifact['component'] == item['module_id'][len('external:'):] and artifact['namespace'] == namespace for artifact in pipeline['pipeline']['artifacts']):
                        invalid()
                elif project_modules[item['module_id']]['namespace'] != namespace:
                    invalid()
            elif item['source_status'] == 'inline/no_source' and classes['schema_version'] == 2:
                if item['source_root_id'] is not None or item['source_path'] is not None or item['module_id'].startswith('external:'):
                    invalid()
            elif item["source_status"] != "external/no_source" or item["source_root_id"] is not None or item["source_path"] is not None or not item["module_id"].startswith("external:"):
                invalid()
            if classes['schema_version'] == 2 and item['source_status'] != 'bound' and item['source_module_id'] is not None:
                invalid()
            if classes['schema_version'] == 2 and not item['module_id'].startswith('external:') and item['module_id'] not in project_modules:
                invalid()
            if classes['schema_version'] == 2:
                origins = item['artifact_origins']
                if not isinstance(origins,list) or origins != sorted(set(origins)) or not set(origins).issubset(artifact_components):
                    invalid()
                if item['module_id'].startswith('external:shared-class:'):
                    if len(origins) < 2 or item['module_id'] != 'external:shared-class:'+item['compiler_sha256']:
                        invalid()
        if classes['schema_version'] == 2:
            by_name = {item['name']:item for item in classes['classes']}
            for item in classes['classes']:
                try:
                    expected_mappings = source_mappings(item,by_name,bundle.__getitem__)
                except ValueError:
                    invalid()
                if item['source_mappings'] != expected_mappings:
                    invalid()
        packaged = {}
        for name in apk:
            if name.startswith("classes") and name.endswith(".dex"):
                for internal_name, detail in defined_classes(apk[name], details=True).items():
                    if internal_name in packaged:
                        invalid()
                    packaged[internal_name] = detail
        # The JaCoCo runtime is not instrumented business input. No user-controlled
        # module or package exclusion list can hide missing business classes.
        generated = {}
        for item in pipeline["dex_generated"]:
            if set(item) != {"name", "origin"} or item["name"] in generated:
                invalid()
            name, origin = item["name"], item["origin"]
            if generated_origin(name,names) != origin:
                invalid()
            generated[name] = origin
        extra = set(packaged) - names - {name for name in packaged if name.startswith("org/jacoco/agent/rt/")}
        if extra != set(generated) or not names.issubset(packaged):
            invalid()
        indexed = {item['name']:item for item in classes['classes']}
        for name in extra:
            original = indexed[generated[name]]
            raw = bundle[original['archive_path']]
            validate_generated(name,packaged[name],class_identity(raw,details=True)[3],
                               (jacoco_class_id(raw),original['name'],original['probe_count']))
        excluded = {item["name"]: reason for item in classes["classes"]
                    for reason in [exclusion_reason(item["name"], manifest["toolchain"]["agp"])] if reason}
        if pipeline["instrumentation_exclusions"] != excluded:
            invalid()
        for item in classes["classes"]:
            raw = bundle[item["archive_path"]]
            class_id = jacoco_class_id(raw)
            if item["class_id"] != str(class_id) or type(item["probe_count"]) is not int or item["probe_count"] < 0:
                invalid()
            actual = packaged[item["name"]]["probe_binding"]
            if packaged[item['name']]['accessor_signature'] not in (None,'()[Z') and int.from_bytes(raw[6:8],'big') < 55:
                invalid()
            companion = packaged.get(item['name']+'$-CC')
            if actual is None and companion is not None and item['name']+'$-CC' in generated:
                actual = companion['probe_binding']
            if item["name"] in excluded:
                if item["probe_count"] != 0 or actual is not None:
                    invalid()
            elif item["probe_count"]:
                if actual != (class_id, item["name"], item["probe_count"]):
                    invalid()
            elif actual is not None and actual != (class_id, item["name"], 0):
                invalid()
            elif actual is None and class_identity(raw, details=True)[2]:
                invalid()
        if not any(item["source_status"] == "bound" and item["probe_count"] > 0 for item in classes["classes"]):
            invalid()
        if not set(pipeline["transforms"]).issubset(names):
            invalid()
        if sorted(modules) != pipeline["modules"] or set(bundle) != expected:
            invalid()
    except (KeyError, TypeError, AttributeError, IndexError, UnicodeError, ValueError):
        invalid()
    if receipt is not None:
        return receipt(pipeline, classes, sources, scope, bundle.__getitem__)
