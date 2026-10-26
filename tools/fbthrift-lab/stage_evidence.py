"""Bounded summaries of locally ordered request stages, with retained coverage."""
import math

CLIENT_STAGES = ('start_to_request_sent', 'request_sent_to_reply_received',
                 'reply_received_to_complete', 'start_to_complete')
CLIENT_COUNTS = ('retained_samples', 'successful_samples', 'valid_samples',
                 'excluded_unsuccessful', 'missing_request_sent', 'missing_reply_received', 'invalid_order')
SERVER_TIMES = ('read_end_ns', 'process_begin_ns', 'process_end_ns', 'write_begin_ns', 'write_end_ns')
SERVER_STAGES = ('read_end_to_process_begin', 'process_begin_to_process_end',
                 'process_end_to_write_begin', 'write_begin_to_write_end', 'read_end_to_write_end')


def integer(value):
    return type(value) is int and value >= 0


def client_summary(summary):
    from analyze import histogram_summary
    raw = summary.get('client_stages')
    if not isinstance(raw, dict):
        return {'status': 'not_collected'}
    counts = {key: raw.get(key) for key in CLIENT_COUNTS}
    raw_stages = raw.get('stages_ns')
    raw_stages = raw_stages if isinstance(raw_stages, dict) else {}
    stages = {key: histogram_summary(raw_stages.get(key)) for key in CLIENT_STAGES}
    sums = [(raw_stages[key].get('sum') if isinstance(raw_stages.get(key), dict) else None)
            for key in CLIENT_STAGES]
    have_sums = all(type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in sums)
    partition = math.isclose(sum(sums[:3]), sums[3], rel_tol=1e-12, abs_tol=1) if have_sums else None
    valid = (all(integer(v) for v in counts.values())
        and counts['retained_samples'] == counts['successful_samples'] + counts['excluded_unsuccessful']
        and counts['successful_samples'] == sum(counts[k] for k in
            ('valid_samples', 'missing_request_sent', 'missing_reply_received', 'invalid_order'))
        and all(s.get('status') in ('valid', 'empty') and s.get('count') == counts['valid_samples'] for s in stages.values())
        and partition is True)
    return {'status': 'valid' if valid and counts['valid_samples'] else 'no_valid_samples' if valid else 'incomplete',
        'counts': counts, 'stages': stages,
        'partition_sum_check': {'status': 'valid' if partition is True else 'mismatch' if partition is False else 'unavailable',
                                'tolerance': '1ns absolute or1e-12 relative for emitted long-double sums'},
        'population': raw.get('population'),
        'scope': 'same retained successful ordered client samples; first three intervals partition start_to_complete. Wall time, not CPU. request_sent_to_reply_received includes peer processing and scheduling, not network latency. Do not add percentile columns.'}


def server_summary(records):
    raw = [r for r in records if r.get('record_type') == 'server_stage_sample']
    coverage = [r.get('stage_samples') for r in records if r.get('record_type') == 'server_summary'
                and isinstance(r.get('stage_samples'), dict)]
    if not raw and not coverage:
        return {'status': 'not_collected'}
    if not raw and len(coverage) == 1 and coverage[0].get('requested') is False:
        return {'status': 'not_requested', 'coverage': coverage}
    seen, values, invalid, duplicates = set(), [], 0, 0
    for record in raw:
        ident = record.get('sample_id')
        if not integer(ident) or ident == 0 or ident in seen:
            duplicates += 1
            continue
        seen.add(ident)
        times = [record.get(k) for k in SERVER_TIMES]
        if (not all(integer(v) and v > 0 for v in times) or times != sorted(times)
                or record.get('ordered_complete') is not True):
            invalid += 1
            continue
        values.append([times[i + 1] - times[i] for i in range(4)] + [times[-1] - times[0]])
    stages = {}
    for i, name in enumerate(SERVER_STAGES):
        column = sorted(row[i] for row in values)
        stages[name] = {'count': len(column), 'mean_ns': sum(column) / len(column) if column else None,
            'p99_ns': column[math.ceil(.99 * len(column)) - 1] if column else None,
            'max_ns': column[-1] if column else None}
    bounded_coverage = [{key: row.get(key) for key in ('requested', 'capacity', 'sampled_calls',
        'retained', 'records_dropped', 'invalid_retained_timestamps', 'complete')} for row in coverage[:4]]
    complete = (len(coverage) == 1 and coverage[0].get('complete') is True
        and coverage[0].get('requested') is True
        and all(integer(coverage[0].get(k)) for k in ('capacity', 'sampled_calls', 'retained', 'records_dropped', 'invalid_retained_timestamps'))
        and coverage[0]['capacity'] >= coverage[0]['retained'] == len(raw)
        and coverage[0]['sampled_calls'] == coverage[0]['retained'] + coverage[0]['records_dropped']
        and coverage[0]['records_dropped'] == 0 and coverage[0]['invalid_retained_timestamps'] == invalid
        and not invalid and not duplicates and bool(values))
    return {'status': 'valid' if complete else 'incomplete', 'coverage': bounded_coverage,
        'omitted_coverage_records': max(0, len(coverage) - 4), 'raw_samples': len(raw),
        'valid_ordered_samples': len(values), 'invalid_timestamps': invalid, 'duplicate_or_invalid_ids': duplicates,
        'stages': stages,
        'scope': 'one server-local CallTimestamps sample per retained record; first four intervals partition read_end_to_write_end. Includes queue/codec/framework waiting; wall time, not CPU. local sample_id is not client request_id or processor root_id. No cross-host or independent-observer causal join.'}
