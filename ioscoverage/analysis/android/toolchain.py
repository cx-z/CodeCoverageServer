"""Installation-owned Java/helper selection; HTTP input never supplies executable paths."""

import hashlib
import json
import os
import re
from pathlib import Path
import xml.etree.ElementTree as ET
from zipfile import ZipFile
from ioscoverage.source_paths import repository_path


def digest(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("toolchain file is unavailable")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_helper(home):
    """Verify the operator-owned report installation independently of packaging."""
    home = Path(home).resolve()
    manifest = json.loads((home / "engine.json").read_bytes())
    if manifest.get("schema_version") != 1 or manifest.get("jacoco_version") != "0.8.16":
        raise ValueError("invalid Android helper installation")
    source_root = repository_path(os.environ.get("COVERAGE_ANDROID_SDK_ROOT", "../android_sdk")) / "helper"
    expected_sources = {p.relative_to(source_root).as_posix() for p in (source_root / "src/main/java").rglob("*.java")}
    expected_sources.update(("build.gradle","gradle.lockfile","gradle/verification-metadata.xml","engine-profile.json"))
    if set(manifest["sources"]) != expected_sources:
        raise ValueError("helper source inventory differs")
    for relative,sha in manifest["sources"].items():
        if digest(source_root / relative) != sha:
            raise ValueError("helper installation is stale")
    jars = {p.name:digest(p) for p in (home / "lib").iterdir()}
    if jars != manifest["jars"]:
        raise ValueError("helper installed jar bytes differ")
    namespace = {"v":"https://schema.gradle.org/dependency-verification"}
    checks = ET.parse(source_root / "gradle/verification-metadata.xml")
    allowed = {artifact.attrib["name"]:{s.attrib["value"] for s in artifact.findall("v:sha256",namespace)}
        for artifact in checks.findall(".//v:artifact",namespace) if artifact.attrib["name"].endswith(".jar")}
    profile = json.loads((source_root / 'engine-profile.json').read_bytes())
    if manifest.get('profile') != profile or digest(home / 'upstream/org.jacoco.core-0.8.16.jar') != profile['upstream_core_sha256']:
        raise ValueError('engine profile lineage differs')
    if jars.get(profile['patched_core_filename']) != profile['patched_core_sha256'] or 'org.jacoco.core-0.8.16.jar' in jars:
        raise ValueError('derived core differs or upstream shadows profile')
    with ZipFile(home / 'lib' / profile['patched_core_filename']) as archive:
        marker = json.loads(archive.read('META-INF/coverage-engine-profile.json'))
    if marker != {key:profile[key] for key in ('id','memory_bytes','operations','upstream_core_sha256')}:
        raise ValueError('derived core provenance differs')
    allowed[profile['patched_core_filename']] = {profile['patched_core_sha256']}
    for name,sha in jars.items():
        if name == "android-coverage-helper.jar":
            continue
        if sha not in allowed.get(name,set()):
            raise ValueError("untrusted helper dependency")
    if "android-coverage-helper.jar" not in jars:
        raise ValueError("helper implementation missing")
    return manifest


def load(runtime_root):
    """Verify installed Java/helper selection; request input supplies no paths."""
    path = Path(runtime_root) / "config/android_analysis.json"
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 65536:
        raise ValueError("Android analyzer is not configured")
    config = json.loads(path.read_bytes())
    if set(config) != {"java", "helper_home"}:
        raise ValueError("invalid Android analyzer configuration")
    java, home = repository_path(config["java"]), repository_path(config["helper_home"])
    if not java.is_file() or java.name != "java" or not os.access(java,os.X_OK):
        raise ValueError("Java installation is unavailable")
    release = java.parent.parent / 'release'
    if not release.is_file() or not re.search(r'(?m)^JAVA_VERSION="21[.\+"]',release.read_text()):
        raise ValueError('validated Java 21 installation is required')
    manifest = verify_helper(home)
    jars = manifest['jars']
    identity = dict(jacoco_version="0.8.16",policy="android-strict-lines/1",jars=jars,
                    engine_profile=manifest['profile'],
                    java_sha256=digest(java),sources=manifest["sources"],
                    java_release_sha256=digest(release),
                    policy_sources={p.name:digest(p) for p in Path(__file__).parent.glob('*.py')})
    storage = Path(__file__).resolve().parents[2] / 'storage'
    identity['policy_sources'].update({'storage/'+name:digest(storage / name) for name in
        ('android_class.py','android_smap.py','android_smap_lines.py','android_source_mapping.py','android_bundle.py','android_agp_policy.py',
         'android_dex.py','android_probe.py','android_d8_policy.py','android_exec.py',
         'android_formal_contract.py','android_formal_evidence.py','android_independent_contract.py','android_fixed_contract.py','android_raw.py',
         'android_source_projection.py','android_source_scope.py','android_measurability.py')})
    configuration = Path(__file__).resolve().parents[2]/'coverage_classification.py'
    identity['policy_sources']['coverage_classification.py'] = digest(configuration)
    mapping = Path(__file__).parent.parent / 'mapping'
    identity['policy_sources'].update({'mapping/'+name:digest(mapping / name) for name in
        ('jvm_source_non_executable.py','source_non_executable.py','source_comments.py','file_classification.py')})
    materials = storage.parent / 'android_materials'
    identity['policy_sources'].update({'android_materials/'+p.name:digest(p)
                                       for p in materials.glob('*.py')})
    return java,home,identity
