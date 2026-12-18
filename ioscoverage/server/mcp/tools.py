"""Discoverable strict tool input contracts and common result envelope."""
from ioscoverage.server.mcp.validation import validate
from ioscoverage.storage.coverage_store import CoverageStoreError


def obj(properties, required=()):
    """Builds a closed object schema so unknown fields cannot become authority."""
    return dict(type='object', properties=properties, required=list(required), additionalProperties=False)


def string(maximum=128, pattern=None):
    """Builds a bounded textual field."""
    return dict(type='string', minLength=1, maxLength=maximum, **({'pattern': pattern} if pattern else {}))

UUID = string(36, r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
HASH = string(64, r'[0-9a-f]{64}')
PAGE = string(19, r'[1-9][0-9]{0,18}')
STATES = ['covered', 'uncovered', 'partially_covered', 'not_measurable', 'unknown', 'marked_unreachable']
PAGING = {'limit': dict(type='integer', minimum=1, maximum=100), 'cursor': string(2048)}
IDENTITY = dict(cycle_id=UUID, page_version=PAGE, presentation_id=HASH, file_id=HASH)
SCHEMAS = {
    'get_capabilities': obj({}),
    'list_cycles': obj(dict(project=string(), mr_iid=PAGE, status=dict(type='string', enum=['active', 'archived']),
                            updated_after=string(40), updated_before=string(40), **PAGING)),
    'resolve_mr': obj(dict(mr_url=string(2048)), ['mr_url']),
    'get_coverage_summary': obj(dict(cycle_id=UUID,round_number=dict(type='integer',minimum=1,maximum=10**9)), ['cycle_id']),
    'list_coverage_files': obj(dict(cycle_id=UUID, presentation_id=HASH, state=dict(type='string', enum=STATES), **PAGING), ['cycle_id']),
    'get_file_coverage': obj(dict(**IDENTITY, state=dict(type='string', enum=STATES), **PAGING), IDENTITY),
    'get_analysis_status': obj(dict(cycle_id=UUID), ['cycle_id']),
    'get_build_run_status': obj(dict(cycle_id=UUID, build_id=UUID, **PAGING), ['cycle_id']),
    'set_line_unreachable': obj(dict(**IDENTITY, action=dict(type='string', enum=['mark', 'revoke']),
                                    line=dict(type='integer', minimum=1, maximum=2**63-1), annotation_id=UUID),
                                [*IDENTITY, 'action', 'line']),
}
DESCRIPTIONS = {
    'get_capabilities': 'Discover installed platforms, account scopes, and bounded query limits.',
    'list_cycles': 'List only Cycles visible to this account; filters apply before pagination.',
    'resolve_mr': 'Resolve a registered MR URL without creating a Cycle.',
    'get_coverage_summary': 'Read current MR projection or a read-only archived round. Supply round_number for an older archive; formal reports retire after archival.',
    'list_coverage_files': 'List files in the current issued MR presentation; refresh on expiration.',
    'get_file_coverage': 'Read bounded changed lines, source and provenance in an issued presentation.',
    'get_analysis_status': 'Diagnose waiting, running, failed and retained successful analysis.',
    'get_build_run_status': 'Read paged safe Build/Run inventory and current-head readiness.',
    'set_line_unreachable': 'Mark ONE user-explicitly-selected eligible current MR line or revoke its annotation. '
                            'Obtain explicit user instruction before calling. Never infer or batch marks. '
                            'On presentation_expired refresh summary/files/detail; never automatically retry a write.',
}
OUTPUT = obj(dict(schema_version=dict(type='integer', enum=[1]), cycle_id=dict(type=['string','null']),
                  source=dict(type='string'), generated_at=dict(type='string'), warnings=dict(type='array', items=dict(type='string')),
                  message=dict(type='string'), data=dict(type='object'),
                  error=obj(dict(code=dict(type='string'), message=dict(type='string'), retryable=dict(type='boolean'),
                                 next_action=dict(type='string')), ['code','message','retryable','next_action'])),
             ['schema_version','cycle_id','source','generated_at','warnings','message','data','error'])


def definitions():
    """Publishes the same schemas used to validate each call."""
    from ioscoverage.server.mcp.output_contracts import output_schema
    return [dict(name=name, description=DESCRIPTIONS[name], inputSchema=schema, outputSchema=output_schema(name),
                 annotations=dict(readOnlyHint=name != 'set_line_unreachable', destructiveHint=False,
                                  idempotentHint=True, openWorldHint=False)) for name,schema in SCHEMAS.items()]


def validate_call(name, arguments):
    """Rejects unknown tools/fields and conditional revoke identity before business work."""
    if name not in SCHEMAS:
        raise CoverageStoreError('invalid_fields', 'unknown tool')
    validate(arguments, SCHEMAS[name])
    if name == 'set_line_unreachable' and (('annotation_id' in arguments) != (arguments['action'] == 'revoke')):
        raise CoverageStoreError('invalid_fields', 'revoke requires annotation_id; mark does not accept it')
