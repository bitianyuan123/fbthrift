#!/usr/bin/env python3
"""Recompute R candidate/app results and distinguish old-Q profile reprints."""
import argparse
from collections import Counter, defaultdict
import importlib.util
import json
from pathlib import Path
import statistics

ROOT = Path(__file__).resolve().parents[4]
SOURCE = ROOT / 'tmp_log/20261026/1750-011'
PREVIOUS = ROOT / 'docs/fbthrift-analysis/evidence/20261026-q-results.json'
HELPER = ROOT / 'docs/fbthrift-analysis/validation/20261026-q-results/analyze.py'
OUTPUT = ROOT / 'docs/fbthrift-analysis/evidence/20261026-r-results.json'
spec = importlib.util.spec_from_file_location('q_evidence_helpers', HELPER)
q = importlib.util.module_from_spec(spec)
spec.loader.exec_module(q)
require, near, row, stats, compare = q.require, q.near, q.row, q.stats, q.compare
ROLES = ('client', 'server')
ARMS = ('tcp', 'gather8', 'gather8-rx-yield')


def checked_app(value):
    require(len(value['client']) == 1, 'client stage population')
    client = value['client'][0]
    require(client['status'] == client['partition_sum_check']['status'] == 'valid', 'client stage status')
    counts = client['counts']
    n = counts['retained_samples']
    require(n > 0 and counts['successful_samples'] == counts['valid_samples'] == n and
            all(counts[k] == 0 for k in ('excluded_unsuccessful', 'missing_request_sent',
                                        'missing_reply_received', 'invalid_order')), 'client stage coverage')
    names = ('start_to_request_sent', 'request_sent_to_reply_received', 'reply_received_to_complete')
    for histogram in client['stages'].values():
        require(histogram['count'] == n and near(histogram['sum_ns'] / n, histogram['mean_ns']), 'client stage arithmetic')
    require(near(sum(client['stages'][s]['sum_ns'] for s in names),
                 client['stages']['start_to_complete']['sum_ns']), 'client same-sample partition')
    channel = client['channel_timing']
    require(channel['status'] == 'valid' and channel['counts']['valid_samples'] == n and
            channel['counts']['retained_samples'] == n and all(channel['counts'][k] == 0 for k in
                ('excluded_unsuccessful', 'missing', 'invalid', 'zero_first_frame')), 'channel coverage')
    for h in channel['stages'].values():
        require(h['count'] == n and h['sum_ns'] >= 0 and near(h['sum_ns']/n, h['mean_ns']), 'channel arithmetic')
    require(channel['stages']['first_response_payload_frame']['sum_ns'] <=
            channel['stages']['response_round_trip']['sum_ns'], 'channel first frame exceeds response')
    server = value['server_local']
    require(server['status'] == 'valid' and server['raw_samples'] == server['valid_ordered_samples'] > 0 and
            server['invalid_timestamps'] == server['duplicate_or_invalid_ids'] == server['omitted_coverage_records'] == 0,
            'server stage coverage')
    require(len(server['coverage']) == 1, 'server coverage record count')
    c = server['coverage'][0]
    require(c['complete'] and c['retained'] == c['sampled_calls'] == server['raw_samples'] and
            c['records_dropped'] == c['invalid_retained_timestamps'] == 0, 'server dropped samples')
    names = ('read_end_to_process_begin', 'process_begin_to_process_end',
             'process_end_to_write_begin', 'write_begin_to_write_end')
    require(all(h['count'] == server['raw_samples'] for h in server['stages'].values()), 'server stage count')
    require(near(sum(server['stages'][s]['mean_ns'] for s in names),
                 server['stages']['read_end_to_write_end']['mean_ns']), 'server same-sample partition')
    return value


def checked_yield(raw, parameters):
    k, enabled = parameters['connections'], bool(parameters['yield_after_rx'])
    require(raw['status'] == 'complete' and raw['yield_after_rx'] == {str(enabled).lower(): k}, 'RX yield configuration')
    count = raw['rx_progress_yields']
    require(count['records'] == k and type(count['sum']) is int and count['sum'] >= 0, 'RX yield count')
    require(enabled or count['sum'] == 0, 'disabled RX yield has positive counter')
    require(raw['mechanism_observed'] == (count['sum'] > 0), 'RX yield mechanism marker')
    return {'enabled': enabled, 'count': count['sum'], 'records': k,
            'mechanism_observed': count['sum'] > 0, 'scope': raw['scope']}


def one(entry, event, role):
    values = [v for v in entry['rows'][event] if v['side'] == role]
    require(len(values) == 1, f'expected one {event}/{role}')
    return values[0]


def summarize(runs):
    values = [q.metrics(r) for r in runs]
    return {k: stats([v[k] for v in values]) for k in values[0]}


def metric_comparison(before, after, scope):
    return {'scope': scope, 'metrics': {k: compare(before[k], after[k]) for k in before if k in after}}


def analyze(source=SOURCE, previous=PREVIOUS):
    prior = json.loads(Path(previous).read_text())
    prepared, ends, pages, gate, plans, identities, contracts, contract_flags = {}, {}, defaultdict(list), {}, [], {}, {}, {}
    phase, mode, columns, conditions = None, None, {}, {}
    detailed, system, printed_summary, retrieval, completion = defaultdict(list), {}, {}, [], {}
    profiles, profile_scope, profile_end = {}, None, None
    for n, r in q.decode(source):
        event = r.get('event')
        if event == 'overview_plan':
            require(r['suite'] == 'functional' and r['status'] == 'passed' and r['missing_runs'] == 0 and
                    r['planned_runs'] == r['analysis_runs'] == r['run_statuses']['completed'], 'standard functional gate')
            gate[r['plan']] = {'source_line': n, 'runs': r['analysis_runs'], 'status': r['status']}
        elif event == 'convergence_prepared':
            phase = r['phase']
            require(phase in ('candidate', 'app') and phase not in prepared, 'new phase population')
            prepared[phase] = {'source_line': n, **{k:v for k,v in r.items() if k != 'event'}}
        elif event == 'convergence_plan_end':
            require(r['status'] == 'validated', 'phase plan not validated')
            plans.append({'source_line': n, **{k:v for k,v in r.items() if k != 'event'}})
        elif event == 'scope':
            columns = r['columns']
            mode = 'cpu' if r.get('section') == 'cpu' else 'metrics'
            conditions = {}
            if mode == 'metrics':
                for p in r['plans']:
                    require(p['expected_runs'] == p['analysis_runs'] == p['original_run_files'] and
                            not p['missing_original_runids'] and not p['missing_analysis_runids'], 'raw/analysis inventory')
        elif event == 'contract':
            value = {k:v for k,v in r.items() if k not in ('event', 'id')}
            require(r['id'] not in contracts or contracts[r['id']] == value, 'contract id changed')
            contracts[r['id']] = value
            contract_flags[r['id']] = columns['contract_flags']
        elif event == 'identity':
            require(r['id'] not in identities or identities[r['id']] == r['value'], 'identity id changed')
            identities[r['id']] = r['value']
        elif event == 'condition':
            if mode == 'metrics':
                conditions[r['c']] = {'source_line': n, **r}
            else:
                require(not r['pairing_issues'], 'CPU condition pairing issue')
                conditions[r['c']] = row(columns['condition'], r['v'])
        elif event == 'run' and 'windows' in r:
            d = q.detailed_run(n, r, conditions[r['c']], columns)
            for role, t in d['transport_lifetime'].items():
                t['rx_yield'] = checked_yield(r['transport'][role]['rx_yield'], d['parameters'])
                b = t['batching']
                t['ratios']['parts_per_gathered_WR'] = b['gathered_send_parts']/b['gathered_send_wrs'] if b['gathered_send_wrs'] else None
                require(all(t['lifetime_counters'][f] == 0 for f in ('copied_tx_bytes', 'copied_rx_bytes', 'pool_misses',
                    'remote_credit_stalls', 'uncertain_posts', 'protocol_errors', 'write_errors')), 'transport anomalies')
            if phase == 'app':
                d['application_stages'] = checked_app(r['application_stages'])
            detailed[phase].append(d)
        elif event == 'summary':
            key = (phase, conditions[r['c']]['parameters']['convergence_point'], conditions[r['c']]['parameters']['convergence_arm'])
            require(r['eligible_runs'] == r['runs'] and not any(r['missing_metric_counts']), 'summary population')
            printed_summary[key] = {'source_line':n, 'names':columns['summary'], 'values':r['v']}
        elif event == 'run' and 'v' in r:
            key = (r['c'], r['r'])
            require(mode == 'cpu' and key not in system, 'duplicate CPU run')
            meta = row(columns['run'], r['v'])
            require(meta['status'] == 'completed' and meta['transport_validation'] == 'valid' and meta['proc_parse_errors'] == 0,
                    'CPU source status')
            system[key] = {'source_line':n, **meta, 'condition':conditions[r['c']], 'rows':defaultdict(list)}
        elif event in ('rpc', 'cohort', 'arrival', 'proc', 'resource', 'cpu_bounds', 'cpu_population'):
            value = row(columns[event], r['v']) if 'v' in r else {k:v for k,v in r.items() if k not in ('event', 'c', 'r', 'side')}
            system[(r['c'], r['r'])]['rows'][event].append({'source_line':n, 'side':r['side'], **value})
        elif event in ('baseline_end', 'end'):
            if event == 'baseline_end':
                require(r['population_error_count'] == 0 and all(e['reason'] == 'stdout_budget_exhausted' for e in r['errors']),
                        'non-pagination metrics error')
            else:
                require(r['error_count'] == 0, 'CPU print error')
            pages[phase + '/' + mode].append({'source_line':n, **r})
        elif event == 'convergence_end':
            require(r['capture_status'] == 'completed' and r['reporting_status'] == 'complete', 'workflow unfinished')
            ends[phase] = {'source_line':n, **r}
        elif event == 'diagnostic_phase':
            if r['transition'] == 'end':
                require(r['phase'] == 'raw_retrieval' and r['status'] == 'completed', 'raw retrieval failed')
                retrieval.append({'source_line':n, **r})
        elif event is None and 'run_id' in r:
            require(r['status'] == 'completed' and r['error'] is None, 'runner failure')
            require(r['run_id'] not in completion, 'runner printed duplicate run')
            completion[r['run_id']] = {'source_line':n, 'parameters':r['parameters']}
        elif event == 'profile_scope':
            profile_scope = {'source_line':n, **r}
            require(r['mode'] == 'perf-record' and r['top'] == 20 and r['thread_limit'] == 1, 'profile print contract')
        elif event == 'profile_run':
            old = [p for p in prior['new_record'] if p['run_id'] == r['run_id']]
            require(len(old) == 1 and old[0]['profile']['parameters'] == r['parameters'], 'profile must be old Q run')
            require(r['status'] == r['workload_status'] == 'completed', 'old profile run status')
            profiles[r['run_id']] = {'source_line':n, 'prior_reference':str(PREVIOUS.relative_to(ROOT)) + '#new_record/' + r['run_id'],
                'scope':'read-only reprint of old Q record; old P executable; no new capture', 'roles':{}}
        elif event in ('profile_capture', 'profile_decode', 'perf_table', 'profile_thread_selection', 'perf_tid_share', 'perf_thread', 'perf_symbols'):
            p = profiles[r['run_id']]['roles'].setdefault(r['role'], {'tables':{}, 'shares':[], 'filters':[], 'symbols':[]})
            old = next(p for p in prior['new_record'] if p['run_id'] == r['run_id'])['profile']['roles'][r['role']]
            if event == 'profile_capture':
                require(r['status'] == old['capture']['status'] == 'valid_tool_exit' and r['returncode'] == 0, 'old capture changed')
            elif event == 'profile_decode':
                require(r['status'] == 'valid' and r['thread_coverage'] == old['decode']['thread_coverage'] and
                        r['raw_data'] == old['decode']['raw_data'], 'old decode changed')
                p['capture_reference'] = {'source_line':n,'sample_count':r['thread_coverage']['sample_count'],
                    'sampled_tids_count':r['thread_coverage']['sampled_tids_count'],'symbol_quality':r['symbol_quality']}
            elif event == 'perf_table':
                table = old['tables'][r['report']]
                require(not r['source_state']['truncated'] and r['invalid_rows'] == 0 and
                        all(r[k] == table[k] for k in ('metadata', 'rows_read', 'unresolved_address_rows', 'columns')), 'old table changed')
                p['tables'][r['report']] = {'source_line':n, **{k:r[k] for k in ('metadata','rows_read','unresolved_address_rows')}}
            elif event == 'profile_thread_selection':
                require(not r['report_event_mismatch'] and len(r['tids']) == 1, 'profile TID selection')
                p['selection'] = {'source_line':n, **{k:r[k] for k in ('tids','tids_read','omitted_tids','ranking_event')}}
            elif event == 'perf_tid_share':
                p['shares'].append({'tid':r['tid'], 'self_event_percent':r['self_overhead_percent_sum'], 'selected':r['selected_for_symbols']})
            elif event == 'perf_thread':
                f = r['symbol_filter']
                require(f['matched_rows'] + f['excluded_rows'] == r['symbol_rows_read'] and
                        r['omitted_symbols'] == f['excluded_rows'] + f['matched_rows_not_printed'], 'profile filter coverage')
                p['filters'].append({'source_line':n,'report':r['report'],'tid':r['tid'],**f})
            else:
                symbols = []
                for v in r['rows']:
                    s = row(r['columns'],v)
                    require(any(t in s['symbol'] for t in profile_scope['symbol_contains_any']), 'filtered symbol mismatch')
                    symbols.append({'rank':s['rank'],'comm':r['comms'][s['comm_index']], 'dso':r['dsos'][s['dso_index']],
                        'percent':s['percent_by_original_column'], 'samples':s['samples_column'], 'symbol':s['symbol'],
                        'unresolved':s['unresolved_address'], 'truncated':s['symbol_truncated']})
                p['symbols'].append({'source_line':n,'report':r['report'],'tid':r['tid'],'rows':symbols})
        elif event == 'profile_end':
            require(r['status'] == 'page_complete' and r['read_errors'] == 0 and r['next_offset'] is None, 'old profile print incomplete')
            profile_end = {'source_line':n, **r}

    require({k:v['runs'] for k,v in gate.items()} == {'v2-functional':22,'v3-functional':7,'v2-functional-send-large':2}, 'standard gate count')
    require([p['process_pair_runs'] for p in plans] == [6,18,2] and set(ends) == {'candidate','app'}, 'new execution count')
    require(prepared['candidate']['runs'] == 24 and prepared['app']['runs'] == 2, 'prepared execution count')
    require(prepared['candidate']['binary_requirements'] == prepared['app']['binary_requirements'], 'new phases executable mismatch')
    require(len(detailed['candidate']) == 18 and len(detailed['app']) == 2 and len(system) == 18, 'detail populations')
    by_id = {r['run_id']:r for r in detailed['candidate'] + detailed['app']}
    require(len(by_id) == 20 and len(completion) == 18 and len(retrieval) == 36, 'duplicate/retrieval population')
    require(set(completion) == {r['run_id'] for r in detailed['candidate']}, 'runner/control identity')
    require([(v['parameters']['convergence_point'],v['parameters']['convergence_arm']) for v in completion.values()] ==
            [(p,arm) for _ in range(3) for p in ('small','multi') for arm in ARMS], 'interleaved runner order')
    for rid,v in completion.items():
        require(v['parameters'] == by_id[rid]['parameters'], 'runner parameters changed')
    groups = {}
    for phase,runs in detailed.items():
        for r in runs:
            p = r['parameters']
            key = '/'.join((phase,p['convergence_point'],p['convergence_arm']))
            g = groups.setdefault(key,{'runs':[]})
            g['runs'].append(r)
            c = contracts[r['contract']]
            require(c['timing'] == {'warmup_ms':2000,'duration_ms':15000,'drain_ms':5000}, 'workload timing')
            for role in ROLES:
                identity = identities[r['identities'][role]]
                expected = {Path(k).name:v for k,v in prepared[phase]['binary_requirements'][role].items()}
                require({b['name']:b['sha256'] for b in identity['binaries'] if b['status']=='valid'} == expected, 'new executable identity')
                flags = row(contract_flags[r['contract']],c[role]['flags'])
                require(not c[role]['ambiguous_flags'] and flags['io_threads']=='1' and
                        (role!='server' or flags['cpu_threads']=='3'), 'thread budget')
                require(c[role]['placement']['cpu_set']==('0-3' if role=='client' else '48-51') and
                        c[role]['placement']['numa_node']==('0' if role=='client' else '1'), 'placement changed')
                for name in ('poll_mode','idle_fallback','idle_poll_min_ns','idle_poll_max_ns','shared_poll_timer','send_gather_parts','yield_after_rx'):
                    require(flags['urma_'+name] == str(p[name]), 'observed contract flag')
                memory=(r['actual_memory'] or {}).get(role,[])
                require(p['transport']!='urma' or len(memory)==1, 'actual memory coverage')
                for mem in memory:
                    if p['transport']=='urma':
                        require(mem['memory_mode']=='hugetlb' and mem['hugepage_bytes']==2097152 and
                            mem['arena_mapped_bytes']==(2097152 if p['convergence_point']=='small' else 4194304) and
                            mem['connection_summary_records']==p['connections'], 'actual arena changed')
            if phase=='candidate':
                require(r['measurement_profile']['layer']=='baseline', 'control instrumentation')
            else:
                require(r['measurement_profile']['layer']=='app', 'app instrumentation')
    for key,g in groups.items():
        phase,point,arm = key.split('/')
        require(sorted(r['repeat_index'] for r in g['runs']) == ([0,1,2] if phase=='candidate' else [0]), 'repeated condition coverage')
        g['summary'] = summarize(g['runs'])
        printed = printed_summary[(phase,point,arm)]
        for name, v in zip(printed['names'],printed['values']):
            translated = {'total_us_per_rpc':'client_cpu_us_per_rpc','user_us_per_rpc':'client_user_us_per_rpc',
                          'system_us_per_rpc':'client_system_us_per_rpc'}.get(name,name)
            s = g['summary'][translated]
            require(all(near(a,b) for a,b in zip(v,(s['median'],s['min'],s['max'],s['n']))), 'printed summary not reproduced')
        g['printed_summary_line'] = printed['source_line']
        if arm!='tcp':
            g['mechanism_summary'] = {role:{field:stats([r['transport_lifetime'][role]['lifetime_counters'][field] for r in g['runs']]) for field in
                ('post_calls','send_wrs','send_cqes','poll_calls','empty_polls','poll_timer_settime_calls','poll_timer_read_events','poll_timer_due_continuations','poll_timer_dispatches')}
                for role in ROLES}
            for role in ROLES:
                for field in g['runs'][0]['transport_lifetime'][role]['ratios']:
                    g['mechanism_summary'][role][field]=stats([r['transport_lifetime'][role]['ratios'][field] for r in g['runs']])
                g['mechanism_summary'][role]['rx_progress_yields']=stats([r['transport_lifetime'][role]['rx_yield']['count'] for r in g['runs']])
    process = {}
    for entry in system.values():
        r = by_id[entry['run_id']]
        rpc,cohort = one(entry,'rpc','client'),one(entry,'cohort','client')
        q.rpc_validate(rpc,cohort)
        require(rpc['success']==r['rpc']['success'] and near(rpc['mean_ns']/1000,r['rpc']['mean_us']), 'CPU/business mismatch')
        p = r['parameters']
        for key,v in entry['condition'].items():
            if v is not None and key in p: require(p[key]==v,'CPU condition mismatch')
        result = {'source_line':entry['source_line'],'roles':{}}
        for role in ROLES:
            proc,bounds = one(entry,'proc',role),one(entry,'cpu_bounds',role)
            require(proc['status']=='valid' and near(proc['average_cpu_cores'],
                (proc['user_cpu_seconds']+proc['system_cpu_seconds'])/proc['elapsed_seconds']), 'process CPU denominator')
            data = {'process_lifetime':proc,'cpu_bounds':bounds}
            if role=='client':
                resource=one(entry,'resource',role)
                require(resource['status']=='valid' and near(resource['cpu_seconds_per_successful_rpc']*1e6,r['client_resource']['total_us_per_rpc']), 'resource CPU mismatch')
                require(near(resource['cpu_seconds_per_successful_rpc'],(resource['user_cpu_ns']+resource['system_cpu_ns'])/1e9/rpc['success']), 'resource CPU denominator')
                data['resource_window']=resource
                data['approximate_business_average_cpu_cores']=(resource['user_cpu_ns']+resource['system_cpu_ns'])/(resource['end_monotonic_ns']-resource['begin_monotonic_ns'])
                require(bounds['success_denominator']==rpc['success'],'CPU bounds denominator')
                for b in ('lower','upper'):
                    seconds,ratio=bounds['cpu_seconds_'+b],bounds['cpu_seconds_per_successful_rpc_'+b]
                    require((seconds is None and ratio is None) or near(seconds/rpc['success'],ratio),'CPU bound arithmetic')
            else:
                require(bounds['status']=='not_computed' and bounds['cpu_seconds_per_successful_rpc_lower'] is None and
                        bounds['cpu_seconds_per_successful_rpc_upper'] is None and one(entry,'cpu_population',role)['total']==0,
                        'server unsynchronized window')
            data.pop('source_line',None)
            result['roles'][role]=data
        process[r['run_id']]=result
    for key,g in groups.items():
        if not key.startswith('candidate/'):continue
        g['process_summary']={role:{field:stats([process[r['run_id']]['roles'][role]['process_lifetime'][field] for r in g['runs']]) for field in
            ('elapsed_seconds','average_cpu_cores','rss_peak_sampled_bytes','minor_faults','major_faults')}
            for role in ROLES}
        g['process_summary']['client']['approximate_business_average_cpu_cores']=stats([
            process[r['run_id']]['roles']['client']['approximate_business_average_cpu_cores'] for r in g['runs']])
    comparisons = {}
    for point in ('small','multi'):
        off,on=[groups['candidate/'+point+'/'+v]['runs'][0] for v in ('gather8','gather8-rx-yield')]
        require({k for k in off['parameters'] if off['parameters'][k]!=on['parameters'][k]} ==
                {'convergence_arm','yield_after_rx'}, 'yield comparison changes another parameter')
        for role in ROLES:
            c0,c1=[contracts[r['contract']][role] for r in (off,on)]
            f0,f1=[row(contract_flags[r['contract']],contracts[r['contract']][role]['flags']) for r in (off,on)]
            require(c0['placement']==c1['placement'] and {k for k in f0 if f0[k]!=f1[k]}=={'urma_yield_after_rx'},
                    'yield comparison changes another contract flag')
        for a,b in (('tcp','gather8'),('tcp','gather8-rx-yield'),('gather8','gather8-rx-yield')):
            ga,gb=[groups['candidate/'+point+'/'+v] for v in (a,b)]
            label=point+'/'+a+'_to_'+b
            comparisons[label]=metric_comparison(ga['summary'],gb['summary'],'same executable, same phase; three interleaved repeats; not capacity saturation proof')
            comparisons[label]['paired_by_repeat']=[{'repeat_index':ra['repeat_index'], 'before_run':ra['run_id'],'after_run':rb['run_id'],
                'change_percent':{k:(q.metrics(rb)[k]/q.metrics(ra)[k]-1)*100 for k in q.metrics(ra)}}
                for ra,rb in zip(sorted(ga['runs'],key=lambda r:r['repeat_index']),sorted(gb['runs'],key=lambda r:r['repeat_index']))]
        for arm in ('tcp','gather8'):
            oldkey=('control-cpu/' if arm=='tcp' else 'gather-cpu/')+point+'/'+arm
            old=prior['process_cpu'][oldkey]['runs']
            before={'qps':stats([r['qps'] for r in old]),'mean_us':stats([r['mean_rtt_us'] for r in old]),
                    'client_cpu_us_per_rpc':stats([r['roles']['client']['resource_window']['cpu_seconds_per_successful_rpc']*1e6 for r in old])}
            comparisons['cross_version/'+point+'/'+arm]=metric_comparison(before,groups['candidate/'+point+'/'+arm]['summary'],
                'P old controls reprinted in Q versus new R executable/time; cannot attribute the difference to one source change')
    for arm in ('tcp','gather8'):
        control=groups['candidate/multi/'+arm]
        app=groups['app/multi/'+arm]
        comparisons['app_perturbation/'+arm]=metric_comparison(control['summary'],app['summary'],
            'same executable three controls versus one later instrumented app; not a paired overhead experiment')
        r=app['runs'][0]
        sample_mean=r['application_stages']['client'][0]['stages']['start_to_complete']['mean_ns']/1000
        app['sample_RTT_vs_full_cohort']={'retained_mean_us':sample_mean,'full_cohort_mean_us':r['rpc']['mean_us'],
            'change_percent':(sample_mean/r['rpc']['mean_us']-1)*100,'scope':'different populations; no substitution or exact causal subtraction'}
    require(len(profiles)==2 and profile_end is not None,'old Q profile reprint population')
    for p in profiles.values():
        for role,v in p['roles'].items():
            require(len(v['shares'])==v['selection']['tids_read'] and v['selection']['tids_read']-1==v['selection']['omitted_tids'], 'profile full TID shares')
            for f,s in zip(v['filters'],v['symbols']):
                require(f['report']==s['report'] and f['matched_rows']-f['matched_rows_not_printed']==len(s['rows']), 'printed filtered symbol count')
    return {'schema_version':1,'date':'2026-10-26','sources':[q.fingerprint(source),q.fingerprint(previous),q.fingerprint(HELPER)],
        'scope':'R target terminal only; standard functional31 + candidate functional6 + control18 + app2; Q profiles only reprinted. No target access by analyzer.',
        'checks':{'standard_functional_pairs':31,'candidate_functional_pairs':6,'control_pairs':18,'app_pairs':2,'new_process_pairs':57,
            'new_record_pairs':0,'old_record_pairs_reprinted':2,'old_record_sample_count':sum(v['capture_reference']['sample_count'] for p in profiles.values() for v in p['roles'].values()),
            'control_CPU_endpoints':36,'server_clock_domain_verified':False,'performance_acceptance':'not_established'},
        'execution':{'standard_gate':gate,'prepared':prepared,'plans':plans,'ends':ends,'pages':dict(pages),
            'control_runner_order':[{'run_id':rid,'source_line':v['source_line'],'point':v['parameters']['convergence_point'],
                'arm':v['parameters']['convergence_arm']} for rid,v in completion.items()],
            'raw_retrieval':{'completed_endpoints':len(retrieval),'elapsed_seconds':stats([v['elapsed_seconds'] for v in retrieval]),
                'bytes':sum(v['bytes'] for v in retrieval),'scope':'artifact retrieval printed from saved runner log; not RPC execution time'}},
        'identities':identities,'contracts':contracts,'contract_flag_columns':contract_flags,'groups':groups,'process_cpu':process,
        'comparisons':comparisons,'old_Q_filtered_profiles':{'scope':profile_scope,'profiles':profiles,'end':profile_end},
        'limits':[
            'Server source identity is e2a0fd296e582baedba16d1383d77f8f50c4e332 clean; checkout mentioned outside this log is not measured identity. Client repository identity was not printed; executable SHA is verified.',
            'Control client getrusage approximate business windows, process sampled lifetimes and server/client clocks differ. Server CPU/RPC remains not_computed; no cross-host normalization.',
            'RX-yield counters and post/poll/SG counters cover connection lifetime including warmup/drain. They cannot be divided by 15-second RPC counts to infer per-RPC cost.',
            'Same-version yield-off/on ranges overlap for multi QPS/mean/CPU. Three repeats and a max statistic do not establish extreme tails or load capacity.',
            'Client callback same-sample partition is valid but requestSent is synthetic. Channel intervals have distinct origins, may synthesize write completion and are not pure transport/network or an RTT partition.',
            'App retained sample RTT differs from full cohort. Server samples may include warmup/drain; no client/server sample join or processor/executor causal join. Do not add P99 or subtract server means from RTT.',
            'Current app prints callback/channel and server CallTimestamps only; no new processor/executor/EventBase breakdown, per-thread lifecycle output, PMU or BPF evidence.',
            'Filtered flat profiles are old Q captures with old executable SHA; retain self/children denominators and omission counts. They are not current R hotspots and do not establish caller/callee lock ownership.',
            'New executable combines multiple changes. P-to-R comparisons also differ in time; isolated source-level benefit cannot be inferred. No new hardware bandwidth/IRQ evidence or capacity sweep.',
        ]}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check',action='store_true')
    args=parser.parse_args()
    result=json.dumps(analyze(),indent=2,ensure_ascii=False,allow_nan=False)+'\n'
    if args.check:
        require(OUTPUT.read_text()==result,'R evidence differs from reproduced output')
        print('R terminal evidence reproduced exactly')
    else:
        OUTPUT.write_text(result)
        print(OUTPUT.relative_to(ROOT))


if __name__=='__main__': main()
