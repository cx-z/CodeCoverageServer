"""Explicit, bounded MCP output projections over already verified domain facts."""
import json

SUMMARY_FIELDS = ('changed_new_side','measurable','covered','uncovered','not_measurable','unknown',
                  'changed_line_coverage_percent','partially_covered','marked_unreachable')
FILE_FIELDS = ('file_id','repo_relative_path',*SUMMARY_FIELDS)
EVIDENCE_FIELDS = frozenset(('build_id','git_sha','input_set_sha256','export_sha256','source_root_id',
    'historical_line','historical_line_number','updated_at','kind','start_line','start_column','end_line',
    'end_column','count','covered','missed','reason','source','historical_evidence','module_id','instruction_evidence'))


def pick(document, fields):
    """Copies only declared public fields; internal paths never pass through by default."""
    return {key:document[key] for key in fields if key in document}


def file(document):
    """Provides all status filters, including partial counts absent in legacy descriptors."""
    return {**pick(document,FILE_FIELDS),'partially_covered':document.get('partially_covered',0),
            'marked_unreachable':document.get('marked_unreachable',0)}


def evidence(value, depth=0):
    """Bounds nested engine evidence while keeping explicit truncation at the row level."""
    if depth > 5:
        return None
    if isinstance(value,dict):
        return {k:evidence(v,depth+1) for k,v in value.items() if k in EVIDENCE_FIELDS}
    if isinstance(value,list):
        return [evidence(v,depth+1) for v in value[:16]]
    if isinstance(value,str):
        return value[:512] if not value.startswith(('/', 'file:')) else None
    if value is None or type(value) in (int,float,bool):
        return value
    return None


def evidence_truncated(value, depth=0):
    """Reports nested proof limits as well as the outer region-list limit."""
    if depth>5:
        return value is not None
    if isinstance(value,str):
        return len(value)>512
    if isinstance(value,list):
        return len(value)>16 or any(evidence_truncated(v,depth+1) for v in value[:16])
    if isinstance(value,dict):
        return any(evidence_truncated(v,depth+1) for k,v in value.items() if k in EVIDENCE_FIELDS)
    return False


def line(row):
    """Keeps classification independent from partial/manual subsets and source availability."""
    source=row.get('source_text')
    clipped=source.encode()[:4096].decode('utf-8','ignore') if isinstance(source,str) else None
    result=pick(row,('new_line_number','state','reason','proof_kind','coverage_source','coverage_engine','source_text_sha256',
                     'partially_covered','can_mark_unreachable'))
    result.update(source_text=clipped,source_status='unavailable' if source is None else 'truncated' if clipped!=source else 'available',
                  annotation_id=row.get('marked_unreachable'),marked_unreachable=bool(row.get('marked_unreachable')),
                  evidence=evidence(row.get('evidence')),instruction_evidence=evidence(row.get('instruction_evidence')),
                  regions=[evidence(r) for r in row.get('regions',[])[:16]],
                  region_count=len(row.get('regions',[])),evidence_truncated=any(evidence_truncated(row.get(key)) for key in ('regions','evidence','instruction_evidence')))
    result['evidence_origin']=('build_export' if row.get('evidence') else 'formal_report' if row.get('regions') or row.get('instruction_evidence') else 'measurement_proof' if row.get('can_mark_unreachable') or row.get('marked_unreachable') or row.get('partially_covered') else 'none')
    result['measurement_status']=('measured' if row.get('state')=='covered' or result['evidence_origin']!='none' else 'not_measurable' if row.get('state')=='not_measurable' else 'unknown')
    if len(json.dumps(result,ensure_ascii=False).encode())>8192:
        result.update(regions=[],evidence=None,instruction_evidence=None,evidence_truncated=True)
    return result


def matches(row, state):
    """Filters subset labels without removing them from the uncovered base category."""
    if not state:
        return True
    if state in ('partially_covered','marked_unreachable'):
        return bool(row.get(state))
    return row.get('state') == state
