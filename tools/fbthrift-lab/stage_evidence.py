"""Bounded summaries of locally ordered request stages, with retained coverage."""
import math

CLIENT_STAGES = ('start_to_request_sent', 'request_sent_to_reply_received',
                 'reply_received_to_complete', 'start_to_complete')
CLIENT_COUNTS = ('retained_samples', 'successful_samples', 'valid_samples',
                 'excluded_unsuccessful', 'missing_request_sent', 'missing_reply_received', 'invalid_order')
SERVER_TIMES = ('read_end_ns', 'process_begin_ns', 'process_end_ns', 'write_begin_ns', 'write_end_ns')
SERVER_PROCESS_SPLIT = ('process_begin_to_reply_ready', 'reply_ready_to_process_end',
                        'process_begin_to_process_end')
SERVER_WRITE_SPLIT = ('write_begin_to_write_submitted', 'write_submitted_to_write_end',
                      'write_begin_to_write_end')
SERVER_STAGES = ('read_end_to_process_begin', 'process_begin_to_process_end',
                 'process_end_to_write_begin', 'write_begin_to_write_end', 'read_end_to_write_end')
CHANNEL_STAGES = ('request_write', 'response_round_trip', 'first_response_payload_frame')
CHANNEL_COUNTS = ('retained_samples', 'valid_samples', 'excluded_unsuccessful',
                  'missing', 'invalid', 'zero_first_frame')


def integer(value):
    return type(value) is int and value >= 0


def sampling_summary(summary):
    """Preserve emitted policy identity; legacy files do not identify a policy."""
    raw = summary.get('sample_policy')
    if not isinstance(raw, dict):
        return {'status': 'not_available'}
    counts = {key: raw.get(key) for key in
              ('selected_in_cohort', 'retained', 'max_samples_per_worker')}
    every, dropped = summary.get('sample_every'), summary.get('samples_dropped')
    enabled = raw.get('enabled')
    valid = (all(integer(value) for value in counts.values())
             and integer(every) and integer(dropped)
             and type(enabled) is bool and enabled == bool(every)
             and isinstance(raw.get('name'), str) and bool(raw['name'])
             and counts['selected_in_cohort'] == counts['retained'] + dropped
             and (enabled or counts['selected_in_cohort'] == 0))
    stages = summary.get('client_stages')
    if isinstance(stages, dict):
        valid = valid and counts['retained'] == stages.get('retained_samples')
    # Do not compare aggregate retained with the per-worker cap: there may be
    # multiple workers. Both numbers retain their producer-defined scope.
    result = {'status': 'valid' if valid else 'incomplete',
              'enabled': enabled if type(enabled) is bool else None,
              'sample_every': every if integer(every) else None,
              'samples_dropped': dropped if integer(dropped) else None,
              **{key: value if integer(value) else None for key, value in counts.items()}}
    for key in ('name', 'seed_scope', 'selection', 'scope'):
        value = raw.get(key)
        result[key] = value[:240] if isinstance(value, str) else None
    result['interpretation'] = ('Expected 1/N selection probability for splitmix64_threshold_v1, '
        'not one fixed sample per N attempts; a retention cap and short runs can bias the retained population. '
        'Counts alone do not prove representative connections or batches.'
        if raw.get('name') == 'splitmix64_threshold_v1' else 'Policy-specific selection semantics are not validated.')
    return result


def channel_summary(summary):
    from analyze import histogram_summary
    raw = summary.get('client_channel_timing')
    if not isinstance(raw, dict):
        return {'status': 'not_available'}
    counts = {key: raw.get(key) for key in CHANNEL_COUNTS}
    raw_stages = raw.get('stages_ns')
    raw_stages = raw_stages if isinstance(raw_stages, dict) else {}
    stages = {key: histogram_summary(raw_stages.get(key)) for key in CHANNEL_STAGES}
    sums = [(raw_stages[key].get('sum') if isinstance(raw_stages.get(key), dict) else None)
            for key in CHANNEL_STAGES]
    valid = (all(integer(v) for v in counts.values())
        and counts['retained_samples'] == sum(counts[k] for k in
            ('valid_samples', 'excluded_unsuccessful', 'missing', 'invalid'))
        and counts['zero_first_frame'] <= counts['valid_samples']
        and all(s.get('status') in ('valid', 'empty') and s.get('count') == counts['valid_samples'] for s in stages.values())
        and all(type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in sums)
        and (sums[2] <= sums[1] or math.isclose(sums[2], sums[1], rel_tol=1e-12, abs_tol=1)))
    compact = {key: {name: value[name] for name in ('status', 'count', 'sum_ns', 'mean_ns', 'p99_ns', 'max_ns') if name in value}
               for key, value in stages.items()}
    return {'status': 'valid' if valid and counts['valid_samples'] else 'no_valid_samples' if valid else 'incomplete',
            'counts': counts, 'stages': compact,
            'population': raw.get('population'),
            'scope': 'Same retained successful observed Rocket channel-timing samples. '
                'Response-before-write-callback can synthesize onWriteSuccess; origin is not exposed. '
                'These channel intervals are not pure network/device latency and do not partition RPC RTT. '
                'Zero first-frame observations are counted explicitly; p99 is a histogram bucket upper bound.'}


def client_summary(summary):
    from analyze import histogram_summary
    raw = summary.get('client_stages')
    if not isinstance(raw, dict):
        return {'status': 'not_collected', 'channel_timing': channel_summary(summary),
                'sample_policy': sampling_summary(summary)}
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
        'channel_timing': channel_summary(summary),
        'sample_policy': sampling_summary(summary),
        'semantic_warning': 'Rocket RequestCallback::onResponse may synthesize requestSent immediately before replyReceived. start_to_request_sent is not send-queue latency; request_sent_to_reply_received can be only the response-adapter callback gap, not peer or network latency.',
        'scope': 'same retained successful ordered client callback samples; first three intervals partition start_to_complete. Wall time, not CPU. These legacy callback intervals do not isolate transport send, peer processing or network time. Do not add percentile columns.'}


def server_summary(records):
    raw = [r for r in records if r.get('record_type') == 'server_stage_sample']
    coverage = [r.get('stage_samples') for r in records if r.get('record_type') == 'server_summary'
                and isinstance(r.get('stage_samples'), dict)]
    if not raw and not coverage:
        return {'status': 'not_collected'}
    if not raw and len(coverage) == 1 and coverage[0].get('requested') is False:
        return {'status': 'not_requested', 'coverage': coverage}
    seen, values, invalid, duplicates = set(), [], 0, 0
    reply_values = []
    reply_counts = dict.fromkeys(('valid_samples', 'missing', 'invalid', 'excluded_invalid_base'), 0)
    write_values = []
    write_counts = dict.fromkeys(('valid_samples', 'missing', 'invalid', 'excluded_invalid_base'), 0)
    for record in raw:
        ident = record.get('sample_id')
        if not integer(ident) or ident == 0 or ident in seen:
            duplicates += 1
            reply_counts['excluded_invalid_base'] += 1
            write_counts['excluded_invalid_base'] += 1
            continue
        seen.add(ident)
        times = [record.get(k) for k in SERVER_TIMES]
        if (not all(integer(v) and v > 0 for v in times) or times != sorted(times)
                or record.get('ordered_complete') is not True):
            invalid += 1
            reply_counts['excluded_invalid_base'] += 1
            write_counts['excluded_invalid_base'] += 1
            continue
        values.append([times[i + 1] - times[i] for i in range(4)] + [times[-1] - times[0]])
        ready = record.get('reply_ready_ns')
        if 'reply_ready_ns' not in record or type(ready) is int and ready == 0:
            reply_counts['missing'] += 1
        elif not integer(ready) or not times[1] <= ready <= times[2]:
            reply_counts['invalid'] += 1
        else:
            reply_counts['valid_samples'] += 1
            reply_values.append([ready - times[1], times[2] - ready, times[2] - times[1]])
        submitted = record.get('write_submitted_ns')
        if 'write_submitted_ns' not in record or type(submitted) is int and submitted == 0:
            write_counts['missing'] += 1
        elif not integer(submitted) or not times[3] <= submitted <= times[4]:
            write_counts['invalid'] += 1
        else:
            write_counts['valid_samples'] += 1
            write_values.append([submitted - times[3], times[4] - submitted, times[4] - times[3]])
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
    reply_stages = {}
    for i, name in enumerate(SERVER_PROCESS_SPLIT):
        column = sorted(row[i] for row in reply_values)
        reply_stages[name] = {'count': len(column), 'sum_ns': sum(column) if column else None,
            'mean_ns': sum(column) / len(column) if column else None,
            'p99_ns': column[math.ceil(.99 * len(column)) - 1] if column else None,
            'max_ns': column[-1] if column else None}
    reply_coverage = coverage[0].get('reply_ready') if len(coverage) == 1 else None
    reply_coverage_valid = (isinstance(reply_coverage, dict)
        and all(integer(reply_coverage.get(key)) and reply_coverage[key] == value
                for key, value in reply_counts.items()))
    reply_missing = not reply_values and reply_counts['missing'] and not reply_counts['invalid']
    reply_complete = (complete and reply_coverage_valid and bool(reply_values)
                      and reply_counts['valid_samples'] == len(raw))
    split = {'status': 'valid' if reply_complete else 'missing' if complete and reply_missing else 'incomplete',
        'retained_samples': len(raw), 'counts': reply_counts,
        'coverage_check': 'valid' if reply_coverage_valid else 'not_available' if reply_coverage is None else 'mismatch',
        'stages': reply_stages,
        'partition_sum_check': 'valid' if reply_values and
            sum(reply_stages[key]['sum_ns'] for key in SERVER_PROCESS_SPLIT[:2]) ==
            reply_stages[SERVER_PROCESS_SPLIT[2]]['sum_ns'] else 'not_available',
        'scope': 'Same retained ordered server samples with observed reply_ready_ns. '
            'Ordinary unary HandlerCallbackBase::sendReply only; other reply paths are unobserved. '
            'The first two intervals partition process_begin_to_process_end for this subset. '
            'reply_ready_to_process_end includes direct/queued handoff and IO consumption, not exclusive queue wait. '
            'Wall time, not CPU; no cross-host join and do not add percentiles.'}
    write_stages = {}
    for i, name in enumerate(SERVER_WRITE_SPLIT):
        column = sorted(row[i] for row in write_values)
        write_stages[name] = {'count': len(column), 'sum_ns': sum(column) if column else None,
            'mean_ns': sum(column) / len(column) if column else None,
            'p99_ns': column[math.ceil(.99 * len(column)) - 1] if column else None,
            'max_ns': column[-1] if column else None}
    write_coverage = coverage[0].get('write_submitted') if len(coverage) == 1 else None
    write_coverage_valid = (isinstance(write_coverage, dict)
        and all(integer(write_coverage.get(key)) and write_coverage[key] == value
                for key, value in write_counts.items()))
    write_missing = not write_values and write_counts['missing'] and not write_counts['invalid']
    write_complete = (complete and write_coverage_valid and bool(write_values)
                      and write_counts['valid_samples'] == len(raw))
    write_split = {'status': 'valid' if write_complete else 'missing' if complete and write_missing else 'incomplete',
        'retained_samples': len(raw), 'counts': write_counts,
        'coverage_check': 'valid' if write_coverage_valid else 'not_available' if write_coverage is None else 'mismatch',
        'stages': write_stages,
        'partition_sum_check': 'valid' if write_values and
            sum(write_stages[key]['sum_ns'] for key in SERVER_WRITE_SPLIT[:2]) ==
            write_stages[SERVER_WRITE_SPLIT[2]]['sum_ns'] else 'not_available',
        'scope': 'Same retained ordered server samples with observed write_submitted_ns. '
            'The exact non-FD Rocket batch context is observed before handoff to AsyncTransport; '
            'ordinary and refactored Rocket flushWrites are supported, FD-split and other paths may be unobserved. '
            'The first two intervals partition write_begin_to_write_end for this subset. '
            'Before handoff includes WriteBatcher/IO scheduling; after handoff includes transport submission, '
            'queueing and completion-callback scheduling, not pure device or network time. '
            'Wall time, not CPU; no cross-host join and do not add percentiles.'}
    return {'status': 'valid' if complete else 'incomplete', 'coverage': bounded_coverage,
        'omitted_coverage_records': max(0, len(coverage) - 4), 'raw_samples': len(raw),
        'valid_ordered_samples': len(values), 'invalid_timestamps': invalid, 'duplicate_or_invalid_ids': duplicates,
        'stages': stages, 'process_split': split, 'write_split': write_split,
        'scope': 'one server-local CallTimestamps sample per retained record; first four intervals partition read_end_to_write_end. Includes queue/codec/framework waiting; wall time, not CPU. local sample_id is not client request_id or processor root_id. No cross-host or independent-observer causal join.'}
