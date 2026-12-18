"""Self-contained immutable final MR views, with a fully verified read boundary."""

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from ioscoverage.storage.cycle_rounds import canonical
from ioscoverage.storage.reports import CoverageReportError

MAX_FILE_BYTES = 512 * 1024 * 1024
MAX_FILES = 20001
DIGEST = re.compile(r'[0-9a-f]{64}')
POLICY = 'mr-final-archive/1'


def sync_directory(path):
    descriptor = os.open(str(path), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def durable_json(path, value):
    """Write one complete private JSON file before publishing its directory entry."""
    data = (canonical(value)+'\n').encode()
    with path.open('xb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    return data


class MRArchiveStore:
    """No Git, network, compiler, old reports or export references are followed by reads."""

    def __init__(self, analysis_root):
        self.analysis_root = Path(analysis_root)

    def directory(self, state, archive_id=None):
        from uuid import UUID
        if str(UUID(state['cycle_id'])) != state['cycle_id'] or type(state['round_number']) is not int or state['round_number'] < 1:
            raise ValueError('invalid archive owner')
        digest = archive_id or state['archive_id']
        if not isinstance(digest,str) or DIGEST.fullmatch(digest) is None:
            raise ValueError('invalid archive identity')
        return self.analysis_root/'mr-archive'/state['cycle_id']/str(state['round_number'])/digest

    def publish(self, state, document, source_bytes):
        """Publish all bytes first; callers commit the SQLite reference only after load."""
        self._validate_document(document,state)
        root = self.analysis_root/'mr-archive'/state['cycle_id']/str(state['round_number'])
        self._ensure_directory(root)
        self._safe_ancestors(root)
        staging = Path(tempfile.mkdtemp(prefix='.staging-',dir=str(root)))
        durable_json(staging/'view.json',document)
        sources = staging/'sources'
        sources.mkdir()
        for file_id, raw in source_bytes.items():
            if DIGEST.fullmatch(file_id) is None or len(raw)>MAX_FILE_BYTES:
                raise ValueError('invalid source identity or size')
            with (sources/file_id).open('xb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
        sync_directory(sources)
        outputs = self._inventory(staging)
        completion = {'policy':POLICY,'cycle_id':state['cycle_id'],'round_number':state['round_number'],
                      'outputs':outputs}
        raw = durable_json(staging/'complete.json',completion)
        archive_id = hashlib.sha256(raw).hexdigest()
        sync_directory(staging)
        destination = self.directory(state,archive_id)
        if destination.exists():
            self.load({**state,'archive_id':archive_id})
            # An identical unreferenced completion is reusable; leave no partial authority.
            import shutil
            shutil.rmtree(staging)
        else:
            os.rename(staging,destination)
        for directory in (root,root.parent,root.parent.parent,self.analysis_root):
            sync_directory(directory)
        loaded = self.load({**state,'archive_id':archive_id})
        if loaded != document:
            raise ValueError('archive readback differs')
        return archive_id

    def load(self, state):
        """Every cold read verifies the complete output set, source bytes and semantics."""
        try:
            directory = self.directory(state)
            self._safe_ancestors(directory)
            raw = self._read(directory/'complete.json')
            if hashlib.sha256(raw).hexdigest()!=state['archive_id']:
                raise ValueError('completion identity mismatch')
            completion = json.loads(raw)
            if (completion.get('policy')!=POLICY or completion.get('cycle_id')!=state['cycle_id']
                    or completion.get('round_number')!=state['round_number']):
                raise ValueError('archive owner mismatch')
            if self._inventory(directory,exclude_complete=True)!=completion['outputs']:
                raise ValueError('archive output set differs')
            document = json.loads(self._read_bound(directory/'view.json',completion['outputs']['view.json']))
            self._validate_document(document,state)
            files = document['snapshot']['files']
            if set(completion['outputs']) != {'view.json',*('sources/'+file['file_id'] for file in files)}:
                raise ValueError('unexpected archive files')
            for file in files:
                file_id=file['file_id']
                source=self._read_bound(directory/'sources'/file_id,completion['outputs']['sources/'+file_id])
                binding=document['sources'][file_id]
                if binding!={'size':len(source),'sha256':hashlib.sha256(source).hexdigest(),'encoding':'utf-8'}:
                    raise ValueError('source binding mismatch')
                lines=source.decode('utf-8').splitlines()
                for row in document['snapshot']['details'][file_id]['lines']:
                    number=row['new_line_number']
                    if not 0<number<=len(lines) or row.get('source_text')!=lines[number-1]:
                        raise ValueError('source row mismatch')
            return document
        except (OSError,ValueError,KeyError,TypeError,UnicodeError) as error:
            raise CoverageReportError('mr_archive_invalid','Final MR archive is unreadable; restore a verified archive copy') from error

    def _safe_ancestors(self,path):
        relative=path.relative_to(self.analysis_root)
        current=self.analysis_root
        if current.is_symlink():
            raise ValueError('unsafe analysis root')
        for part in relative.parts:
            current=current/part
            if current.is_symlink() or not current.is_dir():
                raise ValueError('unsafe archive path')

    def _ensure_directory(self,path):
        """Create descendants only through a no-follow analysis-root descriptor."""
        descriptor=os.open(str(self.analysis_root),os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            for part in path.relative_to(self.analysis_root).parts:
                try:
                    os.mkdir(part,mode=0o700,dir_fd=descriptor)
                    os.fsync(descriptor)
                except FileExistsError:
                    pass
                child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=descriptor)
                os.close(descriptor)
                descriptor=child
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def _read(self,path):
        """Bind the consumed bytes through no-follow descriptors at every component."""
        import stat
        parts=path.relative_to(self.analysis_root).parts
        descriptor=os.open(str(self.analysis_root),os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            for part in parts[:-1]:
                child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=descriptor)
                os.close(descriptor)
                descriptor=child
            fd=os.open(parts[-1],os.O_RDONLY|os.O_NOFOLLOW,dir_fd=descriptor)
            with os.fdopen(fd,'rb') as stream:
                metadata=os.fstat(stream.fileno())
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_size>MAX_FILE_BYTES:
                    raise ValueError('invalid archive file')
                raw=stream.read(MAX_FILE_BYTES+1)
            if len(raw)>MAX_FILE_BYTES:
                raise ValueError('archive file too large')
            return raw
        finally:
            os.close(descriptor)

    def _read_bound(self,path,descriptor):
        raw=self._read(path)
        if descriptor!={'size':len(raw),'sha256':hashlib.sha256(raw).hexdigest()}:
            raise ValueError('consumed archive bytes differ from completion')
        return raw

    def _inventory(self,directory,exclude_complete=False):
        result={}
        for path in sorted(directory.rglob('*')):
            if path.is_symlink():
                raise ValueError('archive symlink')
            if path.is_dir():
                if path.relative_to(directory).as_posix()!='sources':
                    raise ValueError('unexpected archive directory')
                continue
            name=path.relative_to(directory).as_posix()
            if exclude_complete and name=='complete.json':
                continue
            raw=self._read(path)
            result[name]={'size':len(raw),'sha256':hashlib.sha256(raw).hexdigest()}
            if len(result)>MAX_FILES:
                raise ValueError('archive file count exceeded')
        return result

    @staticmethod
    def _validate_document(document,state):
        """Reject partial snapshots, duplicate coordinates and mismatched summary counts."""
        if (document['policy']!=POLICY or document['cycle_id']!=state['cycle_id']
                or document['round_number']!=state['round_number'] or document['snapshot'].get('retryable')):
            raise ValueError('incomplete archive')
        snapshot=document['snapshot']
        observation=document['observation']
        if document['view']['mr']['diff']!=observation['diff'] or document['view']['page_version']!=observation['page_version']:
            raise ValueError('archive MR identity mismatch')
        if observation['state'] not in ('closed','merged') or set(observation['diff'])!={'base_sha','start_sha','head_sha'}:
            raise ValueError('archive final version is invalid')
        if any(not isinstance(sha,str) or re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64})',sha) is None for sha in observation['diff'].values()):
            raise ValueError('archive refs must be complete')
        if set(document['sources'])!=set(snapshot['details']):
            raise ValueError('archive source set mismatch')
        if {f['file_id'] for f in snapshot['files']}!=set(snapshot['details']) or len(snapshot['files'])!=len(snapshot['details']):
            raise ValueError('invalid file inventory')
        totals=dict(covered=0,uncovered=0,unknown=0,not_measurable=0)
        for file in snapshot['files']:
            if DIGEST.fullmatch(file['file_id']) is None or hashlib.sha256(file['repo_relative_path'].encode()).hexdigest()!=file['file_id']:
                raise ValueError('invalid file identity')
            detail=snapshot['details'][file['file_id']]
            if detail['file']!=file:
                raise ValueError('file descriptor mismatch')
            numbers=set()
            counts=dict.fromkeys(totals,0)
            for row in detail['lines']:
                number=row['new_line_number']
                if type(number)is not int or number<=0 or number in numbers or row['state'] not in counts or row.get('can_mark_unreachable'):
                    raise ValueError('invalid final row')
                numbers.add(number)
                counts[row['state']]+=1
            for key,value in counts.items():
                if file[key]!=value:
                    raise ValueError('file count mismatch')
                totals[key]+=value
        for key,value in totals.items():
            if snapshot['summary'][key]!=value:
                raise ValueError('summary mismatch')
        for summary in [snapshot['summary'],*snapshot['files']]:
            if summary['changed_new_side']!=sum(summary[key] for key in totals):
                raise ValueError('changed row count mismatch')
            if any(type(summary[key]) is not int or summary[key]<0 for key in totals):
                raise ValueError('invalid category count')
            measurable=(summary['covered']+summary['uncovered']) if document['view']['report'] is not None else 0
            percent=summary['covered']/measurable*100 if measurable else None
            if summary['measurable']!=measurable or summary['changed_line_coverage_percent']!=percent:
                raise ValueError('coverage ratio mismatch')
