"""Closed output schemas shared by tool discovery, runtime validation and SDK acceptance."""
from ioscoverage.server.mcp.tools import obj, OUTPUT

S={'type':'string'}
NS={'type':['string','null']}
I={'type':'integer'}
NI={'type':['integer','null']}
B={'type':'boolean'}
N={'type':['number','null']}


def array(item):
    """Describes ordered bounded output records."""
    return {'type':'array','items':item}


def nullable(schema):
    """Allows an explicitly unavailable fact without inventing a default."""
    return {**schema,'type':['object','null']}

SUMMARY=obj(dict(changed_new_side=I,measurable=I,covered=I,uncovered=I,not_measurable=I,unknown=I,
                 changed_line_coverage_percent=N,partially_covered=I,marked_unreachable=I))
FILE=obj(dict(**SUMMARY['properties'],file_id=S,repo_relative_path=S))
DIFF=obj(dict(base_sha=NS,start_sha=NS,head_sha=NS))
MR=nullable(obj(dict(host=S,project_path=S,canonical_url=S,iid=S,project=S,state=S,diff=DIFF)))
ANALYSIS=obj(dict(status=S,requested_generation=I,completed_generation=I,running_generation=NI,requested_at=NS,
                  started_at=NS,completed_at=NS,attempt_count=I,latest_success_generation=NI,
                  latest_success_current_build_id=NS,error_code=NS,error_stage=NS,display_status=S,
                  input_readiness=NS,retained_success=B,next_action=S))
ARCHIVE=obj(dict(round_number=I,archive_id=S,archived_at=S,web_url=S))
CYCLE=obj(dict(current_round=I,id=S,schema_version=I,project=S,mr_iid=NS,mr_url=NS,target_branch=S,base_sha=S,head_sha=S,status=S,
               created_at=S,updated_at=S,build_count=I,run_count=I,platform=S,coverage_engine=S,web_url=S))
FORMAL=nullable(obj(dict(source=S,generation=I,updated_at=NS,current_build_id=S,summary=SUMMARY,build_diff=DIFF,
                         coverage_engine=S,platform=S,variant=NS,line_policy=S)))


def evidence_schema():
    """Uses references to keep discovery bounded while validating recursive engine evidence."""
    scalar={'type':['string','number','boolean','null']}
    props={k:scalar for k in ('build_id','git_sha','input_set_sha256','export_sha256','source_root_id',
        'historical_line','historical_line_number','updated_at','kind','start_line','start_column','end_line',
        'end_column','count','covered','missed','reason','module_id')}
    nested={'$ref':'#/$defs/evidence'}
    props.update(source=nested,instruction_evidence=nested,historical_evidence={'type':['array','null'],'items':nested,'maxItems':16})
    return nullable(obj(props))

EVIDENCE_REF={'$ref':'#/$defs/evidence'}

LINE=obj(dict(new_line_number=I,state=S,reason=NS,proof_kind={'type':'string','enum':['file_rule','component_model','project_declaration']},coverage_source=S,coverage_engine=S,source_text_sha256=NS,
              partially_covered=B,can_mark_unreachable=B,source_text=NS,source_status=S,annotation_id=NS,
              marked_unreachable=B,evidence_origin=S,measurement_status=S,evidence=EVIDENCE_REF,instruction_evidence=EVIDENCE_REF,
              regions=array(EVIDENCE_REF),region_count=I,evidence_truncated=B))
INVENTORY=obj(dict(kind=S,id=S,build_id=S,git_sha=NS,target_sha_at_build=NS,merge_base_sha=NS,platform=NS,
                  coverage_engine=NS,state=S,received_at=S,analyzable=B,has_error=I,eligible_run_count=NI,
                  matches_cycle_head=B,reason=S,formal_current_build=B,report_inclusion=S))
IDENTITY=dict(page_version=NS,presentation_id=NS)
DATA={
    'get_capabilities':obj(dict(server_version=S,protocol_versions=array(S),account=obj(dict(role=S,scopes=array(S))),
        operations=obj(dict(read=B,mark=B,revoke=B)),platforms=obj({platform:obj(dict(coverage_engine=S,
            registration=B,analysis=B)) for platform in ('ios','android')}),
        limits=obj({field:I for field in ('page_size','default_page_size','request_bytes','response_bytes',
                                         'page_data_bytes','source_line_bytes','regions_per_line','evidence_bytes_per_line')}),annotation_policy=S)),
    'list_cycles':obj(dict(cycles=array(CYCLE),next_cursor=NS,visibility=S)),
    'resolve_mr':obj(dict(status=S,cycle=nullable(obj(dict(id=S))),mr=MR,page_version=NS,next_action=S)),
    'get_coverage_summary':obj(dict(round_number=I,lifecycle=S,retirement_status=S,final_outcome=NS,archive_id=NS,archived_at=NS,archives=array(ARCHIVE),status=S,platform=S,coverage_engine=S,cycle_head_sha=S,current_mr_head_sha=S,
        current_head_has_build=B,current_head_build_id=NS,**IDENTITY,mr=MR,
        projection=nullable(obj(dict(source=S,strict_match=B,summary=SUMMARY,updated_at=NS,denominator=S))),
        formal_report=FORMAL,analysis=ANALYSIS,web_url=S,formal_web_url=S,notice=NS)),
    'list_coverage_files':obj(dict(**IDENTITY,files=array(FILE),next_cursor=NS,total=I)),
    'get_file_coverage':obj(dict(**IDENTITY,file=FILE,lines=array(LINE),next_cursor=NS,total=I)),
    'get_analysis_status':ANALYSIS,
    'get_build_run_status':obj(dict(items=array(INVENTORY),next_cursor=NS,analysis=ANALYSIS)),
    'set_line_unreachable':obj(dict(annotation_id=S,marked=B,line=I,state=S,**IDENTITY,refresh_required=B)),
}


def output_schema(name):
    """Builds a closed per-tool data object inside the versioned common result envelope."""
    return {**OUTPUT,'$defs':{'evidence':evidence_schema()},'properties':{**OUTPUT['properties'],'data':DATA[name]}}
