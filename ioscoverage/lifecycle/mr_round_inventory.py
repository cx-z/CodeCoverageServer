"""Finite ownership inventory for ended MR data, including unpublished attempts."""

import json
import re


class MRRoundInventory:
    """Resolve ownership from durable IDs/layout, never directory age or status alone."""

    ENGINES = ('single-build', 'single-build-diff', 'cycle-coverage', 'cycle-latest',
               'android-build', 'android-fixed', 'retained-build')

    def __init__(self, paths, owner, builds, rounds, other_ids=(), build_owners=None, cycle_ids=()):
        self.paths, self.owner = paths, owner
        self.builds = set(builds)
        self.rounds = rounds
        self.other_ids = set(other_ids)
        self.build_owners = build_owners or {}
        self.cycle_ids = set(cycle_ids)
        self.all_archived = all(r['lifecycle']=='archived' for r in self.rounds)

    def attempts(self):
        """Return stopped owned trees plus unidentified entries for visible accounting."""
        owned, unknown = set(), set()
        root = self.paths.analysis_dir
        cycle = self.owner['cycle_id']
        for engine in self.ENGINES:
            base = root / engine
            failed = base / '.failed'
            if engine in ('single-build', 'single-build-diff'):
                owned.update(failed / build for build in self.builds if (failed / build).exists())
            elif engine == 'cycle-coverage':
                owned.update(failed / cycle / build for build in self.builds if (failed / cycle / build).exists())
            elif engine == 'cycle-latest' and (failed / cycle).exists():
                for attempt in (failed / cycle).iterdir():
                    if self._owns(attempt) or self.all_archived and not self._other_owner(attempt):
                        owned.add(attempt)
                    elif not self._other_owner(attempt):
                        unknown.add(attempt)
            for attempt in (base / '.staging').glob('*'):
                if self._owns(attempt):
                    owned.add(attempt)
                elif not self._other_owner(attempt):
                    unknown.add(attempt)
        for attempt in self.unpublished_entries(include_engines=False):
            if self._owns(attempt):
                owned.add(attempt)
            elif not self._other_owner(attempt):
                unknown.add(attempt)
        # Aborted archive publication has explicit round ownership, including partially written files.
        archive_root = root / 'mr-archive' / cycle / str(self.owner['round_number'])
        owned.update(p for p in archive_root.glob('*') if p.name != self.owner['archive_id'])
        if self.all_archived:
            # Post-rename/pre-receipt orphans cannot be accepted by any ended
            # round. Existing registered objects belong to their own journals.
            for kind in ('builds','runs'):
                for path in (self.paths.data_dir/'cycles'/cycle/kind).glob('*'):
                    if path.name not in self.builds and path.name not in self.other_ids:
                        owned.add(path)
            for engine in ('cycle-coverage','android-build','android-fixed','retained-build'):
                for path in (root/engine/cycle).glob('*'):
                    if path.name not in self.builds and path.name not in self.other_ids:
                        owned.add(path)
        return sorted(owned), sorted(unknown)

    def _identities(self, path):
        """Only small producer identity records are parsed; command output is never evidence."""
        result = []
        for name in ('failure.json', 'inputs.json', 'manifest.json', 'metadata.json'):
            item = path / name
            if item.is_file() and not item.is_symlink() and item.stat().st_size <= 1024 * 1024:
                try:
                    value = json.loads(item.read_bytes())
                    if isinstance(value, dict):
                        result.append(value)
                except (ValueError, UnicodeError):
                    continue
        return result

    def _owns(self, path):
        identities = self._identities(path)
        builds = {value[key] for value in identities for key in ('build_id', 'current_build_id') if value.get(key)}
        cycles = {value['cycle_id'] for value in identities if value.get('cycle_id')}
        if builds:
            return builds <= self.builds and cycles <= {self.owner['cycle_id']}
        if any(re.match(r'\.?'+re.escape(build)+r'-', path.name) for build in self.builds):
            return not cycles or cycles == {self.owner['cycle_id']}
        # Cycle-only attempts cannot be assigned across a reopened/active round.
        single = len(self.rounds) == 1 or all(r['lifecycle']=='archived' for r in self.rounds)
        cycle = self.owner['cycle_id']
        return single and (cycles == {cycle} or path.name.startswith('.'+cycle+'-')
                           or path.name.startswith('android-attempt-'+cycle+'-'))

    @staticmethod
    def audit(path):
        """Retain bounded error categories and counts, never command output or paths from errors."""
        counts={}
        for record in path.rglob('failure.json'):
            if record.is_symlink() or record.stat().st_size>1024*1024:
                continue
            try:
                value=json.loads(record.read_bytes())
            except (ValueError,UnicodeError):
                value={}
            code=value.get('error','unreadable_failure_record')
            if not isinstance(code,str) or re.fullmatch(r'[A-Za-z0-9_:.\-]{1,128}',code) is None:
                code='unclassified_failure'
            if code not in counts and len(counts)>=128:
                code='other_failures'
            counts[code]=counts.get(code,0)+1
        return counts

    def _other_owner(self, path):
        """A known different identity is outside this round, never an unknown deletion target."""
        identities = self._identities(path)
        builds = {value[key] for value in identities for key in ('build_id', 'current_build_id') if value.get(key)}
        cycles = {value['cycle_id'] for value in identities if value.get('cycle_id')}
        if builds:
            # A staged manifest may precede its receipt. Absence from this round
            # is not evidence that another round/consumer actually owns it.
            return (builds <= self.build_owners.keys() and not builds & self.builds
                and (not cycles or cycles == {self.build_owners[build] for build in builds}))
        for identity in self.other_ids:
            if path.name.startswith('.'+identity+'-') or path.name.startswith('android-attempt-'+identity+'-'):
                expected = {self.build_owners.get(identity, identity)}
                return not cycles or cycles <= expected
        return bool(cycles) and cycles <= self.cycle_ids - {self.owner['cycle_id']}

    def unpublished_entries(self, *, include_engines=True):
        """Enumerate physical scratch entries independently of candidate selection."""
        root = self.paths.analysis_dir
        areas = [root / '.failed', root / '.staging', self.paths.data_dir / '.staging']
        if include_engines:
            areas.extend(root / engine / '.staging' for engine in self.ENGINES)
        for area in areas:
            yield from sorted(area.glob('*'))

    def evidence_entries(self):
        """Exclude only persisted other-round pointers, not arbitrary unknown filenames."""
        others = {build+'.json' for build, cycle in self.build_owners.items()
                  if cycle == self.owner['cycle_id'] and build not in self.builds}
        for path in (self.paths.analysis_dir/'build-evidence'/self.owner['cycle_id']).glob('*'):
            if path.name not in others:
                yield path

    def files(self, trees):
        """Inventory actual files in precisely owned namespaces, excluding unrelated rounds."""
        root = self.paths.analysis_dir
        cycle = self.owner['cycle_id']
        bases = list(trees)
        for build in self.builds:
            bases += [self.paths.data_dir/'cycles'/cycle/'builds'/build,
                      root/'single-build'/build, root/'single-build-diff'/build,
                      root/'cycle-coverage'/cycle/build, root/'android-build'/cycle/build,
                      root/'android-fixed'/cycle/build, root/'retained-build'/cycle/build]
        for base in bases:
            if base.is_file() or base.is_symlink():
                yield base
            elif base.exists():
                yield from (p for p in base.rglob('*') if p.is_file() or p.is_symlink())
