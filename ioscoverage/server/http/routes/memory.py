"""Admin Web Session-only memory views, bounded reads and expiring diagnostics."""

import codecs
import sqlite3
import time
from http import HTTPStatus
from urllib.parse import parse_qs, urlsplit

from ioscoverage.storage.coverage_store import CoverageStoreError
from ioscoverage.memory.reader import MonitorReader
from ioscoverage.memory.cycles import CycleMemoryView
from ioscoverage.memory.export import detail, export
from ioscoverage.web.assets import render_document


class MemoryRoutesMixin:
    def _memory_admin(self, write=False):
        principal = self._require_web_user()
        if principal is None:
            return None
        if principal.role != 'admin':
            self._send_json(HTTPStatus.FORBIDDEN, {'error': 'administrator_session_required'})
            return None
        if write and not self._require_same_origin_for_session_write():
            return None
        return principal

    def _handle_memory(self, identity=None, operation=None):
        if self._memory_admin(self.command == 'POST') is None:
            return
        monitor = self.config.memory_monitor
        if monitor is None:
            self._send_json(HTTPStatus.OK, {'collection': 'not_collected'})
            return
        if urlsplit(self.path).path == '/admin/memory/':
            self._send_html(HTTPStatus.OK, render_document('memory'))
            return
        reader = MonitorReader(monitor.root)
        streaming = False
        try:
            query = parse_qs(urlsplit(self.path).query, max_num_fields=12)
            allowed = {'project', 'platform', 'result', 'since', 'until', 'offset', 'limit', 'instance', 'format', 'stage_offset', 'view', 'attempt_offset'}
            if set(query)-allowed or any(len(v) != 1 or len(v[0]) > 128 for v in query.values()):
                raise ValueError('invalid_memory_query')
            values = {k:v[0] for k,v in query.items()}
            if values.get('view','tasks') not in ('tasks','cycles'):
                raise ValueError('invalid_memory_view')
            cycle_filters = {key:values[key] for key in ('project','platform','result','since','until','instance') if key in values}
            if self.command == 'POST':
                if operation != 'diagnostic':
                    raise ValueError('unsupported_operation')
                body = self._read_json_body()
                if type(body) is not dict or set(body) != {'seconds'}:
                    raise ValueError('diagnostic_requires_seconds')
                self._send_json(HTTPStatus.ACCEPTED, monitor.diagnostic(identity, body['seconds']))
                return
            if operation == 'cycle':
                self._send_json(HTTPStatus.OK, CycleMemoryView(reader).detail(
                    identity, attempt_offset=int(values.get('attempt_offset',0)),
                    limit=int(values.get('limit',2000)), **cycle_filters))
                return
            if identity is not None:
                record = detail(reader, identity, stage_offset=int(values.get('stage_offset', 0)))
                if operation == 'curve':
                    start = float(values.get('since', record['started']))
                    end = float(values.get('until', record['observed_until']))
                    result = reader.curve(record['instance'], identity, start, max(end,start+.001), int(values.get('limit',2000)))
                    result['main_context'] = reader.curve(record['instance'], record['instance']+'_main',
                                                         start-30, end+30, 1000)
                    result['activities'] = reader.list_records('activity', instance=record['instance'],
                                                              since=start, until=end)
                    self._send_json(HTTPStatus.OK, result)
                elif operation == 'export':
                    format = values.get('format', 'json')
                    if format not in ('json', 'csv', 'html'):
                        raise ValueError('invalid_export_format')
                    # HTTP/1.0 EOF framing streams without materializing the export.
                    streaming = True
                    self.send_response(200)
                    self.send_header('Content-Type', {'json':'application/json', 'csv':'text/csv', 'html':'text/html'}[format]+'; charset=utf-8')
                    self.send_header('Content-Disposition', 'attachment; filename="memory-'+identity+'.'+format+'"')
                    self.send_header('Cache-Control','no-store')
                    self.send_header('X-Content-Type-Options','nosniff')
                    self.end_headers()
                    self.close_connection = True
                    export(reader, identity, format, codecs.getwriter('utf-8')(self.wfile),
                           since=float(values['since']) if 'since' in values else None,
                           until=float(values['until']) if 'until' in values else None)
                else:
                    self._send_json(HTTPStatus.OK, record)
                return
            status = monitor.status()
            instance = values.get('instance', monitor.instance)
            overview = reader.record(instance)
            if values.get('view') == 'cycles':
                listings = CycleMemoryView(reader).list(offset=int(values.get('offset',0)),
                                                        limit=int(values.get('limit',100)), **cycle_filters)
                statuses = self.config.coverage_store.get_cycle_statuses([cycle['id'] for cycle in listings['cycles']])
                for cycle in listings['cycles']:
                    cycle['cycle_status'] = statuses.get(cycle['id'])
            else:
                listings = dict(tasks=reader.list_records(instance=values.get('instance'), project=values.get('project'),
                                        platform=values.get('platform'), result=values.get('result'),
                                        since=float(values.get('since',0)), until=float(values.get('until',1e12)),
                                        offset=int(values.get('offset',0)), limit=int(values.get('limit',100))))
            curves = {}
            if overview:
                end = min(time.time(), overview.get('ended') or time.time())
                start = max(overview['started'], end-1800)
                for name in ('main', 'collector', 'auxiliary', 'host'):
                    curves[name] = reader.curve(instance, instance+'_'+name, start, max(start+.001,end), 500)
            self._send_json(HTTPStatus.OK, {'health': status, 'overview': overview, **listings,
                                          'curves': curves, 'range': reader.range(instance),
                                          'note': 'Current scheduler: one worker. Four observable groups do not prove four-task capacity. Startup preflight was not collected.'})
        except FileNotFoundError:
            self._send_json(HTTPStatus.OK, {'health': monitor.status(), 'collection': 'not_collected', 'tasks': []})
        except (ValueError, OSError, sqlite3.Error, CoverageStoreError):
            if not streaming:
                self._send_json(HTTPStatus.BAD_REQUEST, {'error': 'memory_data_unavailable_or_invalid_query'})
