#!/usr/bin/env python3
"""Recompute T owner-turn controls, same-request write split and current record."""
import argparse
from collections import defaultdict
import importlib.util
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[4]
SOURCE=ROOT/'tmp_log/20261026/2020-013'
PREVIOUS=ROOT/'docs/fbthrift-analysis/evidence/20261026-s-results.json'
HELPER=ROOT/'docs/fbthrift-analysis/validation/20261026-s-results/analyze.py'
OUTPUT=ROOT/'docs/fbthrift-analysis/evidence/20261026-t-results.json'
spec=importlib.util.spec_from_file_location('s_evidence_helpers',HELPER)
s=importlib.util.module_from_spec(spec);spec.loader.exec_module(s)
r,q=s.r,s.q
require,near,row,stats=q.require,q.near,q.row,q.stats
ROLES=('client','server')
SELECTED={'small':'gather8','multi':'gather8-spin8us'}


def checked_app(app):
    s.checked_split(app)
    server=app['server_local'];split=server['write_split'];n=server['valid_ordered_samples']
    require(split['status']==split['coverage_check']==split['partition_sum_check']=='valid','write split status')
    require(split['retained_samples']==split['counts']['valid_samples']==n and
        all(split['counts'][k]==0 for k in ('missing','invalid','excluded_invalid_base')),'write split coverage')
    stages=split['stages']
    for h in stages.values():require(h['count']==n and near(h['sum_ns']/n,h['mean_ns']),'write split arithmetic')
    require(stages['write_begin_to_write_submitted']['sum_ns']+stages['write_submitted_to_write_end']['sum_ns']==
        stages['write_begin_to_write_end']['sum_ns'],'write split additive sums')
    require(near(stages['write_begin_to_write_end']['mean_ns'],server['stages']['write_begin_to_write_end']['mean_ns']),
        'write subset differs from complete server population')
    return app


def add_profile(profiles,n,v):
    event=v['event'];profile=profiles[v['run_id']]['roles'].setdefault(v['role'],{'tables':{},'shares':[],'symbols':[],'omissions':[]})
    if event=='profile_capture':
        require(v['status']=='valid_tool_exit' and v['returncode']==0,'profile capture failed')
        profile['capture']={'source_line':n,'status':v['status'],'window':v['window']}
    elif event=='profile_decode':
        require(v['status']=='valid' and not v['failed_decode_steps'] and v['thread_coverage']['status']=='valid' and
            v['thread_coverage']['inventory_complete'],'profile decode incomplete')
        profile['decode']={'source_line':n,**{key:v[key] for key in ('status','detail','inline','elapsed_seconds','raw_data',
            'symbol_quality','symbol_warning_steps','thread_coverage','representation')}}
    elif event=='profile_stderr':
        require(not v['source_state']['truncated'],'profile stderr truncated')
        profile['stderr']={'source_line':n,'file_bytes':v['source_state']['file_bytes'],'omitted_chars_in_read_prefix':v['omitted_chars_in_read_prefix'],
            'excerpt':v['excerpt'],'scope':v['scope']}
    elif event=='perf_table':
        require(v['status']=='parsed' and v['invalid_rows']==0 and not v['source_state']['truncated'],'profile table truncated or invalid')
        profile['tables'][v['report']]={'source_line':n,**{key:v[key] for key in ('columns','metadata','rows_read',
            'unresolved_address_rows','unknown_symbol_rows','invalid_rows')},'file_bytes':v['source_state']['file_bytes']}
    elif event=='profile_thread_selection':
        require(not v['report_event_mismatch'],'profile event mismatch')
        profile['selection']={'source_line':n,**{key:v[key] for key in ('tids','tids_read','omitted_tids','ranking_event')}}
    elif event=='perf_tid_share':
        profile['shares'].append({'source_line':n,'tid':v['tid'],'self_event_percent':v['self_overhead_percent_sum'],
            'selected_for_symbols':v['selected_for_symbols']})
    elif event=='perf_thread':
        profile['omissions'].append({'source_line':n,**{key:v[key] for key in ('tid','report','symbol_rows_read','omitted_symbols')}})
    else:
        parsed=[]
        for values in v['rows']:
            x=row(v['columns'],values)
            parsed.append({'rank':x['rank'],'comm':v['comms'][x['comm_index']],'dso':v['dsos'][x['dso_index']],
                'percent':x['percent_by_original_column'],'samples':x['samples_column'],'symbol':x['symbol'],
                'unresolved':x['unresolved_address'],'truncated':x['symbol_truncated'],'symbol_original_chars':x['symbol_original_chars']})
        profile['symbols'].append({'source_line':n,'tid':v['tid'],'report':v['report'],'rows':parsed})


def check_profiles(profiles,by_id):
    for rid,p in profiles.items():
        require(rid in by_id and set(p['roles'])==set(ROLES),'profile workload population')
        require(all(by_id[rid]['parameters'][k]==v for k,v in p['parameters'].items()),'profile workload contract')
        require(p['profile_options']==dict(mode='perf-record',frequency=99,call_graph='dwarf,8192',duration_seconds=10,
            decode=True,detail='summary',inline=False,decode_timeout_seconds=60),'profile options')
        for role,d in p['roles'].items():
            coverage=d['decode']['thread_coverage'];selection=d['selection']
            require(set(d['tables'])=={'self','children'} and coverage['sample_count']>0,'profile report coverage')
            require(selection['tids_read']==coverage['sampled_tids_count']==coverage['reported_tids_count']==len(d['shares']),
                'profile TID population')
            require(len(selection['tids'])+selection['omitted_tids']==selection['tids_read'],'profile TID selection')
            require(all(t['metadata']['event']==selection['ranking_event'] and t['metadata']['lost_samples_as_reported']==0
                for t in d['tables'].values()),'profile event denominator or reported loss')
            share=sum(x['self_event_percent'] for x in d['shares']);require(abs(share-100)<1,'rounded profile share denominator')
            omissions={(x['tid'],x['report']):x for x in d['omissions']}
            require(set(omissions)=={(tid,report) for tid in selection['tids'] for report in ('self','children')},'profile selected reports')
            for group in d['symbols']:
                omission=omissions[group['tid'],group['report']]
                require(len(group['rows'])+omission['omitted_symbols']==omission['symbol_rows_read'],'profile symbol omissions')
                expected={'Overhead'} if group['report']=='self' else {'Children','Self'}
                require(all(set(x['percent'])==expected for x in group['rows']),'profile self/children columns')
            main=max(d['shares'],key=lambda x:x['self_event_percent'])
            top=next(x['rows'] for x in d['symbols'] if x['report']=='self' and x['tid']==main['tid'])
            d['summary']={'rounded_self_event_percent_sum':share,'leading_tid':main['tid'],'leading_tid_self_event_percent':main['self_event_percent'],
                'printed_self_event_percent':sum(x['percent']['Overhead'] for g in d['symbols'] if g['report']=='self' for x in g['rows']),
                'symbols_omitted_within_selected_threads':sum(x['omitted_symbols'] for x in d['omissions']),
                'leading_tid_top_self_symbols':top,'scope':'one endpoint cycles event-cost denominator; not CPU utilization, counts or callchains'}


def analyze(source=SOURCE,previous=PREVIOUS):
    old=json.loads(Path(previous).read_text())
    prepared,ends,gate,identities,contracts,flag_columns={},{},{},{},{},{}
    pages,details,systems,sections=defaultdict(list),defaultdict(list),{},{}
    plans,summaries,completion,retrieval,profiles=[],{},[],[],{}
    phase,mode,context,conditions,columns=None,None,None,{},{}
    for n,v in q.decode(source):
        event=v.get('event')
        if event=='supplement_section':
            context=v['section'];require(context not in sections,'duplicate supplement section')
            sections[context]={'source_line':n,'directory':v['directory']};mode='system'
        elif event=='supplement_section_end':
            require(v['status']=='complete' and v['next_offset'] is None,'supplement incomplete')
            sections[context]['end']={'source_line':n,**v}
        elif event=='supplement_end':require(v['status']=='complete','supplement final incomplete')
        elif event=='overview_plan':
            require(v['status']=='passed' and v['missing_runs']==0 and v['planned_runs']==v['analysis_runs']==v['run_statuses']['completed'],
                'standard functional gate')
            gate[v['plan']]={'source_line':n,'runs':v['analysis_runs'],'status':v['status']}
        elif event=='convergence_prepared':
            phase=v['phase'];require(phase in ('io-turn','app','perf-record') and phase not in prepared,'unexpected new phase')
            prepared[phase]={'source_line':n,**v};context=phase;mode='metrics'
        elif event=='convergence_plan_end':
            require(v['status']=='validated','plan not validated');plans.append({'source_line':n,**v})
        elif event=='convergence_cpu_section':context='control-cpu';mode='system'
        elif event=='scope':
            columns=v['columns'];conditions={}
            if v.get('selected_suite'):
                mode='metrics';context=phase
                for p in v['plans']:require(p['expected_runs']==p['analysis_runs']==p['original_run_files'] and
                    not p['missing_original_runids'] and not p['missing_analysis_runids'],'original/analysis inventory')
        elif event=='condition':
            if mode=='metrics':conditions[v['c']]={'source_line':n,**v}
            else:
                require(not v['pairing_issues'],'system pairing issue');conditions[v['c']]=row(columns['condition'],v['v'])
        elif event=='identity':
            require(v['id'] not in identities or identities[v['id']]==v['value'],'identity id changed');identities[v['id']]=v['value']
        elif event=='contract':
            val={k:x for k,x in v.items() if k not in ('event','id')}
            require(v['id'] not in contracts or contracts[v['id']]==val,'contract id changed')
            contracts[v['id']]=val;flag_columns[v['id']]=columns['contract_flags']
        elif event=='run' and 'windows' in v:
            d=q.detailed_run(n,v,conditions[v['c']],columns)
            require(v['status'][3]==('valid' if d['parameters']['transport']=='urma' else 'not_requested'),'feature validation status')
            for role,t in d['transport_lifetime'].items():
                t['rx_yield']=r.checked_yield(v['transport'][role]['rx_yield'],d['parameters'])
                b=t['batching'];c=t['lifetime_counters']
                t['ratios'].update(parts_per_gathered_WR=b['gathered_send_parts']/b['gathered_send_wrs'] if b['gathered_send_wrs'] else None,
                    bytes_per_gathered_WR=b['gathered_send_bytes']/b['gathered_send_wrs'] if b['gathered_send_wrs'] else None,
                    send_WR_per_CQE=c['send_wrs']/c['send_cqes'])
                t['distributions']={k:v['transport'][role]['batching'][k] for k in
                    ('histogram_upper_bounds','write_parts_histogram','accepted_post_wrs_histogram','send_gather_parts')}
                require(all(c[k]==0 for k in ('copied_tx_bytes','copied_rx_bytes','pool_misses','remote_credit_stalls',
                    'uncertain_posts','protocol_errors','write_errors')),'transport anomaly')
            if phase=='app':d['application_stages']=checked_app(v['application_stages'])
            details[phase].append(d)
        elif event=='summary':
            p=conditions[v['c']]['parameters'];key='/'.join((phase,p['convergence_point'],p['convergence_arm']))
            require(v['eligible_runs']==v['runs'] and not any(v['missing_metric_counts']),'summary population')
            summaries[key]={'source_line':n,'names':columns['summary'],'v':v['v']}
        elif event=='run' and 'v' in v:
            key=(context,v['c'],v['r']);require(key not in systems,'duplicate system run');meta=row(columns['run'],v['v'])
            require(meta['status']=='completed' and meta['transport_validation']=='valid' and meta['proc_parse_errors']==0,'system status')
            systems[key]={'source_line':n,**meta,'condition':conditions[v['c']],'rows':defaultdict(list)}
        elif event in ('rpc','cohort','arrival','proc','resource','cpu_bounds','cpu_population','app_stage','app_population','app_coverage',
            'app_samples','app_resolution','thread','thread_population'):
            data=row(columns[event],v['v']) if 'v' in v else {k:x for k,x in v.items() if k not in ('event','c','r','side')}
            if event=='app_coverage':data['fields']=v['fields']
            systems[(context,v['c'],v['r'])]['rows'][event].append({'source_line':n,'side':v['side'],**data})
        elif event in ('baseline_end','end'):
            if event=='baseline_end':require(v['population_error_count']==0 and
                all(e['reason']=='stdout_budget_exhausted' for e in v['errors']),'nonpagination print error')
            else:require(v['error_count']==0,'system print error')
            pages[context+'/'+mode].append({'source_line':n,**v})
        elif event=='convergence_end':
            require(v['capture_status']=='completed' and v['reporting_status']=='complete','workflow incomplete');ends[phase]={'source_line':n,**v}
        elif event is None and 'run_id' in v:
            require(v['status']=='completed' and v['error'] is None,'runner failed');completion.append({'source_line':n,**v})
        elif event=='diagnostic_phase' and v['transition']=='end':
            require(v['phase']=='raw_retrieval' and v['status']=='completed','retrieval failed');retrieval.append(v)
        elif event=='profile_run':
            require(v['run_id'] not in profiles and v['status']==v['workload_status']=='completed','profile run invalid')
            profiles[v['run_id']]={'source_line':n,**{k:v[k] for k in ('parameters','configured_timing','profile_options')},'roles':{}}
        elif event in ('profile_capture','profile_decode','profile_stderr','perf_table','profile_thread_selection','perf_tid_share','perf_thread','perf_symbols'):
            add_profile(profiles,n,v)
        elif event=='profile_end':
            require(v['status']=='page_complete' and v['read_errors']==0 and v['partial_run_offset'] is None,'profile print incomplete')
            pages['perf-record/profiles'].append({'source_line':n,**v})
    require({k:v['runs'] for k,v in gate.items()}=={'v2-functional':22,'v3-functional':7,'v2-functional-send-large':2},'standard function count')
    require([p['process_pair_runs'] for p in plans]==[6,18,2,2] and set(ends)=={'io-turn','app','perf-record'},'new execution count')
    require([prepared[k]['runs'] for k in ('io-turn','app','perf-record')]==[24,2,2],'prepared count')
    require(all(v['binary_requirements']==prepared['io-turn']['binary_requirements'] for v in prepared.values()),'prepared binary changed')
    require(len(details['io-turn'])==18 and len(details['app'])==len(details['perf-record'])==2 and len(systems)==24,'detail populations')
    require([p['printed_runs'] for p in pages['io-turn/metrics']]==[15,3] and pages['io-turn/metrics'][-1]['complete'],'metric pagination incomplete')
    require([p['next_offset'] for p in pages['control-cpu/system']]==[5,None],'CPU pagination incomplete')
    require([p['next_offset'] for p in pages['perf-record/profiles']]==[1,None],'record pagination incomplete')
    require(set(sections)=={'app','app-threads','app-cpu'},'supplement sections')
    same_boot={role:next(v for v in identities.values() if v['role']==role)['boot_id']==
        next(v for v in old['identities'].values() if v['role']==role)['boot_id'] for role in ROLES}
    by_id={d['run_id']:d for ds in details.values() for d in ds};require(len(by_id)==22,'duplicate detailed run')
    require(len(completion)==18 and len(retrieval)==36 and {v['run_id'] for v in completion}=={v['run_id'] for v in details['io-turn']},'runner repetition')
    require([(v['parameters']['convergence_point'],v['parameters']['convergence_arm']) for v in completion]==
        [(p,a) for _ in range(3) for p in SELECTED for a in ('tcp',SELECTED[p],SELECTED[p]+'-turn1')],'interleaved execution order')
    for v in completion:require(v['parameters']==by_id[v['run_id']]['parameters'],'runner parameters differ')
    groups={}
    for phase,ds in details.items():
        for d in ds:
            p=d['parameters'];key='/'.join((phase,p['convergence_point'],p['convergence_arm']));groups.setdefault(key,{'runs':[]})['runs'].append(d)
            c=contracts[d['contract']];require(c['timing']==dict(warmup_ms=2000,duration_ms=15000,drain_ms=5000),'timing contract')
            require(p['yield_after_rx']==0 and p['poll_turn_ns']==25000 and p['min_spin_ns']==8000,'nonexperimental budget changed')
            require(p['polls_per_turn']==(1 if p['convergence_arm'].endswith('-turn1') else 8),'turn arm mislabeled')
            require(p['active_spin_ns']==(8000 if 'spin8us' in p['convergence_arm'] else 50000),'spin arm mislabeled')
            for role in ROLES:
                identity=identities[d['identities'][role]];expected={Path(k).name:v for k,v in prepared[phase]['binary_requirements'][role].items()}
                require({b['name']:b['sha256'] for b in identity['binaries'] if b['status']=='valid'}==expected,'executable identity mismatch')
                flags=row(flag_columns[d['contract']],c[role]['flags'])
                require(not c[role]['ambiguous_flags'] and flags['io_threads']=='1' and (role!='server' or flags['cpu_threads']=='3'),'thread budget')
                require(c[role]['placement']['cpu_set']==('0-3' if role=='client' else '48-51') and c[role]['placement']['numa_node']==('0' if role=='client' else '1'),'placement changed')
                for name in ('poll_mode','idle_fallback','idle_poll_min_ns','idle_poll_max_ns','shared_poll_timer','send_gather_parts','yield_after_rx','min_spin_ns','polls_per_turn','poll_turn_ns'):
                    require(flags['urma_'+name]==str(p[name]),'observed contract flag')
                require(flags['urma_spin_ns']==str(p['active_spin_ns']),'spin flag contract')
                memory=(d['actual_memory'] or {}).get(role,[]);require(p['transport']!='urma' or len(memory)==1,'actual memory missing')
                for mem in memory:require(mem['memory_mode']=='hugetlb' and mem['hugepage_bytes']==2097152 and
                    mem['arena_mapped_bytes']==(2097152 if p['convergence_point']=='small' else 4194304) and mem['connection_summary_records']==p['connections'],'actual arena changed')
            require(d['measurement_profile']['layer']==('baseline' if phase=='io-turn' else phase),'measurement layer')
    for key,g in groups.items():
        require(sorted(v['repeat_index'] for v in g['runs'])==([0,1,2] if key.startswith('io-turn/') else [0]),'repeat population')
        g['summary']=r.summarize(g['runs']);printed=summaries[key]
        for name,value in zip(printed['names'],printed['v']):
            h=g['summary'][name];require(all(near(a,b) for a,b in zip(value,(h['median'],h['min'],h['max'],h['n']))),'summary mismatch')
        g['printed_summary_line']=printed['source_line']
        if g['runs'][0]['transport_lifetime']:
            g['mechanism_summary']={}
            for role in ROLES:
                base=g['runs'][0]['transport_lifetime'][role];result={}
                for category in ('lifetime_counters','batching','ratios'):
                    result.update({k:stats([d['transport_lifetime'][role][category][k] for d in g['runs']]) for k in base[category]})
                g['mechanism_summary'][role]=result
    cpu,app={},{}
    for (ctx,_,_),entry in systems.items():
        rid=entry['run_id'];original=by_id[rid]
        for k,v in entry['condition'].items():
            if v is not None and k in original['parameters']:require(v==original['parameters'][k],'system condition differs')
        rpc,cohort=r.one(entry,'rpc','client'),r.one(entry,'cohort','client');q.rpc_validate(rpc,cohort)
        require(rpc['success']==original['rpc']['success'] and near(rpc['mean_ns']/1000,original['rpc']['mean_us']),'system RPC differs')
        if ctx.endswith('cpu'):cpu[rid]=s.checked_cpu(entry,original)
        else:
            arm=original['parameters']['convergence_arm'];target=app.setdefault(arm,{'run_id':rid,'identities':original['identities'],'contract':original['contract']})
            require(target['run_id']==rid,'app/thread run mismatch');target[ctx]={'source_line':entry['source_line'],'rows':dict(entry['rows'])}
            if ctx=='app':
                for cov in entry['rows']['app_coverage']:require(all(cov['fields'].get(k,0)==0 for k in ('records_dropped','context_pool_misses','invalid_timestamps')),'observer coverage')
                for stage in entry['rows']['app_stage']:
                    if stage['side']=='server' and stage['population']=='server_summaries':
                        h=original['application_stages']['server_local']['stages'][stage['stage']]
                        require(stage['count']==h['count'] and near(stage['mean_ns'],h['mean_ns']) and stage['max_ns']==h['max_ns'],'server supplement changed')
    require(len(cpu)==20 and len(app)==2,'CPU/app population')
    for arm,context in app.items():
        context['thread_summary']={}
        for role in ROLES:
            pop=next(x for x in context['app-threads']['rows']['thread_population'] if x['side']==role)
            ts=[x for x in context['app-threads']['rows']['thread'] if x['side']==role]
            require(len(ts)+pop['omitted_records']==pop['records_total'],'thread print population')
            for t in ts:require(near(t['cpu_seconds'],t['user_cpu_seconds']+t['system_cpu_seconds']),'thread CPU partition')
            leader=max(ts,key=lambda x:x['cpu_seconds'] or 0)
            context['thread_summary'][role]={'printed':len(ts),'omitted':pop['omitted_records'],'printed_cpu_seconds':sum(t['cpu_seconds'] or 0 for t in ts),
                'leader':{k:leader[k] for k in ('tid','start_ticks','comm','cpu_seconds','user_cpu_seconds','system_cpu_seconds','runqueue_wait_ns','voluntary_ctxt_switches','nonvoluntary_ctxt_switches')},
                'scope':'sampled thread lifetime edges, top4 only; TCP/URMA lifetimes and work differ, never normalize by business RPCs'}
    for key,g in groups.items():
        if not key.startswith('io-turn/'):continue
        g['process_summary']={role:{field:stats([cpu[d['run_id']]['roles'][role]['process_lifetime'][field] for d in g['runs']]) for field in
            ('elapsed_seconds','average_cpu_cores','rss_peak_sampled_bytes','minor_faults','major_faults')} for role in ROLES}
        g['process_summary']['client']['approximate_business_average_cpu_cores']=stats([cpu[d['run_id']]['roles']['client']['approximate_business_average_cpu_cores'] for d in g['runs']])
    check_profiles(profiles,by_id);require(set(profiles)=={d['run_id'] for d in details['perf-record']},'record profile population')
    comparisons={}
    for point,arm in SELECTED.items():
        for a,b in (('tcp',arm),('tcp',arm+'-turn1'),(arm,arm+'-turn1')):
            ga,gb=[groups['io-turn/'+point+'/'+x] for x in (a,b)]
            if a==arm:
                pa,pb=ga['runs'][0]['parameters'],gb['runs'][0]['parameters'];require({k for k in pa if pa[k]!=pb[k]}=={'convergence_arm','polls_per_turn'},'turn candidate changes another parameter')
                for role in ROLES:
                    ca,cb=[contracts[g['runs'][0]['contract']][role] for g in (ga,gb)]
                    fa,fb=[row(flag_columns[g['runs'][0]['contract']],contracts[g['runs'][0]['contract']][role]['flags']) for g in (ga,gb)]
                    require(ca['placement']==cb['placement'] and {k for k in fa if fa[k]!=fb[k]}=={'urma_polls_per_turn'},'turn candidate changes another contract flag')
            label=point+'/'+a+'_to_'+b;comparisons[label]=r.metric_comparison(ga['summary'],gb['summary'],'same executable, interleaved3repeats; ranges are not confidence intervals')
            comparisons[label]['paired_by_repeat']=[{'repeat_index':x['repeat_index'],'before_run':x['run_id'],'after_run':y['run_id'],
                'change_percent':{k:(q.metrics(y)[k]/q.metrics(x)[k]-1)*100 for k in q.metrics(x)}} for x,y in
                zip(sorted(ga['runs'],key=lambda x:x['repeat_index']),sorted(gb['runs'],key=lambda x:x['repeat_index']))]
        for a in ('tcp',arm):comparisons['cross_version/'+point+'/'+a]=r.metric_comparison(old['groups']['cpu-candidates/'+point+'/'+a]['summary'],
            groups['io-turn/'+point+'/'+a]['summary'],'S0a13aad vs Tbb29b00; unchanged selected turn8/spin configuration, different binary/time, no isolated patch attribution')
    for phase in ('app','perf-record'):
        for arm in ('tcp','gather8-spin8us'):
            g=groups[phase+'/multi/'+arm]
            comparisons[phase+'_perturbation/'+arm]=r.metric_comparison(groups['io-turn/multi/'+arm]['summary'],g['summary'],
                'same executable,3control versus1later sampled run; not paired instrumentation-overhead measurement')
            if phase=='app':
                d=g['runs'][0];sv=d['application_stages']['server_local'];sample=d['application_stages']['client'][0]['stages']['start_to_complete']['mean_ns']/1000
                process,write=sv['process_split']['stages'],sv['write_split']['stages']
                g['population_notes']={'retained_RTT_mean_us':sample,'full_cohort_mean_us':d['rpc']['mean_us'],'sample_mean_change_percent':(sample/d['rpc']['mean_us']-1)*100,
                    'server_handoff_fraction_of_process':process['reply_ready_to_process_end']['sum_ns']/process['process_begin_to_process_end']['sum_ns'],
                    'server_before_submit_fraction_of_write':write['write_begin_to_write_submitted']['sum_ns']/write['write_begin_to_write_end']['sum_ns'],
                    'scope':'same server samples permit local partition; no cross-host join, RTT subtraction or applying turn8 stages to turn1'}
    return {'schema_version':1,'date':'2026-10-26','sources':[q.fingerprint(p) for p in (source,previous,HELPER,s.HELPER,r.HELPER)],
        'scope':'New T59 pairs only; S retained for explicitly cross-version comparisons. No target workload executed by this analyzer.',
        'checks':{'new_standard_functional_pairs':31,'new_candidate_functional_pairs':6,'new_control_pairs':18,'new_app_pairs':2,'new_record_pairs':2,
            'new_process_pairs':59,'control_CPU_endpoints':36,'app_CPU_endpoints':4,'record_endpoint_samples':sum(d['decode']['thread_coverage']['sample_count'] for p in profiles.values() for d in p['roles'].values()),
            'same_endpoint_boot_ids_as_S':same_boot,'cross_host_business_window_alignment_verified':False,
            'server_local_same_request_partition':'validated',
            'clock_scope':'Server same-request steady-clock stages are local and validated; server proc CPU cannot be normalized to a client-host business window without cross-host alignment.',
            'performance_acceptance':'not_established'},
        'execution':{'standard_gate':gate,'prepared':prepared,'plans':plans,'ends':ends,'print_pages':dict(pages),'supplement_sections':sections,
            'runner_order':[{'source_line':v['source_line'],'run_id':v['run_id'],'point':v['parameters']['convergence_point'],'arm':v['parameters']['convergence_arm']} for v in completion],
            'raw_retrieval_seconds':stats([v['elapsed_seconds'] for v in retrieval])},
        'identities':identities,'contracts':contracts,'contract_flag_columns':flag_columns,'groups':groups,'process_cpu':cpu,'app_context':app,'profiles':profiles,'comparisons':comparisons,
        'limits':[
            'Target server bb29b00 is clean; client source identity is not printed, both binaries are stable across this campaign. Source build jobs128 differs from guide8; no compiler command or build log is expanded here.',
            'Turn/spin values are printed in parameters/effective flag contract and validated by target feature checks; raw per-connection observed values and turn-yield counters are not separately expanded in this terminal.',
            'App and record are turn8, not the turn1 candidate. Missing turn1 stage/record profiles prevent attributing turn1 gains to a specific handoff or symbol.',
            'Same server-local replyReady and writeSubmitted partitions are wall time, not pure queue/CPU/network/DMA. writeSubmitted is before exact Rocket batch handoff, not hardware post; no cross-host join and P99 cannot be added.',
            'Client business getrusage, endpoint proc/threads, sampled app and10s perf windows/populations differ. Server CPU/RPC remains uncomputed; self percentages cannot be multiplied by15s business CPU.',
            'Perf tables are fully read and reports show zero lost samples, but Top8/Top4 omits many symbols/TIDs. Unknown addresses and truncated names remain; raw_only callchains are not printed. Flat Children is inclusive, not self or proof of stack ancestry.',
            'TCP client305 and URMA client623 samples only; small symbol differences and tails are not precisely allocated. Sample counts and event-cost percentages have different denominators.',
            'Three controls and one app/record per selected arm do not establish all-load capacity, extreme tails or isolated instrumentation cost. No new PMU, BPF, IRQ or hardware capacity evidence.',
            'Cross-version S/T uses different artifacts and times; endpoint boot-identifier equality is reported separately and does not establish equal background load. Native SGE/private txSafe improvements cannot be isolated by this comparison.',
        ]}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--check',action='store_true');args=p.parse_args()
    data=json.dumps(analyze(),indent=2,ensure_ascii=False,allow_nan=False)+'\n'
    if args.check:require(OUTPUT.read_text()==data,'T evidence differs');print('T terminal evidence reproduced exactly')
    else:OUTPUT.write_text(data);print(OUTPUT.relative_to(ROOT))


if __name__=='__main__':main()
