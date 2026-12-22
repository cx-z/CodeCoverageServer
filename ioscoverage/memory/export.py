"""Streaming exports from the same read-only data source as the administrator UI."""

import csv
import html
import json
import time
from .summary import Summary
from .status import observation_state, observed_until


def detail(reader, identity, *, stage_offset=0):
    record = reader.record(identity)
    if not record or record['kind'] != 'task':
        raise ValueError('task_not_collected')
    record = dict(record, available_range=reader.range(record['instance']),
                  stages=reader.stages(identity, offset=stage_offset),
                  stage_offset=stage_offset, stage_limit=100,
                  memory_limit_verdict='observed_exceedance' if any(
                      record.get('summary', {}).get(m, {}).get('limit', {}).get('total_seconds', 0) > 0
                      or (record.get('summary', {}).get(m, {}).get('peak_bytes') or 0) > 2_500_000_000
                      for m in ('rss', 'footprint')) else 'strict_limit_not_proven',
                  request_attribution='Cold reads share main-process memory; no per-request byte attribution.')
    instance = reader.record(record['instance']) or {}
    record['observation_state'] = observation_state(record,instance)
    record['observed_until'] = observed_until(record)
    configuration = instance.get('configuration', {})
    limit = configuration.get('limit_bytes',2_500_000_000)
    record['thresholds'] = {'warning_bytes':configuration.get('warning_bytes',2_000_000_000), 'limit_bytes':limit}
    record['memory_limit_verdict'] = ('observed_exceedance' if any(
        (record.get('summary',{}).get(m,{}).get('peak_bytes') or 0) > limit for m in ('rss','footprint'))
        else 'strict_limit_not_proven')
    host = {'samples':0, 'swap_in_pages':0, 'swap_out_pages':0, 'missing_fields':[],
            'max_wired_bytes':None, 'max_compressor_bytes':None, 'max_swap_used_bytes':None}
    for point in reader.points(record['instance'], record['instance']+'_host',
                               record['started'], record['observed_until']):
        if point.get('type') != 'host':
            continue
        host['samples'] += 1
        for reason in point.get('reasons',[]):
            if reason not in host['missing_fields']:
                host['missing_fields'].append(reason)
        if point.get('swap_delta_pages'):
            host['swap_in_pages'] += point['swap_delta_pages'][0]
            host['swap_out_pages'] += point['swap_delta_pages'][1]
        vm=point.get('vm')
        if vm:
            for key, value in (('max_wired_bytes',vm['wire_count']*point['page_size']),
                               ('max_compressor_bytes',vm['compressor_page_count']*point['page_size'])):
                host[key]=max(host[key] or 0,value)
        if point.get('swap'):
            host['max_swap_used_bytes']=max(host['max_swap_used_bytes'] or 0,point['swap']['used'])
    host['note']='Host intervals may overlap other work; swap deltas have host-period boundary uncertainty.'
    record['host_context'] = host
    record['main_context_summary'] = {}
    ended = record.get('ended')
    for label, left, right in (('before', record['started']-30, record['started']),
                               ('after', ended, ended+30 if ended else None)):
        if left is None:
            record['main_context_summary'][label] = None
            continue
        summary = Summary(configuration.get('warning_bytes',2_000_000_000), configuration.get('limit_bytes',2_500_000_000))
        for point in reader.points(record['instance'], record['instance']+'_main', left, right):
            if point.get('type') == 'sample':
                summary.add(point)
        record['main_context_summary'][label] = summary.document()
    record['main_context_summary']['after_window_elapsed'] = bool(ended and time.time() >= ended+30)
    return record


def export(reader, identity, format, output, *, since=None, until=None, max_rows=1_000_000):
    record = detail(reader, identity)
    start = record['started'] if since is None else max(since, record['started'])
    end = min(until or time.time(), record['observed_until'])
    if end < start or end - start > 31 * 86400:
        raise ValueError('export_range_must_be_at_most_31_days')
    if format == 'json':
        json.dump(record, output, ensure_ascii=False, allow_nan=False)
        output.write('\n')
    elif format == 'csv':
        writer = csv.writer(output)
        writer.writerow(['utc_epoch', 'monotonic_seconds', 'rss_bytes', 'footprint_bytes', 'complete',
                         'interval_seconds', 'scan_seconds', 'member_count', 'quality', 'actual_interval_seconds', 'late_seconds', 'missing_members'])
        for point in reader.points(record['instance'], identity, start, end, max_rows):
            if point.get('type') == 'gap':
                writer.writerow([point['utc'], '', '', '', False, '', '', '', point['reason'], '', '', ''])
            else:
                writer.writerow([point['utc'], point['mono'], point.get('rss'), point.get('footprint'), point.get('complete'),
                                 point.get('interval'), point.get('scan_seconds'), point.get('member_count'),
                                 ';'.join(point.get('reasons', [])), point.get('actual_interval_seconds'), point.get('late_seconds'), point.get('missing_members')])
    elif format == 'html':
        # Stream an SVG polyline per valid interval; do not build a full-history JS array.
        summary = record.get('summary', {})
        peak = max((summary.get(m, {}).get('peak_bytes') or 0 for m in ('rss', 'footprint')), default=1)
        thresholds=record['thresholds']
        scale = max(peak, thresholds['limit_bytes']) * 1.1
        output.write('<!doctype html><meta charset="utf-8"><title>Memory observation</title><style>body{font:15px system-ui;margin:32px}svg{width:100%;border:1px solid #bbb}pre{white-space:pre-wrap}</style>')
        output.write('<h1>Sampled memory — strict limit not proven</h1><p>RSS blue; physical footprint purple. Gaps are unconnected. Decimal GB. Short processes and sub-interval peaks may be missed.</p><svg viewBox="0 0 1000 330" role="img">')
        for threshold in (thresholds['warning_bytes'], thresholds['limit_bytes']):
            y = 300-threshold/scale*280
            output.write('<path d="M0,{0} H1000" stroke="#bb5555" stroke-dasharray="6 5"/><text x="5" y="{0}">{1} GB</text>'.format(y, threshold/1e9))
        previous = None
        count = 0
        for point in reader.points(record['instance'], identity, start, end, max_rows):
            if point.get('type') == 'gap' or not point.get('complete'):
                previous = None
                continue
            if (previous and 0 < point['mono']-previous['mono'] <= 2*previous['interval']
                    and abs((point['utc']-previous['utc'])-(point['mono']-previous['mono'])) <= max(1,previous['interval'])):
                for metric, color in (('rss', '#2563eb'), ('footprint', '#9333ea')):
                    if point.get(metric) is not None and previous.get(metric) is not None:
                        output.write('<path fill="none" stroke="{}" d="M{:.3f},{:.3f} L{:.3f},{:.3f}"/>'.format(
                            color, (previous['utc']-start)/max(end-start,.001)*1000, 300-previous[metric]/scale*280,
                            (point['utc']-start)/max(end-start,.001)*1000, 300-point[metric]/scale*280))
            previous = point
            count += 1
        output.write('</svg><p>Exported valid points: {}</p><pre>'.format(count))
        output.write(html.escape(json.dumps(record, ensure_ascii=False, indent=2)))
        output.write('</pre>')
    else:
        raise ValueError('unsupported_export_format')
