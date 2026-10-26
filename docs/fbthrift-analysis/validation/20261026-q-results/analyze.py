#!/usr/bin/env python3
"""Recompute Q terminal supplement and two new records, with separate windows."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path
import statistics

ROOT = Path(__file__).resolve().parents[4]
SOURCE = ROOT / 'tmp_log/20261026/1700-010'
PRIOR = ROOT / 'tmp_log/20261026/1621-009'
OUTPUT = ROOT / 'docs/fbthrift-analysis/evidence/20261026-q-results.json'
ROLES = ('client', 'server')


def require(test, message):
    if not test:
        raise ValueError(message)


def near(a, b):
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-8)


def stats(values):
    present = [v for v in values if v is not None]
    return {'n': len(present), 'missing': len(values) - len(present),
            'median': statistics.median(present) if present else None,
            'min': min(present) if present else None, 'max': max(present) if present else None}


def compare(a, b):
    return {'before': a, 'after': b,
        'change_percent': (b['median'] / a['median'] - 1) * 100
            if a['median'] not in (None, 0) and b['median'] is not None else None,
        'ranges': 'after_below' if a['n'] and b['n'] and b['max'] < a['min']
            else 'after_above' if a['n'] and b['n'] and b['min'] > a['max'] else 'overlap_or_missing'}


def row(keys, values):
    require(len(keys) == len(values), 'column count mismatch')
    return dict(zip(keys, values))


def decode(path):
    result = []
    for n, line in enumerate(Path(path).read_text().splitlines(), 1):
        try:
            value = json.loads(line)
        except ValueError:
            require(not line.lstrip().startswith('{'), 'malformed JSON line ' + str(n))
            continue
        require(isinstance(value, dict), 'non-object terminal JSON')
        result.append((n, value))
    return result


def fingerprint(path):
    path = Path(path)
    data = path.read_bytes()
    return {'path': str(path.relative_to(ROOT)), 'bytes': len(data),
            'lines': len(data.splitlines()), 'sha256': hashlib.sha256(data).hexdigest()}


def old_records(path):
    phase, columns, conditions = None, None, {}
    runs, arenas, identities = {}, {}, {}
    for n, r in decode(path):
        event = r.get('event')
        if event == 'convergence_prepared':
            phase = r['phase']
            conditions = {}
        elif event == 'scope':
            columns = r['columns']
        elif event == 'identity':
            identities[r['id']] = r['value']
        elif event == 'condition':
            conditions[r['c']] = r
            key = '/'.join((phase, r['parameters']['convergence_point'], r['parameters']['convergence_arm']))
            if r['parameters']['transport'] == 'urma':
                arenas[key] = {'source_line': n, 'connections': r['parameters']['connections'],
                               'actual_memory': r['actual_memory']}
        elif event == 'run':
            c = conditions[r['c']]
            runs[r['run_id']] = {'source_line': n, 'phase': phase, 'repeat_index': r['repeat_index'],
                'contract': r['contract'], 'identities': c['identities'], 'parameters': c['parameters'],
                'rpc': row(columns['rpc'], r['windows'][0]['rpc']),
                'cpu': row(columns['cpu'], r['windows'][0]['cpu']),
                'application_stages': r.get('application_stages')}
    require(len(runs) == 41, 'prior P detail population changed')
    return runs, arenas, identities


def detailed_run(n, r, condition, columns):
    require(r['status'][:3] == ['completed', 'completed', 'valid'] and r['parse_errors'] == 0
            and not r['issues'] and len(r['windows']) == 1, 'invalid detailed workload')
    require(r['contract'] == condition['contract'], 'detailed contract mismatch')
    w = r['windows'][0]
    rpc, cpu, timing = [row(columns[k], w[k]) for k in ('rpc', 'cpu', 'time')]
    require(rpc['window_status'] == rpc['latency_status'] == cpu['status'] == 'valid', 'invalid detailed window')
    require(rpc['elapsed_ns'] == 15_000_000_000 and rpc['error'] == rpc['timeout'] == rpc['cancelled'] == 0,
            'detailed duration/errors')
    require(near(rpc['qps'], rpc['success'] / 15), 'detailed QPS denominator')
    require(near(cpu['total_us_per_rpc'], cpu['user_us_per_rpc'] + cpu['system_us_per_rpc']), 'detailed CPU partition')
    require(timing['resource_begin_ns'] - timing['rpc_begin_ns'] == timing['begin_offset_ns'] and
            timing['resource_end_ns'] - timing['rpc_end_ns'] == timing['end_offset_ns'], 'resource offsets')
    out = {'source_line': n, 'condition_source_line': condition['source_line'], 'run_id': r['run_id'], 'repeat_index': r['repeat_index'],
        'contract': r['contract'], 'identities': condition['identities'], 'rpc': rpc, 'client_resource': cpu,
        'timing': timing, 'parameters': condition['parameters'], 'actual_memory': condition['actual_memory'],
        'measurement_profile': condition['measurement_profile']}
    transport = {}
    for role, v in r['transport'].items():
        if v.get('status') == 'not_applicable':
            continue
        k = condition['parameters']['connections']
        require(v['records'] == k and all(x == k for x in v['n']) and not v['missing_or_partial'], 'partial transport')
        counts = row(columns['transport'], v['v'])
        batch = v['batching']
        require(all(value['records'] == k for value in batch['counters'].values()), 'partial batch')
        counters = {key: value['sum'] for key, value in batch['counters'].items()}
        wr, post = counters['accepted_batch_wrs'], counters['accepted_batch_posts']
        require(near(batch['accepted_WR_per_post'], wr / post), 'WR/post denominator')
        for name, count in (('write_parts_histogram', counters['accepted_write_operations']),
                            ('accepted_post_wrs_histogram', post)):
            require(batch[name]['status'] == 'complete' and sum(batch[name]['sum']) == count, 'batch histogram coverage')
        transport[role] = {'lifetime_counters': counts, 'batching': counters,
            'ratios': {'accepted_WR_per_post': wr / post,
                'parts_per_write': counters['accepted_write_parts'] / counters['accepted_write_operations'],
                'accepted_WR_per_part': wr / counters['accepted_write_parts'],
                'gathered_part_fraction': counters['gathered_send_parts'] / counters['accepted_write_parts'],
                'empty_poll_fraction': counts['empty_polls'] / counts['poll_calls']}}
    out['transport_lifetime'] = transport
    return out


def rpc_validate(rpc, cohort):
    require(rpc['window_status'] == rpc['latency_status'] == 'valid' and rpc['elapsed_ns'] == 15_000_000_000,
            'system RPC status/duration')
    require(near(rpc['successful_rpc_per_second'], rpc['success'] / 15), 'system QPS denominator')
    require(rpc['end_ns'] - rpc['begin_ns'] == rpc['elapsed_ns'], 'system RPC interval')
    require(all(rpc[k] == cohort[k] == 0 for k in ('error', 'timeout', 'cancelled')), 'system business error')
    require(cohort['attempt'] == cohort['success'] == rpc['count'], 'cohort population')


def metrics(r):
    rpc, cpu = r['rpc'], r['client_resource']
    return {'qps': rpc['qps'], 'mean_us': rpc['mean_us'], 'p99_upper_us': rpc['p99_upper_us'], 'max_ms': rpc['max_ms'],
        'client_cpu_us_per_rpc': cpu['total_us_per_rpc'], 'client_user_us_per_rpc': cpu['user_us_per_rpc'],
        'client_system_us_per_rpc': cpu['system_us_per_rpc']}


def analyze(source=SOURCE, prior=PRIOR):
    prior_runs, arenas, identities = old_records(prior)
    section, columns, conditions = None, {}, {}
    sections, detailed, contracts, systems, profiles = {}, defaultdict(list), {}, {}, {}
    trailer, profile_ends = None, []
    for n, r in decode(source):
        event = r.get('event')
        if event == 'supplement_section':
            section = r['section']
            require(section not in sections, 'duplicate supplement section')
            sections[section] = {'start_line': n, 'directory': r['directory'], 'pages': []}
            conditions = {}
        elif event == 'convergence_prepared':
            require(r['phase'] == 'perf-record' and r['runs'] == 2, 'new run population')
            section = 'record'
            sections[section] = {'prepared': {'source_line': n, **r}, 'pages': []}
            conditions = {}
        elif event == 'scope':
            columns = r['columns']
        elif event == 'condition':
            if 'v' in r:
                require(not r['pairing_issues'], 'condition pairing issue')
                conditions[r['c']] = row(columns['condition'], r['v'])
            else:
                conditions[r['c']] = {'source_line':n,**r}
        elif event == 'contract':
            contracts[r['id']] = {'source_line': n, **{k:v for k,v in r.items() if k not in ('event', 'id')}}
        elif event == 'identity':
            previous = identities.get(r['id'])
            require(previous is None or previous == r['value'], 'identity changed under same id')
            identities[r['id']] = r['value']
        elif event == 'run' and 'windows' in r:
            detailed[section].append(detailed_run(n, r, conditions[r['c']], columns))
        elif event == 'run' and 'v' in r:
            key = (section, r['c'], r['r'])
            require(key not in systems, 'duplicate system run')
            meta = row(columns['run'], r['v'])
            require(meta['status'] == 'completed' and meta['transport_validation'] == 'valid' and
                    meta['proc_parse_errors'] == 0, 'system run invalid')
            systems[key] = {'source_line': n, **meta, 'condition': conditions[r['c']], 'rows': defaultdict(list)}
        elif event in ('rpc', 'cohort', 'arrival', 'proc', 'resource', 'cpu_bounds', 'cpu_population',
                       'app_stage', 'app_population', 'app_coverage', 'app_samples', 'app_resolution',
                       'thread', 'thread_population'):
            key = (section, r['c'], r['r'])
            value = row(columns[event], r['v']) if 'v' in r else {k:v for k,v in r.items() if k not in ('event','c','r','side')}
            if event == 'app_coverage':
                value['fields'] = r['fields']
            systems[key]['rows'][event].append({'source_line': n, 'side': r['side'], **value})
        elif event in ('end', 'baseline_end'):
            require(r.get('error_count', 0) == r.get('population_error_count', 0) == 0, 'print error')
            sections[section]['pages'].append({'source_line': n, **r})
        elif event == 'supplement_section_end':
            require(r['status'] == 'complete' and r['next_offset'] is None, 'supplement incomplete')
            sections[section]['end'] = {'source_line': n, **r}
        elif event == 'supplement_end':
            require(r['status'] == 'complete', 'whole supplement incomplete')
        elif event == 'profile_run':
            require(r['run_id'] not in profiles and r['status'] == r['workload_status'] == 'completed', 'profile run invalid')
            profiles[r['run_id']] = {'source_line': n, 'parameters': r['parameters'],
                'configured_timing': r['configured_timing'], 'profile_options': r['profile_options'], 'roles': {}}
        elif event in ('profile_capture', 'profile_decode', 'perf_table', 'profile_thread_selection',
                       'perf_tid_share', 'perf_thread', 'perf_symbols'):
            profile = profiles[r['run_id']]['roles'].setdefault(r['role'], {'tables': {}, 'shares': [], 'symbols': []})
            if event == 'profile_capture':
                require(r['status'] == 'valid_tool_exit' and r['returncode'] == 0, 'capture failed')
                profile['capture'] = {'source_line': n, 'status': r['status'], 'window': r['window']}
            elif event == 'profile_decode':
                require(r['status'] == 'valid' and not r['failed_decode_steps'] and
                        r['thread_coverage']['status'] == 'valid' and r['thread_coverage']['inventory_complete'], 'decode coverage incomplete')
                profile['decode'] = {'source_line': n, **{key:r[key] for key in ('status','detail','inline','elapsed_seconds',
                    'raw_data','symbol_quality','symbol_warning_steps','thread_coverage','representation')}}
            elif event == 'perf_table':
                require(r['status'] == 'parsed' and r['invalid_rows'] == 0 and not r['source_state']['truncated'], 'truncated/invalid perf table')
                profile['tables'][r['report']] = {'source_line': n, **{key:r[key] for key in
                    ('columns','metadata','rows_read','unresolved_address_rows','unknown_symbol_rows','invalid_rows')},
                    'file_bytes': r['source_state']['file_bytes']}
            elif event == 'profile_thread_selection':
                require(not r['report_event_mismatch'], 'profile event mismatch')
                profile['selection'] = {'source_line': n, **{key:r[key] for key in ('tids','tids_read','omitted_tids','ranking_event')}}
            elif event == 'perf_tid_share':
                profile['shares'].append({'source_line': n, 'tid': r['tid'], 'self_event_percent': r['self_overhead_percent_sum'],
                                         'selected_for_symbols': r['selected_for_symbols']})
            elif event == 'perf_thread':
                profile.setdefault('omissions', []).append({'source_line': n, 'tid': r['tid'], 'report': r['report'],
                    'symbol_rows_read': r['symbol_rows_read'], 'omitted_symbols': r['omitted_symbols']})
            else:
                rows = []
                for v in r['rows']:
                    value = row(r['columns'], v)
                    rows.append({'rank':value['rank'], 'comm':r['comms'][value['comm_index']],
                        'dso':r['dsos'][value['dso_index']], 'percent':value['percent_by_original_column'],
                        'samples':value['samples_column'], 'symbol':value['symbol'],
                        'unresolved':value['unresolved_address'], 'truncated':value['symbol_truncated']})
                profile['symbols'].append({'source_line':n,'tid':r['tid'],'report':r['report'],'rows':rows})
        elif event == 'profile_end':
            require(r['status'] == 'page_complete' and r['read_errors'] == 0 and r['partial_run_offset'] is None, 'profile printing incomplete')
            profile_ends.append({'source_line':n,**r})
        elif event == 'convergence_end':
            require(r['capture_status'] == 'completed' and r['reporting_status'] == 'complete', 'record final status')
            trailer = {'source_line':n,**r}
    require(set(sections) == {'control-tail','control-cpu','gather-cpu','app','app-threads','record'}, 'section population')
    require(len(detailed['control-tail']) == 3 and len(detailed['record']) == len(profiles) == 2, 'detailed population')
    require(len(systems) == 46, 'system population')
    require(trailer is not None and profile_ends[-1]['next_offset'] is None, 'missing final marker')
    expected_sha = sections['record']['prepared']['binary_requirements']
    for value in identities.values():
        expected = {Path(path).name: sha for path, sha in expected_sha[value['role']].items()}
        require({b['name']:b['sha256'] for b in value['binaries'] if b['status']=='valid'} == expected, 'executable identity mismatch')
    flag_names = ['io_threads', 'cpu_threads', 'load_model', 'connections', 'inflight',
        'urma_poll_mode', 'urma_idle_fallback', 'urma_spin_ns', 'urma_min_spin_ns', 'urma_polls_per_turn',
        'urma_poll_turn_ns', 'urma_idle_poll_min_ns', 'urma_idle_poll_max_ns', 'urma_shared_poll_timer',
        'urma_batch_size', 'urma_signal_every', 'urma_cq_moderation_count', 'urma_cq_moderation_period_us',
        'urma_callback_batch_writes', 'urma_send_gather_parts', 'tcp_tx_pool_slots', 'tcp_tx_pool_bytes', 'observer_records']
    for run in detailed['control-tail'] + detailed['record']:
        contract = contracts[run['contract']]
        require(contract['timing']=={'warmup_ms':2000,'duration_ms':15000,'drain_ms':5000},'detailed timing contract')
        for role in ROLES:
            require(not contract[role]['ambiguous_flags'],'ambiguous contract flags')
            flags=row(flag_names,contract[role]['flags'])
            require(flags['io_threads']=='1' and (role!='server' or flags['cpu_threads']=='3'),'thread budget changed')
            for name in ('poll_mode','idle_fallback','idle_poll_min_ns','idle_poll_max_ns','shared_poll_timer','send_gather_parts'):
                require(flags['urma_'+name]==str(run['parameters'][name]),'contract flag differs from parameter')
            require(run['identities'][role] in identities,'unknown detailed identity')
    old_by_id = dict(prior_runs)
    for r in detailed['control-tail']:
        require(r['run_id'] not in old_by_id, 'tail duplicates old printed metric')
        old_by_id[r['run_id']] = {'source_line':r['source_line'],'phase':'control','contract':r['contract'],
            'identities':r['identities'],'parameters':r['parameters'],'rpc':r['rpc'],'cpu':r['client_resource']}
    require(set(r['repeat_index'] for r in detailed['control-tail']) == {0,1,2}, 'tail repeats')
    groups, app = {}, {}
    def one(entry, event, side):
        selected = [r for r in entry['rows'][event] if r['side'] == side]
        require(len(selected) == 1, f'expected one {event}/{side}')
        return selected[0]
    for (section, c, ordinal), entry in systems.items():
        rid = entry['run_id']
        require(rid in old_by_id, 'supplement introduces unknown old run')
        original = old_by_id[rid]
        entry['original_contract'] = original['contract']
        entry['identities'] = original['identities']
        for key, value in entry['condition'].items():
            if value is not None and key in original['parameters']:
                require(value == original['parameters'][key], 'supplement workload mismatch')
        rpc, cohort = one(entry,'rpc','client'), one(entry,'cohort','client')
        rpc_validate(rpc,cohort)
        for left,right in (('success','success'),('count','latency_count'),('successful_rpc_per_second','qps')):
            require(near(rpc[left],original['rpc'][right]), 'supplement changes old RPC metric')
        require(near(rpc['mean_ns']/1000,original['rpc']['mean_us']), 'supplement changes RTT')
        if section.endswith('-cpu'):
            group_key = '/'.join((section,entry['condition']['convergence_point'],entry['condition']['convergence_arm']))
            group = groups.setdefault(group_key, {'condition':entry['condition'],'runs':[]})
            output = {'source_line':entry['source_line'],'run_id':rid,'ordinal':ordinal,
                'contract':entry['original_contract'],'identities':entry['identities'],
                'qps':rpc['successful_rpc_per_second'],'mean_rtt_us':rpc['mean_ns']/1000,
                'client_window_success':rpc['success'],'client_cohort_success':cohort['success'],'roles':{}}
            for role in ROLES:
                proc,bounds = one(entry,'proc',role),one(entry,'cpu_bounds',role)
                require(proc['status']=='valid' and proc['major_faults']==0 and proc['elapsed_seconds']>0, 'invalid proc')
                require(near(proc['average_cpu_cores'],(proc['user_cpu_seconds']+proc['system_cpu_seconds'])/proc['elapsed_seconds']), 'proc average cores')
                fields = {'process_lifetime':proc,'client_clock_cpu_bounds':bounds}
                if role=='server':
                    require(bounds['status']=='not_computed' and bounds['cpu_seconds_per_successful_rpc_lower'] is None and
                            bounds['cpu_seconds_per_successful_rpc_upper'] is None, 'server clock-domain attribution')
                    require(one(entry,'cpu_population','server')['total']==0, 'unexpected server business resource window')
                else:
                    resource=one(entry,'resource','client')
                    require(resource['status']=='valid' and near(resource['cpu_seconds_per_successful_rpc'],
                        (resource['user_cpu_ns']+resource['system_cpu_ns'])/1e9/rpc['success']), 'resource denominator')
                    require(near(resource['cpu_seconds_per_successful_rpc']*1e6,original['cpu']['total_us_per_rpc']), 'resource differs from old CPU')
                    require(bounds['success_denominator']==rpc['success'], 'CPU bound denominator')
                    for bound in ('lower','upper'):
                        seconds=bounds['cpu_seconds_'+bound]
                        ratio=bounds['cpu_seconds_per_successful_rpc_'+bound]
                        require((seconds is None and ratio is None) or near(seconds/rpc['success'],ratio), 'CPU bound ratio')
                    fields['resource_window']=resource
                output['roles'][role]=fields
            group['runs'].append(output)
        else:
            key = entry['condition']['convergence_arm']
            target=app.setdefault(key,{'run_id':rid,'contract':entry['original_contract'],'identities':entry['identities']})
            require(target['run_id']==rid,'app/thread run mismatch')
            target[section]={'source_line':entry['source_line'],'rows':dict(entry['rows'])}
    for group in groups.values():
        require(len(group['runs'])==3 and sorted(r['ordinal'] for r in group['runs'])==[0,1,2], 'CPU repeat population')
        group['summary']={role:{field:stats([r['roles'][role]['process_lifetime'][field] for r in group['runs']]) for field in
            ('elapsed_seconds','average_cpu_cores','user_cpu_seconds','system_cpu_seconds','minor_faults','major_faults','rss_peak_sampled_bytes')}
            for role in ROLES}
    require(len(groups)==14,'CPU condition count')
    for arm,item in app.items():
        rows=item['app']['rows']
        prior_stages=prior_runs[item['run_id']]['application_stages']
        for stage in rows['app_stage']:
            if stage['side']=='server' and stage['population']=='server_summaries':
                old=prior_stages['server_local']['stages'][stage['stage']]
                require(stage['count']==old['count'] and near(stage['mean_ns'],old['mean_ns']) and
                        stage['max_ns']==old['max_ns'],'old server stage changed')
            if stage['side']=='client' and stage['population']=='request_samples' and stage['stage']=='successful_latency':
                old=prior_stages['client'][0]['stages']['start_to_complete']
                require(stage['count']==old['count'] and near(stage['mean_ns'],old['mean_ns']) and
                        stage['max_ns']==old['max_ns'],'old client stage changed')
        for coverage in rows['app_coverage']:
            fields=coverage['fields']
            require(fields.get('records_dropped',0)==fields.get('invalid_timestamps',0)==fields.get('context_pool_misses',0)==0,'app dropped/invalid')
        threadrows=item['app-threads']['rows']
        item['thread_summary']={}
        for role in ROLES:
            pop=[x for x in threadrows['thread_population'] if x['side']==role][0]
            selected=[x for x in threadrows['thread'] if x['side']==role]
            require(len(selected)+pop['omitted_records']==pop['records_total'],'thread print population')
            require(len({x['identity'] for x in selected})==len(selected),'duplicate TID/start_ticks')
            for thread in selected:
                require(near(thread['cpu_seconds'],thread['user_cpu_seconds']+thread['system_cpu_seconds']),'thread CPU partition')
            total=sum(x['cpu_seconds'] for x in selected)
            leader=max(selected,key=lambda x:x['cpu_seconds'])
            item['thread_summary'][role]={'printed':len(selected),'omitted':pop['omitted_records'],
                'printed_cpu_seconds':total,'leader_tid':leader['tid'],'leader_comm':leader['comm'],
                'leader_cpu_seconds':leader['cpu_seconds'],'leader_share_of_printed_CPU_percent':100*leader['cpu_seconds']/total,
                'leader_runqueue_wait_ns':leader['runqueue_wait_ns'],
                'leader_voluntary_context_switches':leader['voluntary_ctxt_switches'],
                'leader_involuntary_context_switches':leader['nonvoluntary_ctxt_switches'],
                'scope':'sampled thread lifetime; share denominator is printed threads only; no CPU/RPC'}
        item['scope']='P2 old gather1/TCP; independent processor/executor/eventbase populations, not one causal request timeline'
    record_ids={r['run_id'] for r in detailed['record']}
    require(record_ids==set(profiles) and not record_ids & set(old_by_id),'new record identities')
    for run in detailed['record']:
        profile=profiles[run['run_id']]
        require(set(profile['roles'])==set(ROLES),'profile role coverage')
        for key,value in profile['parameters'].items():
            require(run['parameters'][key]==value,'profile workload identity')
        for role, data in profile['roles'].items():
            selection,coverage=data['selection'],data['decode']['thread_coverage']
            require(set(data['tables'])=={'self','children'},'profile reports')
            require(selection['tids_read']==coverage['sampled_tids_count']==coverage['reported_tids_count']==len(data['shares']),
                'sample/report TID coverage')
            require(len(selection['tids'])+selection['omitted_tids']==selection['tids_read'],'selected TID population')
            require(all(t['metadata']['event']==selection['ranking_event'] and t['metadata']['lost_samples_as_reported']==0
                        for t in data['tables'].values()),'profile denominator/loss report')
            share_sum=sum(x['self_event_percent'] for x in data['shares'])
            require(abs(share_sum-100)<1,'rounded event denominator')
            omissions={(x['tid'],x['report']):x for x in data['omissions']}
            for group in data['symbols']:
                omit=omissions[group['tid'],group['report']]
                require(len(group['rows'])+omit['omitted_symbols']==omit['symbol_rows_read'],'printed symbol population')
                expected={'Overhead'} if group['report']=='self' else {'Children','Self'}
                require(all(set(x['percent'])==expected for x in group['rows']),'self/children column confusion')
            main=max(data['shares'],key=lambda x:x['self_event_percent'])
            data['summary']={'sampled_event_percent_sum_rounded':share_sum,'largest_tid':main['tid'],
                'largest_tid_self_event_percent':main['self_event_percent'],
                'symbols_omitted_within_selected_threads':sum(x['omitted_symbols'] for x in data['omissions']),
                'top_self_symbols':next(x['rows'] for x in data['symbols'] if x['report']=='self' and x['tid']==main['tid']),
                'scope':'event-cost denominator of one endpoint/report, not utilization or thread-normalized percentage; no callchains printed'}
        run['profile']=profile
    # Correct physical page size versus per-connection arena capacity using both P and Q.
    for run in detailed['control-tail'] + detailed['record']:
        if run['parameters']['transport']=='urma':
            phase='control' if run in detailed['control-tail'] else 'record'
            key='/'.join((phase,run['parameters']['convergence_point'],run['parameters']['convergence_arm']))
            arenas[key]={'source_line':run['condition_source_line'],'source_input':'Q',
                         'connections':run['parameters']['connections'],'actual_memory':run['actual_memory']}
    arena_result={}
    for key,entry in arenas.items():
        arena_result[key]={'source_input':entry.get('source_input','P'),'source_line':entry['source_line'],
                          'connections':entry['connections'],'roles':{}}
        for role,items in entry['actual_memory'].items():
            require(sum(x['connection_summary_records'] for x in items)==entry['connections'],'arena connection coverage')
            arena_result[key]['roles'][role]={'actual_profiles':items,
                'total_connection_arena_mapped_bytes':sum(x['arena_mapped_bytes']*x['connection_summary_records'] for x in items)}
    tail = detailed['control-tail']
    missing_group={'point':'multi','arm':'timer','runs':tail,'summary':{key:stats([metrics(r)[key] for r in tail]) for key in metrics(tail[0])}}
    comparisons={}
    def metric_compare(label,before,after,scope):
        comparisons[label]={'scope':scope,'metrics':{key:compare(stats([x[key] for x in before]),stats([x[key] for x in after]))
            for key in sorted(set(before[0])&set(after[0]))}}
    def oldmetrics(phase,point,arm):
        values=[]
        for r in old_by_id.values():
            p=r['parameters']
            if (r['phase'],p['convergence_point'],p['convergence_arm'])==(phase,point,arm):
                values.append(metrics({'rpc':r['rpc'],'client_resource':r['cpu']}))
        return values
    for arm in ('tcp','fixed','shared','busy'):
        metric_compare('P0_multi_timer_to_'+arm,[metrics(r) for r in tail],oldmetrics('control','multi',arm),
                       'old P0 same-phase3repeats; Q only fills missing printed metrics')
    new={r['parameters']['convergence_arm']:r for r in detailed['record']}
    metric_compare('record_tcp_to_gather8',[metrics(new['tcp'])],[metrics(new['gather8'])],
                   'new two-run record phase, one run each; not uninstrumented repeatability acceptance')
    for arm,phase,oldarm in (('tcp','control','tcp'),('gather8','gather','gather8')):
        metric_compare('record_perturbation_'+arm,oldmetrics(phase,'multi',oldarm),[metrics(new[arm])],
                       'old3controls vs new1record; same executable, different time and instrumentation; not isolated overhead')
    def cpu_comparison(label,a,b):
        comparisons[label]={'scope':'sampled process lifetime, endpoints have different boundaries; no RPC normalization',
            'roles':{role:{metric:compare(groups[a]['summary'][role][metric],groups[b]['summary'][role][metric])
                for metric in groups[a]['summary'][role]} for role in ROLES}}
    cpu_comparison('P1_gather1_to_gather8_process','gather-cpu/multi/gather1','gather-cpu/multi/gather8')
    cpu_comparison('P0TCP_to_P1gather8_process','control-cpu/multi/tcp','gather-cpu/multi/gather8')
    return {'schema_version':1,'date':'2026-10-26','sources':[fingerprint(source),fingerprint(prior)],
        'scope':'Q reads old P evidence and adds exactly two record process pairs; no local target access; no performance acceptance',
        'checks':{'new_process_pairs':2,'old_control_metrics_now_complete':30,'old_control_tail_metrics_added':3,
            'old_control_and_gather_cpu_pairs':42,'old_app_pairs':2,'old_app_thread_pairs':2,
            'record_roles':4,'profile_samples':sum(v['decode']['thread_coverage']['sample_count'] for p in profiles.values() for v in p['roles'].values()),
            'thread_rows_omitted_in_old_app':sum(s['omitted'] for a in app.values() for s in a['thread_summary'].values()),
            'executable_hashes_unchanged':True,'server_clock_domain_verified':False,'analyzer_executed_hardware_workloads':False,
            'performance_acceptance':'not_established'},
        'identities':identities,'contracts':contracts,'print_sections':sections,'record_end':trailer,
        'control_tail':missing_group,'process_cpu':groups,'old_app':app,'new_record':detailed['record'],
        'arena_capacity_correction':{'scope':'HugeTLB page is2MiB; small arena2MiB per connection; multi arena4MiB per connection and16MiB per endpoint. Excludes metadata/queues/other mappings.',
            'prior_50_chapter_error':'2MiB page size was mistaken for multi per-connection mapped capacity; source evidence unchanged',
            'conditions':arena_result},'comparisons':comparisons,
        'limits':[
            'Resource/client business windows, process sampled lifetimes, app observer lifetimes and perf10s capture windows differ. Do not multiply self percentages by business CPU or subtract server means from client RTT.',
            'Server CPU/RPC remains unavailable: all42 server bounds explicitly not_computed for unverified client/server monotonic domains. Lifecycle averages are not aligned business averages.',
            'Self/Overhead is sampled event-cost share; Children is inclusive and overlapping. No callchain printed; matching names in flat tables cannot prove caller/callee lock ownership.',
            'Perf source tables were fully read, but Top8×Top4 output omits symbols/TIDs; unresolved addresses remain and symbol quality is not_assessed. Recorded zero loss is a report field, not proof of all hardware events.',
            'Only369 TCP client and803 SG8 client samples; low-frequency sampling and one run cannot precisely allocate small overhead differences or validate extreme tails.',
            'Old app is gather1, not gather8. Processor, executor, CallTimestamps and EventBase samples have distinct populations; no causal root_id join. Legacy client requestSent remains response-delivery callback.',
            'Q app request_samples p99 is empirical nearest-rank; server_summaries/processor/executor p99 are histogram upper bounds. P raw same-request server p99 differs legitimately from histogram output.',
            'Generic comm fbthrift_transp cannot identify a background thread role or distinguish cold lifetime work from hot request work without stacks/phase boundaries.',
            'Repository HEAD advanced to417ed while executable SHA stayed644a/64bf. No newer C++ empty-progress or channel-instrumentation benefit was tested by these records.',
            'New record contract differs from prior only in permitted gather flag argv placement/measurement profile according to saved workflow gate; this terminal does not expose complete expanded argv or raw plan files.',
        ]}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check',action='store_true')
    args=parser.parse_args()
    result=json.dumps(analyze(),indent=2,ensure_ascii=False,allow_nan=False)+'\n'
    if args.check:
        require(OUTPUT.read_text()==result,'Q evidence differs from reproduced output')
        print('Q terminal evidence reproduced exactly')
    else:
        OUTPUT.write_text(result)
        print(OUTPUT.relative_to(ROOT))


if __name__=='__main__':
    main()
