"""Request-confined coverage orchestration with fail-closed Cycle visibility."""
from datetime import datetime, timezone
import sqlite3

from ioscoverage.integrations.gitlab_mr import GitLabMRClientError
from ioscoverage.storage.analysis_state import AnalysisStateStoreError
from ioscoverage.storage.coverage_store import CoverageStoreError
from ioscoverage.storage.reports import CoverageReportError


def envelope(cycle_id, source, data=None, code='', retryable=False, next_action=''):
    """Creates a stable result whose diagnostic text never contains exception details."""
    return dict(schema_version=1,cycle_id=cycle_id,source=source,
                generated_at=datetime.now(timezone.utc).isoformat(),warnings=[],
                message=code or 'ok',data=data or {},
                error=dict(code=code,message=code or '',retryable=retryable,next_action=next_action))


class CoverageMcpService:
    """Combines existing fact owners without granting mutations beyond row annotations."""

    def __init__(self, config, principal):
        """Binds immutable collaborators for exactly one tool request."""
        self.config = config
        self.principal = principal
        self.store = config.coverage_store
        self.resolver = config.merge_request_coverage_resolver

    def cycle(self, cycle_id):
        """Checks ownership before loading any report, source, analysis, Build or Run facts."""
        if self.principal.role != 'admin' and not self.store.user_submitted_cycle(self.principal.user_id,cycle_id):
            raise CoverageStoreError('cycle_not_found','Cycle is not visible')
        return self.store.get_cycle(cycle_id)

    def call(self, name, arguments):
        """Direct tool calls share the HTTP consumer boundary, including nested calls."""
        from ioscoverage.lifecycle.reader_gate import ReaderGateError
        try:
            with self.store.reader_gate.read():
                return self._call(name, arguments)
        except ReaderGateError as error:
            return envelope(arguments.get('cycle_id'),'mr_projection',code=error.code,
                retryable=True,next_action='Retry later')

    def _call(self, name, arguments):
        """Maps safe domain errors into the tool envelope; no raw exception is exposed."""
        source = {'get_capabilities':'capabilities','list_cycles':'cycle_inventory','resolve_mr':'mr_identity',
                  'get_analysis_status':'analysis_state','get_build_run_status':'build_run_inventory'}.get(name,'mr_projection')
        cycle_id = arguments.get('cycle_id')
        try:
            if cycle_id:
                self.cycle(cycle_id)
            data = getattr(self,name)(**arguments)
            result = envelope(cycle_id, source, data)
            result['warnings'] = data.pop('warnings', [])
            from ioscoverage.server.mcp.output_contracts import output_schema
            from ioscoverage.server.mcp.validation import validate
            try:
                validate(result,output_schema(name))
            except CoverageStoreError:
                return envelope(cycle_id,source,code='output_contract_invalid',next_action='Contact the service administrator')
            return result
        except (CoverageStoreError,CoverageReportError,AnalysisStateStoreError,GitLabMRClientError) as error:
            code = error.code
            if isinstance(error,GitLabMRClientError) and code not in (
                    'mr_not_found','mr_not_open','mr_diff_refs_not_ready','project_not_registered','invalid_mr_url'):
                code='upstream_unavailable'
            retryable = code in ('upstream_unavailable','presentation_expired')
            action = ('Refresh summary, files and file detail; do not automatically retry writes' if code=='presentation_expired'
                      else 'Retry later' if retryable else 'Check permissions, inputs and build/run diagnostics')
            return envelope(cycle_id,source,code=code,retryable=retryable,next_action=action)
        except (OSError,sqlite3.Error,ValueError,KeyError,TypeError,AttributeError):
            return envelope(cycle_id,source,code='service_unavailable',retryable=True,next_action='Retry later')

    def get_capabilities(self):
        """Reports installed engine availability separately from receipt support."""
        from ioscoverage.analysis.android.toolchain import load
        from ioscoverage.server.config import SERVER_VERSION
        from ioscoverage.server.mcp.transport import PROTOCOLS
        try:
            load(self.config.data_dir.parent)
            android=True
        except (OSError,ValueError,KeyError,TypeError,AttributeError):
            android=False
        return dict(server_version=SERVER_VERSION,protocol_versions=list(PROTOCOLS),
            account=dict(role=self.principal.role,scopes=sorted(self.principal.scopes)),
            operations=dict(read=True,mark='mcp_line_mark' in self.principal.scopes,
                            revoke='mcp_line_mark' in self.principal.scopes),
            platforms=dict(ios=dict(coverage_engine='llvm',registration=True,analysis=True),
                           android=dict(coverage_engine='jacoco',registration=True,analysis=android)),
            limits=dict(page_size=100,default_page_size=50,request_bytes=65536,response_bytes=524288,
                        page_data_bytes=100000,source_line_bytes=4096,regions_per_line=16,evidence_bytes_per_line=8192),
            annotation_policy='Only user-explicitly-selected measurable uncovered lines without partial hits; '
                              'marked_unreachable and partially_covered remain subsets of uncovered')

    def list_cycles(self, cursor=None, limit=50, **filters):
        """Uses storage visibility filters before signed keyset continuation."""
        from ioscoverage.server.mcp.pagination import binding, decode, encode, timestamp
        for field in ('updated_after','updated_before'):
            if field in filters:
                filters[field]=timestamp(filters[field])
        if filters.get('updated_after','') > filters.get('updated_before','9999'):
            raise CoverageStoreError('invalid_fields','time range is reversed')
        bound=binding(self.principal.user_id,'list_cycles',filters)
        position=decode(self.config.token,bound,cursor,None)
        if position is not None and (not isinstance(position,list) or len(position)!=2 or
                                     not all(isinstance(x,str) for x in position)):
            raise CoverageStoreError('invalid_fields','cursor is invalid')
        rows=self.store.mcp_cycles(self.principal.user_id,self.principal.role=='admin',filters,position,limit)
        import json
        selected=[]; size=0
        for row in rows[:limit]:
            length=len(json.dumps(row,ensure_ascii=False).encode())
            if size+length>90000:
                break
            selected.append(row); size+=length
        for row in selected:
            definition=self.store.project_definition(row['project'])
            row.update(platform=definition.platform,coverage_engine=definition.coverage_engine,
                       web_url='/cycles/'+row['id'])
        next_cursor=(encode(self.config.token,bound,[selected[-1]['updated_at'],selected[-1]['id']])
                     if len(rows)>len(selected) and selected else None)
        return dict(cycles=selected,next_cursor=next_cursor,visibility='all' if self.principal.role=='admin' else 'submitted')

    def resolve_mr(self, mr_url):
        """Checks an existing Cycle's visibility before any upstream MR data is read."""
        from ioscoverage.integrations.gitlab_mr import normalize_mr_url
        client=self.config.gitlab_mr_client
        if client is None:
            raise CoverageStoreError('upstream_unavailable','MR service is unavailable')
        normalized=normalize_mr_url(mr_url,self.store.project_registry)
        cycle=self.store.find_cycle_by_merge_request(normalized.project.project,normalized.iid)
        if cycle:
            self.cycle(cycle['id'])
            owner=self.store.get_round(cycle['id'])
            if owner['lifecycle']=='archived':
                view=self.resolver.resolve_cycle_presentation(cycle['id'])
                observation=__import__('json').loads(owner['observed_json'])
                return dict(status='archived',cycle={'id':cycle['id']},mr={**view['mr'],'project':cycle['project'],'state':observation['state']},
                    page_version=view['page_version'],next_action='Read get_coverage_summary; formal Build details have retired')
        try:
            mr=client.fetch(mr_url)  # Submission semantics intentionally distinguish closed MRs.
            version=client.fetch_latest_version(mr_url)
            diff=dict(base_sha=mr.base_sha,start_sha=mr.start_sha,head_sha=mr.head_sha)
            status='ready' if version and version['diff']==diff else 'mr_diff_refs_not_ready'
        except GitLabMRClientError as error:
            if error.code not in ('mr_not_found','mr_not_open','mr_diff_refs_not_ready'):
                raise
            return dict(status=error.code,cycle=None if cycle is None else {'id':cycle['id']},
                        mr=None,page_version=None,next_action='Check MR state and diff refs in GitLab')
        if status=='ready' and cycle is None:
            status='cycle_not_found'
        return dict(status=status,cycle=None if cycle is None else {'id':cycle['id']},
            mr=dict(project=mr.project,iid=str(mr.iid),canonical_url=mr.web_url,state=mr.state,diff=diff),
            page_version=version['id'] if version else None,
            next_action='Submit this MR through the Web Cycle workbench' if cycle is None else
                        'Read get_coverage_summary' if status=='ready' else 'Wait for GitLab diff refs')

    def get_analysis_status(self, cycle_id, round_number=None):
        """Separates durable attempt status, live input waits, and retained formal success."""
        from ioscoverage.server.analysis_display import analysis_display_status
        owner=self.store.get_round(cycle_id,round_number)
        state_store=self.config.analysis_state_store.for_task(owner['task_id']) if round_number is not None else self.config.analysis_state_store
        state=state_store.get_state(cycle_id)
        fields=('status','requested_generation','completed_generation','running_generation','requested_at','started_at',
                'completed_at','attempt_count','latest_success_generation','latest_success_current_build_id',
                'error_code','error_stage')
        data={field:state.get(field) for field in fields}
        display=analysis_display_status(state,self.store)
        readiness=self.store.get_current_build_readiness(cycle_id)
        if state['status']=='idle' and readiness:
            display=readiness
        if owner['lifecycle']=='archived':
            display='archived'
            readiness=None
        data.update(display_status=display,input_readiness=readiness,
                    retained_success=state.get('latest_success_generation') is not None,
                    next_action={'waiting_build':'Register a Build matching the current Cycle head',
                                 'waiting_runs':'Upload test data for the current Build',
                                 'queued':'Wait for analysis','running':'Wait for analysis',
                                 'archived':'Read the final MR archive; old Build analysis and formal report have retired',
                                 'failed':'Inspect error_code/error_stage; an administrator may retry through Web/HTTP'}.get(display,'Read coverage summary'))
        return data

    def _view(self, cycle_id, presentation_id=None, page_version=None):
        """Resolves live identity before a paged read, preventing stale views from mixing."""
        if self.resolver is None:
            raise CoverageStoreError('upstream_unavailable','MR service is unavailable')
        owner=None
        if presentation_id is not None:
            owner=next((r for r in self.store.list_rounds(cycle_id) if r['archive_id']==presentation_id),None)
        view=self.resolver.resolve_cycle_presentation(cycle_id,**({'round_number':owner['round_number']} if owner else {}))
        if presentation_id is not None and (view.get('presentation_id')!=presentation_id or
                page_version is not None and view.get('page_version')!=page_version):
            raise CoverageReportError('presentation_expired','Refresh presentation identity')
        return view

    def get_coverage_summary(self, cycle_id, round_number=None):
        """Returns separately labelled current MR and immutable formal Build quantities."""
        from ioscoverage.server.mcp.projections import pick, SUMMARY_FIELDS
        cycle=self.cycle(cycle_id)
        definition=self.store.project_definition(cycle['project'])
        warnings=[]
        try:
            view=self._view(cycle_id) if round_number is None else self.resolver.resolve_cycle_presentation(cycle_id,round_number=round_number)
        except GitLabMRClientError:
            view=dict(status='projection_unavailable',projection=None,report=None)
            warnings.append('upstream_unavailable: current MR projection unavailable; formal report is separate')
        projection=view.get('projection')
        formal=view.get('report')
        if not view.get('report_retired') and formal is None and self.config.analysis_state_store.get_state(cycle_id).get('latest_success_generation') is not None:
            formal=self.config.report_store.get_report(cycle_id)
        current_head=(view.get('mr') or {}).get('diff',{}).get('head_sha') or cycle['head_sha']
        # Matching package at the live MR head is distinct from Cycle scheduler readiness.
        matching=self.store.mcp_matching_build(cycle_id,current_head)
        if formal is not None:
            formal={**formal,'summary':pick(formal['summary'],SUMMARY_FIELDS)}
        formal_fields=('generation','updated_at','current_build_id','summary','build_diff','coverage_engine','platform','variant','line_policy')
        return dict(round_number=view.get('round_number',cycle.get('round_number',1)),lifecycle=view.get('lifecycle',cycle.get('lifecycle','active')),
            retirement_status=view.get('retirement_status','not_eligible'),final_outcome=(view.get('input_outcome') or {}).get('status'),
            archive_id=view.get('archive_id'),archived_at=view.get('archived_at'),archives=self.store.archive_history(cycle_id),
            status=view['status'],platform=definition.platform,coverage_engine=definition.coverage_engine,
            cycle_head_sha=cycle['head_sha'],current_mr_head_sha=current_head,current_head_has_build=matching is not None,
            current_head_build_id=matching,page_version=view.get('page_version'),presentation_id=view.get('presentation_id'),
            mr=view.get('mr'),projection=None if projection is None else dict(source='mr_projection',
                strict_match=projection.get('strict_match',False),summary=pick(projection['summary'],SUMMARY_FIELDS),
                updated_at=projection.get('updated_at'),denominator='covered + uncovered; partial and marked are uncovered subsets'),
            formal_report=None if formal is None else dict(source='formal_report',**pick(formal,formal_fields)),
            analysis=self.get_analysis_status(cycle_id,round_number),web_url='/cycles/'+cycle_id,
            formal_web_url='/cycles/'+cycle_id,notice=view.get('notice'),warnings=warnings)

    def list_coverage_files(self, cycle_id, presentation_id=None, state=None, cursor=None, limit=50):
        """Lists the same issued presentation's file identities, subset counts and continuation."""
        from ioscoverage.server.mcp.pagination import binding,decode,page
        from ioscoverage.server.mcp.projections import file
        view=self._view(cycle_id,presentation_id)
        if not view.get('presentation_id') or view.get('projection') is None:
            raise CoverageReportError('report_not_available','No MR presentation is available')
        files=[]
        for entry in self.resolver.cycle_presentation_files(cycle_id,view['page_version'],view['presentation_id']):
            projected=file(entry)
            if state is None or projected.get(state,0)>0:
                files.append(projected)
        files.sort(key=lambda entry:entry['file_id'])
        bound=binding(self.principal.user_id,'list_coverage_files',dict(cycle_id=cycle_id,presentation_id=view['presentation_id'],state=state))
        start=decode(self.config.token,bound,cursor,0)
        selected,next_cursor=page(files,limit,start,self.config.token,bound)
        return dict(page_version=view['page_version'],presentation_id=view['presentation_id'],files=selected,
                    next_cursor=next_cursor,total=len(files))

    def get_file_coverage(self, cycle_id, page_version, presentation_id, file_id, state=None, cursor=None, limit=50):
        """Reads only changed source and evidence from a validated file/snapshot identity."""
        from ioscoverage.server.mcp.pagination import binding,decode,encode
        from ioscoverage.server.mcp.projections import file,line,matches
        self._view(cycle_id,presentation_id,page_version)
        bound=binding(self.principal.user_id,'get_file_coverage',dict(cycle_id=cycle_id,page_version=page_version,
                      presentation_id=presentation_id,file_id=file_id,state=state))
        start=decode(self.config.token,bound,cursor,0)
        detail=self.resolver.cycle_presentation_file_page(
            cycle_id,page_version,presentation_id,file_id,start,limit,
            lambda row: matches(row,state),line)
        selected=detail['lines']
        next_cursor=(encode(self.config.token,bound,detail['next_offset'])
                     if detail['next_offset'] is not None else None)
        return dict(page_version=page_version,presentation_id=presentation_id,file=file(detail['file']),
                    lines=selected,next_cursor=next_cursor,total=detail['total'],
                    warnings=['source_or_evidence_truncated'] if any(row['source_status']=='truncated' or
                              row['evidence_truncated'] for row in selected) else [])

    def get_build_run_status(self, cycle_id, build_id=None, cursor=None, limit=50):
        """Diagnoses safe inventory without exposing profiles, device IDs or artifact paths."""
        from ioscoverage.server.mcp.pagination import binding,decode,encode
        cycle=self.cycle(cycle_id)
        if build_id:
            build=self.store.get_build(build_id)
            if build['cycle_id'] != cycle_id:
                raise CoverageStoreError('build_not_found','Build does not belong to this Cycle')
        bound=binding(self.principal.user_id,'get_build_run_status',dict(cycle_id=cycle_id,build_id=build_id))
        position=decode(self.config.token,bound,cursor,None)
        if position is not None and (not isinstance(position,list) or len(position)!=3):
            raise CoverageStoreError('invalid_fields','cursor is invalid')
        rows=self.store.mcp_build_runs(cycle_id,build_id,position,limit)
        selected=rows[:limit]
        analysis=self.get_analysis_status(cycle_id)
        for row in selected:
            row['matches_cycle_head']=row['git_sha']==cycle['head_sha']
            if row['kind']=='build':
                row['analyzable']=row['state']=='ready' and row['eligible_run_count']>0
                reason=('artifacts_not_ready' if row['state']!='ready' else 'waiting_runs' if not row['eligible_run_count']
                        else 'different_head_may_supply_historical_evidence' if not row['matches_cycle_head'] else 'eligible')
            else:
                row['analyzable']=bool(row['analyzable']) and not row['has_error'] and row['state']=='uploaded'
                reason=('waiting_build' if row['state']=='pending_build' else 'run_not_analyzable' if not row['analyzable']
                        else 'different_head_may_supply_historical_evidence' if not row['matches_cycle_head'] else 'eligible')
            stored=self.store.get_build(row['id']) if row['kind']=='build' else self.store.get_run(row['id'])
            if stored.get('round_lifecycle')=='archived':
                reason='archived_round; retirement='+stored['retirement_state']
                row['analyzable']=False
            row.update(reason=reason,formal_current_build=row['build_id']==analysis['latest_success_current_build_id'],
                       report_inclusion='not_certified_by_receipt; read file evidence for completed provenance')
        next_cursor=(encode(self.config.token,bound,[selected[-1][k] for k in ('received_at','kind','id')]) if len(rows)>limit else None)
        return dict(items=selected,next_cursor=next_cursor,analysis=analysis)

    def set_line_unreachable(self, cycle_id, **payload):
        """Performs exactly one user-requested row action through the shared Web domain boundary."""
        from ioscoverage.server.mr_line_mark_service import MRLineMarkService
        result=MRLineMarkService(self.store,self.resolver).write(cycle_id,self.principal,payload)
        # A refresh failure after a durable write must never be reported as a failed mutation.
        try:
            view=self._view(cycle_id)
            identity=dict(page_version=view.get('page_version'),presentation_id=view.get('presentation_id'))
        except (CoverageStoreError,CoverageReportError,AnalysisStateStoreError,GitLabMRClientError,
                OSError,sqlite3.Error,ValueError,KeyError,TypeError,AttributeError):
            identity=dict(page_version=None,presentation_id=None)
        return dict(annotation_id=result['annotation_id'],marked=result['marked'],line=payload['line'],
                    state='uncovered',**identity,refresh_required=identity['presentation_id'] is None)
