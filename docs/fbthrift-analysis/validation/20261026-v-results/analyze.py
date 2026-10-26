#!/usr/bin/env python3
"""Recompute V owner-cost controls, app stages and current 499Hz record evidence."""
import argparse
from collections import defaultdict
import importlib.util
import hashlib
import json
import subprocess
from pathlib import Path

ROOT=Path(__file__).resolve().parents[4]
SOURCE=ROOT/'tmp_log/20261026/2230-015'
PREVIOUS=ROOT/'docs/fbthrift-analysis/evidence/20261026-u-results.json'
HELPER=ROOT/'docs/fbthrift-analysis/validation/20261026-t-results/analyze.py'
CLIENT_SOURCE='thrift/benchmark/transport_lab/client.cpp'
SOURCE_COMMIT='fa3152d8088c3debef20407d54a37ff15da01266'
OUTPUT=ROOT/'docs/fbthrift-analysis/evidence/20261026-v-results.json'
spec=importlib.util.spec_from_file_location('t_evidence_helpers',HELPER)
ht=importlib.util.module_from_spec(spec);spec.loader.exec_module(ht)
s,r,q=ht.s,ht.r,ht.q
require,near,row,stats=q.require,q.near,q.row,q.stats
ROLES=('client','server')
SELECTED={'small':'gather8-turn1','multi':'gather8-spin8us-turn1'}


def sampling_source_evidence():
    files=[]
    for name in (CLIENT_SOURCE,'thrift/benchmark/transport_lab/RequestSampling.h'):
        result=subprocess.run(['git','show',SOURCE_COMMIT+':'+name],cwd=ROOT,capture_output=True,check=True)
        source=result.stdout.decode()
        patterns=('++sequence_','FLAGS_sample_every != 0','sampleRequestSequence','clients_[nextConnection_++ % clients_.size()]','splitmix64','kRequestSamplePolicy')
        files.append({'path':name,'bytes':len(result.stdout),'sha256':hashlib.sha256(result.stdout).hexdigest(),
            'lines':[{'line':n,'text':line.strip()} for n,line in enumerate(source.splitlines(),1) if any(p in line for p in patterns)]})
    return {'commit':SOURCE_COMMIT,'files':files,
        'scope':'Fixed measured server-source revision; client checkout not independently printed. Runtime sample_policy verifies hash sampling enabled, but raw per-connection sample IDs are not printed.'}


def sampling_policy(detail):
    client=detail['application_stages']['client'][0]
    policy=client['sample_policy']
    require(policy['status']=='valid' and policy['name']=='splitmix64_threshold_v1' and policy['sample_every']==1000,'sampling policy')
    require(policy['enabled'] and policy['samples_dropped']==0 and policy['selected_in_cohort']==policy['retained']==client['counts']['retained_samples'],'sampling population')
    return {'observed':policy,'retained_fraction':policy['retained']/detail['rpc']['success'],
        'connection_coverage':'not_printed; hash selection removes the fixed modulo resonance, counts alone cannot prove per-connection representation'}



def check_profiles(profiles,by_id):
    for rid,p in profiles.items():
        require(rid in by_id and set(p['roles'])==set(ROLES),'profile workload population')
        require(all(by_id[rid]['parameters'][k]==v for k,v in p['parameters'].items()),'profile workload contract')
        require(p['profile_options']==dict(mode='perf-record',frequency=499,call_graph='dwarf,8192',duration_seconds=10,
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



def check_self_totals(profiles):
    for p in profiles.values():
        for d in p['roles'].values():
            totals=d['self_totals'];table=d['tables']['self']
            require(totals['status']=='observed_rows' and totals['source_complete'] and totals['event_name']==table['metadata']['event'],
                'self totals incomplete or denominator mismatch')
            require(totals['rows_read']==table['rows_read'] and totals['samples_column_sum']==d['decode']['thread_coverage']['sample_count'],
                'self totals row/sample population')
            require(near(totals['reported_self_percent_sum'],d['summary']['rounded_self_event_percent_sum']),'self totals TID sum mismatch')
            require(totals['omitted_dsos']==0 and totals['omitted_dso_self_percent']==0 and totals['ungrouped_truncated_dso']['rows']==0,
                'DSO summary omitted')
            require(near(sum(x['self_percent'] for x in totals['dsos']),totals['reported_self_percent_sum']) and
                sum(x['samples_column_sum'] for x in totals['dsos'])==totals['samples_column_sum'] and
                sum(x['rows'] for x in totals['dsos'])==totals['rows_read'],'DSO partition sum')
            require(totals['unresolved_addresses']['rows']==table['unresolved_address_rows'] and
                near(totals['unresolved_addresses']['self_percent'],sum(x['unresolved_address_self_percent'] for x in totals['dsos'])),
                'unresolved address total')
            require(totals['unknown_symbols']['rows']==table['unknown_symbol_rows'],'unknown symbol total')
            union=totals['symbol_union'];groups=totals['symbol_groups']
            require(len(groups)==12 and len({x['contains'] for x in groups})==12,'symbol-group population')
            require(max(x['self_percent'] for x in groups)<=union['self_percent']+1e-9 and
                union['self_percent']<=sum(x['self_percent'] for x in groups)+1e-9,
                'substring union overlap bound')
            totals['SDK_DSO_self_percent']=sum(x['self_percent'] for x in totals['dsos'] if x['dso'].startswith('liburma'))
            totals['SDK_DSO_scope']='Own self weight of listed SDK DSOs; excludes inline/caller/kernel cost in other DSOs and is not total SDK cost or business-window CPU/RPC'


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
            phase=v['phase'];require(phase in ('selected-turn','app','perf-record') and phase not in prepared,'unexpected new phase')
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
            for role,trans in d['transport_lifetime'].items():
                trans['rx_yield']=r.checked_yield(v['transport'][role]['rx_yield'],d['parameters'])
                b=trans['batching'];c=trans['lifetime_counters']
                trans['ratios'].update(parts_per_gathered_WR=b['gathered_send_parts']/b['gathered_send_wrs'] if b['gathered_send_wrs'] else None,
                    bytes_per_gathered_WR=b['gathered_send_bytes']/b['gathered_send_wrs'] if b['gathered_send_wrs'] else None,
                    send_WR_per_CQE=c['send_wrs']/c['send_cqes'])
                trans['distributions']={k:v['transport'][role]['batching'][k] for k in
                    ('histogram_upper_bounds','write_parts_histogram','accepted_post_wrs_histogram','send_gather_parts')}
                require(all(c[k]==0 for k in ('copied_tx_bytes','copied_rx_bytes','pool_misses','remote_credit_stalls',
                    'uncertain_posts','protocol_errors','write_errors')),'transport anomaly')
            if phase=='app':d['application_stages']=ht.checked_app(v['application_stages'])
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
            ht.add_profile(profiles,n,v)
        elif event=='perf_self_totals':
            profiles[v['run_id']]['roles'][v['role']]['self_totals']={'source_line':n,**{k:x for k,x in v.items() if k not in ('event','run_id','role')}}
        elif event=='profile_scope':
            require(v['top']==8 and v['thread_limit']==4 and v['limit']==1 and v['symbol_chars']==160,'record selection')
        elif event=='profile_end':
            require(v['status']=='page_complete' and v['read_errors']==0 and v['partial_run_offset'] is None,'profile print incomplete')
            pages['perf-record/profiles'].append({'source_line':n,**v})
    require({k:v['runs'] for k,v in gate.items()}=={'v2-functional':22,'v3-functional':7,'v2-functional-send-large':2},'standard function count')
    require([p['process_pair_runs'] for p in plans]==[4,12,2,2] and set(ends)=={'selected-turn','app','perf-record'},'new execution count')
    require([prepared[k]['runs'] for k in ('selected-turn','app','perf-record')]==[16,2,2],'prepared count')
    require(all(v['binary_requirements']==prepared['selected-turn']['binary_requirements'] for v in prepared.values()),'prepared binary changed')
    require(len(details['selected-turn'])==12 and len(details['app'])==2 and len(details['perf-record'])==2 and len(systems)==18,'detail populations')
    require([p['printed_runs'] for p in pages['selected-turn/metrics']]==[12] and pages['selected-turn/metrics'][-1]['complete'],'metric pagination incomplete')
    require([p['next_offset'] for p in pages['control-cpu/system']]==[None],'CPU pagination incomplete')
    require([p['next_offset'] for p in pages['perf-record/profiles']]==[1,None],'record pagination incomplete')
    require(set(sections)=={'app','app-threads','app-cpu'},'supplement sections')
    same_boot={role:next(v for v in identities.values() if v['role']==role)['boot_id']==
        next(v for v in old['identities'].values() if v['role']==role)['boot_id'] for role in ROLES}
    server=next(v for v in identities.values() if v['role']=='server')
    require(len(server['repositories'])==1 and not server['repositories'][0]['dirty'] and
        server['repositories'][0]['head']=='fa3152d8088c3debef20407d54a37ff15da01266','new source identity changed')
    by_id={d['run_id']:d for ds in details.values() for d in ds};require(len(by_id)==16,'duplicate detailed run')
    require(len(completion)==12 and len(retrieval)==24 and {v['run_id'] for v in completion}=={v['run_id'] for v in details['selected-turn']},'runner repetition')
    require([(v['parameters']['convergence_point'],v['parameters']['convergence_arm']) for v in completion]==
        [(p,a) for _ in range(3) for p in SELECTED for a in ('tcp',SELECTED[p])],'interleaved execution order')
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
            require(d['measurement_profile']['layer']==('baseline' if phase=='selected-turn' else phase),'measurement layer')
    for key,g in groups.items():
        require(sorted(v['repeat_index'] for v in g['runs'])==([0,1,2] if key.startswith('selected-turn/') else [0]),'repeat population')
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
    require(len(cpu)==14 and len(app)==2,'CPU/app population')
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
        if not key.startswith('selected-turn/'):continue
        g['process_summary']={role:{field:stats([cpu[d['run_id']]['roles'][role]['process_lifetime'][field] for d in g['runs']]) for field in
            ('elapsed_seconds','average_cpu_cores','rss_peak_sampled_bytes','minor_faults','major_faults')} for role in ROLES}
        g['process_summary']['client']['approximate_business_average_cpu_cores']=stats([cpu[d['run_id']]['roles']['client']['approximate_business_average_cpu_cores'] for d in g['runs']])
    check_profiles(profiles,by_id)
    check_self_totals(profiles)
    comparisons={}
    for point,arm in SELECTED.items():
        ga,gb=[groups['selected-turn/'+point+'/'+x] for x in ('tcp',arm)]
        comparisons[point+'/tcp_to_'+arm]=r.metric_comparison(ga['summary'],gb['summary'],
            'same executable,3interleaved repeats; range is not a confidence interval')
        comparisons[point+'/tcp_to_'+arm]['paired_by_repeat']=[{'repeat_index':x['repeat_index'],
            'before_run':x['run_id'],'after_run':y['run_id'],'change_percent':{k:(q.metrics(y)[k]/q.metrics(x)[k]-1)*100 for k in q.metrics(x)}}
            for x,y in zip(sorted(ga['runs'],key=lambda d:d['repeat_index']),sorted(gb['runs'],key=lambda d:d['repeat_index']))]
        for a in ('tcp',arm):
            before=old['groups']['selected-turn/'+point+'/'+a];after=groups['selected-turn/'+point+'/'+a]
            require(before['runs'][0]['parameters']==after['runs'][0]['parameters'],'cross-version parameters differ')
            old_contract=old['contracts'][before['runs'][0]['contract']];new_contract=contracts[after['runs'][0]['contract']]
            for role in ROLES:
                require(old_contract[role]['placement']==new_contract[role]['placement'],'cross-version placement differs')
                require(row(old['contract_flag_columns'][before['runs'][0]['contract']],old_contract[role]['flags'])==
                    row(flag_columns[after['runs'][0]['contract']],new_contract[role]['flags']),'cross-version flags differ')
            comparisons['cross_version/'+point+'/'+a]=r.metric_comparison(before['summary'],after['summary'],
                'U271e498 versus Vfa3152d8, same turn1/spin control contract but different artifact/time; no isolated RX ordering or clock-reuse attribution')
    for arm in ('tcp',SELECTED['multi']):
        g=groups['app/multi/'+arm];d=g['runs'][0]
        control=groups['selected-turn/multi/'+arm]['runs'][0]
        record=groups['perf-record/multi/'+arm]['runs'][0]
        require(control['parameters']==d['parameters']==record['parameters'] and control['contract']==d['contract']==record['contract'],'control/app/record workload contract')
        require(control['identities']==d['identities']==record['identities'],'control/app/record artifact identity')
        comparisons['record_perturbation/'+arm]=r.metric_comparison(groups['selected-turn/multi/'+arm]['summary'],groups['perf-record/multi/'+arm]['summary'],
            'same executable and workload contract,3controls versus1later499Hz record; separate windows, trend only not causal profiler overhead')
        comparisons['app_perturbation/'+arm]=r.metric_comparison(groups['selected-turn/multi/'+arm]['summary'],g['summary'],
            'same executable,3control versus1later app; not paired instrumentation-overhead measurement')
        sv=d['application_stages']['server_local'];sample=d['application_stages']['client'][0]['stages']['start_to_complete']['mean_ns']/1000
        process,write=sv['process_split']['stages'],sv['write_split']['stages']
        g['population_notes']={'retained_RTT_mean_us':sample,'full_cohort_mean_us':d['rpc']['mean_us'],
            'sample_mean_change_percent':(sample/d['rpc']['mean_us']-1)*100,
            'client_sampling':sampling_policy(d),
            'server_handoff_fraction_of_process':process['reply_ready_to_process_end']['sum_ns']/process['process_begin_to_process_end']['sum_ns'],
            'server_before_submit_fraction_of_write':write['write_begin_to_write_submitted']['sum_ns']/write['write_begin_to_write_end']['sum_ns'],
            'scope':'same server samples permit local partition; no cross-host join or RTT subtraction'}
        before=old['groups']['app/multi/'+arm]['runs'][0]['application_stages']['server_local']
        stages=lambda value:{**value['stages'],**value['process_split']['stages'],**value['write_split']['stages']}
        comparisons['app_cross_version/'+arm]={'scope':'U271e498 versus Vfa3152d8, same turn1 for URMA. Artifact/time and client sampling changed; one app run each, no isolated optimization effect.',
            'stages':{key:{'before_count':h['count'],'after_count':stages(sv)[key]['count'],'before_mean_us':h['mean_ns']/1000,
                'after_mean_us':stages(sv)[key]['mean_ns']/1000,'change_percent':(stages(sv)[key]['mean_ns']/h['mean_ns']-1)*100}
                for key,h in stages(before).items()}}
    return {'schema_version':1,'date':'2026-10-26','sources':[q.fingerprint(p) for p in (source,previous,HELPER,ht.HELPER,s.HELPER,r.HELPER)],
        'sampling_source':sampling_source_evidence(),
        'scope':'V51 new pairs with same artifact control/app/current-turn1 record. Read-only saved-terminal analysis; no target workload executed.',
        'checks':{'new_standard_functional_pairs':31,'new_candidate_functional_pairs':4,'new_control_pairs':12,'new_app_pairs':2,
            'new_record_pairs':2,'new_process_pairs':51,'record_endpoint_samples':sum(d['decode']['thread_coverage']['sample_count'] for profile in profiles.values() for d in profile['roles'].values()),
            'control_CPU_endpoints':24,'app_CPU_endpoints':4,'same_endpoint_boot_ids_as_U':same_boot,
            'cross_host_business_window_alignment_verified':False,'server_local_same_request_partition':'validated',
            'clock_scope':'Server steady-clock request stages are local; server proc CPU cannot be normalized to a client-host window without cross-host alignment.',
            'performance_acceptance':'not_established'},
        'execution':{'standard_gate':gate,'prepared':prepared,'plans':plans,'ends':ends,'print_pages':dict(pages),'supplement_sections':sections,
            'runner_order':[{'source_line':v['source_line'],'run_id':v['run_id'],'point':v['parameters']['convergence_point'],'arm':v['parameters']['convergence_arm']} for v in completion],
            'raw_retrieval_seconds':stats([v['elapsed_seconds'] for v in retrieval])},
        'identities':identities,'contracts':contracts,'contract_flag_columns':flag_columns,'groups':groups,'process_cpu':cpu,'app_context':app,
        'profiles':profiles,'comparisons':comparisons,
        'limits':[
            'Clean server fa3152d808 and stable endpoint SHA across control/app/record; client source checkout absent. Same boot IDs do not establish equal background load.',
            'Current record uses same artifact and turn1 contract, but separate 10s499Hz lifetime; control/app15s business windows differ. Do not multiply record weights by control CPU/RPC.',
            'All self rows and DSO summaries read completely, rounded event denominator preserved; symbol quality not assessed, raw callchains not printed. Unknown addresses remain unnamed.',
            'Top8 symbols for4threads; detailed omitted rows remain available on target. Children inclusive weights are not added or called exclusive cost.',
            'Three controls and one app/record per condition do not establish all-load capacity, extreme tails or causal attribution of combined patches.',
            'Server six local stages share valid samples; writeSubmitted is before Rocket-to-AsyncTransport handoff, not SDKpost/DMA. No cross-host join; P99 cannot be added.',
            'Client issue-time hash policy observed and no cap/drop. Raw per-connection samples not printed; representative coverage not independently proven.',
            'Client callback/channel intervals do not isolate device/network time. Processor/executor/EventBase populations are independent.',
            'Transport lifetime counters include warmup/drain; endpoint proc/threads and client business getrusage have different bounds. Server business CPU/RPC remains uncomputed.',
            'No new PMU/BPF/IRQ/hardware capacity evidence; small64B points do not validate large READ/WRITE or scales.',
        ]}

def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--check',action='store_true');args=parser.parse_args()
    data=json.dumps(analyze(),indent=2,ensure_ascii=False,allow_nan=False)+'\n'
    if args.check:require(OUTPUT.read_text()==data,'V evidence differs');print('V terminal evidence reproduced exactly')
    else:OUTPUT.write_text(data);print(OUTPUT.relative_to(ROOT))


if __name__=='__main__':main()
