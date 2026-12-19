"""Read-only Cycle and extension adapters over durable final MR archives."""

import copy

from ioscoverage.storage.reports import CoverageReportError


class MRArchiveReader:
    """Uses only round location, archive bytes and existing permission boundaries."""

    def __init__(self,store,load_document):
        self.store=store
        # The resolver owns bounded single-flight validation; returned values are immutable.
        self.load_document=load_document

    def snapshot(self,cycle_id,page_version,presentation_id,*,extension=False):
        owners=self.store.list_rounds(cycle_id)
        owner=next((r for r in owners if r['archive_id']==presentation_id and r['lifecycle']=='archived'),None)
        if owner is None:
            raise CoverageReportError('presentation_expired','Final MR archive identity changed')
        document=self.load_document(owner)
        if document['observation']['page_version']!=page_version:
            raise CoverageReportError('page_version_unverified','Page version does not match the archive')
        if extension and self.store.get_round(cycle_id)['archive_id']!=presentation_id:
            raise CoverageReportError('presentation_expired','The current testing round must be refreshed')
        snapshot=document['snapshot']
        return document,snapshot

    def view(self,owner,*,extension=False):
        document=self.load_document(owner)
        snapshot=document['snapshot']
        if extension and self.store.get_round(owner['cycle_id'])['archive_id']!=owner['archive_id']:
            raise CoverageReportError('presentation_expired','The current testing round must be refreshed')
        view=copy.deepcopy(document['view'])
        retirement=self.store.retirement_status(owner)
        outcome=document.get('input_outcome',{})
        view.update(status='archived' if document['had_successful_report'] else 'diff_only',
            lifecycle='archived',platform=document['platform'],round_number=owner['round_number'],archive_id=owner['archive_id'],
            archived_at=document['archived_at'],presentation_id=owner['archive_id'],should_poll=False,
            can_annotate=True,can_manage_mr_line_marks=False,report_retired=True,
            analysis_origin=copy.deepcopy(document['analysis_origin']),archives=self.store.archive_history(owner['cycle_id']),
            retirement_status=retirement,input_outcome={key:outcome.get(key) for key in
                ('status','projection_error','analysis_error','analysis_stage','annotation_outcome')},
            notice=('Final MR archive (read only). '+('Analysis inputs have retired; remaining data verified.' if retirement=='complete'
                else 'Analysis input retirement: '+retirement+'.')),
            projection={key:copy.deepcopy(snapshot[key]) for key in ('summary','files','strict_match')})
        view['projection']['updated_at']=snapshot.get('coverage_updated_at')
        if outcome.get('status')=='coverage_unavailable':
            view['status']='coverage_unavailable'
            view['notice']+=' Final coverage unavailable; rows are unknown and coverage percentage is null.'
        elif outcome.get('status')=='completed_with_errors':
            view['notice']+=' Accepted work ended with errors; see input outcome audit.'
        if not extension:
            view['report']=None
            view['analysis']['display_status']='archived'
        else:
            view['projection'].pop('updated_at',None)
            self._extension_fields(view['projection'])
            # Archived MR data is always the schema-2 MR view, never a formal endpoint.
            view['projection']['strict_match']=False
            view['status']='analysis_failed' if view['analysis']['status']=='failed' else 'ready'
            view['should_poll']=True
            if not document['had_successful_report']:
                view.update(can_annotate=False,projection=None,presentation_id=None,status='report_not_available',should_poll=False)
            view['analysis']={key:view['analysis'][key] for key in ('status','requested_generation','completed_generation')}
            fields=('schema_version','status','can_annotate','should_poll','mr','cycle','analysis','report','page_version','presentation_id','projection')
            return {key:view[key] for key in fields}
        return view

    def detail(self,cycle_id,page_version,presentation_id,file_id,*,extension=False):
        document,snapshot=self.snapshot(cycle_id,page_version,presentation_id,extension=extension)
        return self.detail_from_snapshot(document,snapshot,page_version,presentation_id,file_id,extension=extension)

    def detail_from_snapshot(self,document,snapshot,page_version,presentation_id,file_id,*,extension=False):
        """Project a selected file from this request's already validated immutable snapshot."""
        cycle_id=document['cycle_id']
        if extension and self.store.get_round(cycle_id)['archive_id']!=presentation_id:
            raise CoverageReportError('presentation_expired','The current testing round must be refreshed')
        if extension and not document['had_successful_report']:
            raise CoverageReportError('report_not_available','No successful coverage report existed for this archived round')
        if file_id not in snapshot['details']:
            raise CoverageReportError('presentation_expired','File does not belong to this archive')
        detail=copy.deepcopy(snapshot['details'][file_id])
        if extension:
            self._extension_fields(detail)
        for row in detail['lines']:
            row.pop('_mark_evidence',None)
        return dict(schema_version=2,cycle_id=cycle_id,page_version=page_version,presentation_id=presentation_id,
            mr_iid=document['view']['mr']['iid'],generation=snapshot['generation'],**detail)

    @staticmethod
    def _extension_fields(value):
        """Strip Cycle-only marks from a request-owned summary or selected detail."""
        for file in value.get('files',[]):
            file.pop('marked_unreachable',None)
        if 'summary' in value:
            value['summary'].pop('marked_unreachable',None)
            value['summary'].pop('partially_covered',None)
        if 'file' in value:
            value['file'].pop('marked_unreachable',None)
        for row in value.get('lines',[]):
            row.pop('marked_unreachable',None)
