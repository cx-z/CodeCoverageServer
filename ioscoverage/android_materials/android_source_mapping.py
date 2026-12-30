"""Exact SMAP class aliases to immutable source snapshots, shared by build and receipt."""

from pathlib import PurePosixPath
from .android_class import class_identity
from .android_smap import kotlin_map


def source_mappings(item,classes,read):
    """Never resolve a SMAP filename by basename or by the builder's live filesystem."""
    if item['source_status'] not in ('bound','inline/no_source'):
        return {}
    name,source,smap = class_identity(read(item['archive_path']),debug=True)
    files,lines = kotlin_map(smap)
    result = {}
    for file_id,(filename,alias) in files.items():
        if filename == 'fake.kt' and alias == 'kotlin/jvm/internal/FakeKt' and lines.uses_only_line(file_id,1):
            result[str(file_id)] = dict(class_name=alias,source_root_id=None,source_path=None,source_module_id=None,source_status='synthetic/not_measurable')
            continue
        target = classes.get(alias)
        if target is None and alias == filename and filename == source and item['source_status'] == 'bound':
            target = item
        if target is None:
            raise ValueError('SMAP class alias is absent: '+alias)
        _,actual_source = class_identity(read(target['archive_path']))
        if actual_source != filename:
            raise ValueError('SMAP class alias SourceFile differs')
        if target['source_status'] == 'bound':
            if PurePosixPath(target['source_path']).name != filename:
                raise ValueError('SMAP fixed source filename differs')
            result[str(file_id)] = dict(class_name=target['name'],source_root_id=target['source_root_id'],source_path=target['source_path'],
                source_module_id=target.get('source_module_id',target['module_id']),source_status='bound')
        else:
            result[str(file_id)] = dict(class_name=target['name'],source_root_id=None,source_path=None,source_module_id=None,source_status='external/no_source')
    if item['source_status'] == 'inline/no_source':
        # Inline-generated lambdas can contain only the external declaration
        # (e.g. viewModels' factory lambda), with no caller line in their SMAP.
        # Keep those explicitly source-less; any real caller mapping still binds.
        primary = [result[str(file_id)] for file_id,(filename,_) in files.items() if filename == source]
        if not primary or any(
                result[str(file_id)]['source_status'] == 'bound' for file_id,(filename,_) in files.items() if filename == source):
            raise ValueError('inline/no_source declaration is not external: '+name)
    elif files:
        primary = [result[str(file_id)] for file_id,(filename,_) in files.items() if filename == source]
        if not any(value['source_status'] == 'bound' and value['source_root_id'] == item['source_root_id'] and
                   value['source_path'] == item['source_path'] for value in primary):
            raise ValueError('primary SourceFile is not bound to its actual SMAP declaration')
    return result
