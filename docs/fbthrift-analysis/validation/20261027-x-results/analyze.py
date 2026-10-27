#!/usr/bin/env python3
"""Recompute X fixed-resource capacity/control/app results and partial read-only V record focus."""
import argparse
from collections import defaultdict
import importlib.util
import hashlib
import json
import subprocess
from pathlib import Path

ROOT=Path(__file__).resolve().parents[4]
SOURCE=ROOT/'tmp_log/20261027/1009-002'
PREVIOUS=ROOT/'docs/fbthrift-analysis/evidence/20261027-w-results.json'
OLD_RECORD=ROOT/'docs/fbthrift-analysis/evidence/20261026-v-results.json'
HELPER=ROOT/'docs/fbthrift-analysis/validation/20261026-t-results/analyze.py'
CLIENT_SOURCE='thrift/benchmark/transport_lab/client.cpp'
SOURCE_COMMIT='a8cb96776672e606f0564ccabae908036647f847'
OUTPUT=ROOT/'docs/fbthrift-analysis/evidence/20261027-x-results.json'
spec=importlib.util.spec_from_file_location('t_evidence_helpers',HELPER)
ht=importlib.util.module_from_spec(spec);spec.loader.exec_module(ht)
s,r,q=ht.s,ht.r,ht.q
require,near,row,stats=q.require,q.near,q.row,q.stats
ROLES=('client','server')
SELECTED={f'capacity-c{c}':'gather8-spin8us-turn1' for c in (16,64,256)}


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


def check_capacity_parameters(p):
    require(p['convergence_point'] in SELECTED and p['inflight']==int(p['convergence_point'].rsplit('c',1)[1]),'capacity inflight label')
    require(all(p[k]==v for k,v in {'connections':4,'payload_bytes':64,'method':'serialize_cpu',
        'tx_slots':1040,'rx_slots':1040,'max_parts':1040,'max_writes':512,'slot_bytes':8192,
        'batch_size':16,'signal_every':16,'callback_batch_writes':0,'transfer_mode':'send'}.items()),'fixed capacity resource/workload budget')
    if p['transport']=='urma':
        require(p['convergence_arm']==SELECTED[p['convergence_point']] and p['send_gather_parts']==8 and
            p['shared_poll_timer']==1 and p['idle_poll_min_ns']==p['idle_poll_max_ns']==10000,
            'URMA capacity policy')
        require(p['estimated_mapped_arena_bytes_per_connection']==14680064 and
            p['estimated_data_arena_bytes_per_connection']==12846080 and
            p['estimated_logical_arena_bytes_per_connection']==12979200,'capacity arena formula')
    else:
        require(p['transport']=='tcp' and p['convergence_arm']=='tcp','TCP capacity label')



def check_focus(focus,old):
    expected={(rid,role) for rid,p in old['profiles'].items() for role in p['roles']}
    require(set(focus)==expected,'old record focus endpoints')
    out=[]
    for key,value in focus.items():
        rid,role=key;previous=old['profiles'][rid];d=previous['roles'][role]
        require(all(value['parameters'][k]==v for k,v in previous['parameters'].items()),'focus changed old workload')
        require(all(value['profile'][k]==v for k,v in previous['profile_options'].items()),'focus changed old profile')
        require(value['raw_bytes']==d['decode']['raw_data']['bytes'] and value['raw_stat_unchanged'],'old raw changed')
        require(value['recorded_self']['metadata']==d['tables']['self']['metadata'] and value['recorded_self']['source']['file_bytes']==d['tables']['self']['file_bytes'],'focus original self evidence')
        require(value['inventory']['recorded_sample_count']==d['decode']['thread_coverage']['sample_count'],'focus original sample count')
        require(value['status']=='partial' and value['decode']['status']=='complete' and value['decode']['returncode']==0,'focus decode state changed')
        require(value['decode']['stderr_bytes']==0 and value['inventory']['matches'] and value['inventory']['observed_samples']==value['inventory']['recorded_sample_count'],'focus inventory')
        require(value['decode']['capability_probe']['status']=='supported' and not value['decode']['capability_probe']['dsoff_advertised'],'focus field capability')
        require(len(value['events'])==1 and value['events'][0]['samples']==value['inventory']['observed_samples'],'focus event population')
        event=value['events'][0]
        require(not event['complete_event_period_denominator'] and event['invalid_samples']>0 and event['resolved_leaf_samples']==0,'partial focus falsely complete')
        require(all(x['percent_of_complete_event_period'] is None for x in event['unknown_addresses']+event['direct_callers']),'partial address/caller percent')
        recorded=old['groups']['perf-record/multi/'+value['parameters']['convergence_arm']]['runs'][0]
        out.append({'source_line':value['source_line'],'old_run_id':rid,'role':role,'raw_focus':value,
            'old_identity':old['identities'][recorded['identities'][role]],
            'recorded_self_totals':d['self_totals'],
            'scope':'Read-only supplemental decode of Vfa3152 record: inventory matches, but invalid samples/depth clipping and missing offsets prevent a complete caller denominator. No current X record; original flat self remains separate.'})
    return out



def analyze(source=SOURCE,previous=PREVIOUS):
    old=json.loads(Path(previous).read_text())
    prepared,ends,gate,identities,contracts,flag_columns={},{},{},{},{},{}
    pages,details,systems,sections=defaultdict(list),defaultdict(list),{},{}
    plans,summaries,completion,retrieval,focus=[],{},[],[],{}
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
            phase=v['phase'];require(phase in ('capacity','app') and phase not in prepared,'unexpected new phase')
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
        elif event=='profile_focus':
            key=(v['run_id'],v['role']);require(key not in focus,'duplicate focus endpoint')
            focus[key]={'source_line':n,**v}
    require({k:v['runs'] for k,v in gate.items()}=={'v2-functional':22,'v3-functional':7,'v2-functional-send-large':2},'standard function count')
    require([p['process_pair_runs'] for p in plans]==[6,18,2] and set(ends)=={'capacity','app'},'new execution count')
    require([prepared[k]['runs'] for k in ('capacity','app')]==[24,2],'prepared count')
    require(all(v['binary_requirements']==prepared['capacity']['binary_requirements'] for v in prepared.values()),'prepared binary changed')
    require(len(details['capacity'])==18 and len(details['app'])==2 and len(systems)==24,'detail populations')
    require([p['printed_runs'] for p in pages['capacity/metrics']]==[15,3] and pages['capacity/metrics'][-1]['complete'],'metric pagination incomplete')
    require([p['next_offset'] for p in pages['control-cpu/system']]==[5,None],'CPU pagination incomplete')
    require(set(sections)=={'app','app-threads','app-cpu'},'supplement sections')
    same_boot={role:next(v for v in identities.values() if v['role']==role)['boot_id']==
        next(v for v in old['identities'].values() if v['role']==role)['boot_id'] for role in ROLES}
    server=next(v for v in identities.values() if v['role']=='server')
    require(len(server['repositories'])==1 and not server['repositories'][0]['dirty'] and
        server['repositories'][0]['head']=='a8cb96776672e606f0564ccabae908036647f847','new source identity changed')
    by_id={d['run_id']:d for ds in details.values() for d in ds};require(len(by_id)==20,'duplicate detailed run')
    require(len(completion)==18 and len(retrieval)==36 and {v['run_id'] for v in completion}=={d['run_id'] for d in details['capacity']},'runner repetition')
    require([(v['parameters']['convergence_point'],v['parameters']['convergence_arm']) for v in completion[:18]]==
        [(p,a) for _ in range(3) for p in SELECTED for a in ('tcp',SELECTED[p])],'interleaved execution order')
    for v in completion:require(v['parameters']==by_id[v['run_id']]['parameters'],'runner parameters differ')
    groups={}
    for phase,ds in details.items():
        for d in ds:
            p=d['parameters'];key='/'.join((phase,p['convergence_point'],p['convergence_arm']));groups.setdefault(key,{'runs':[]})['runs'].append(d)
            check_capacity_parameters(p)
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
                    mem['arena_mapped_bytes']==14680064 and mem['connection_summary_records']==p['connections'],'actual arena changed')
            require(d['measurement_profile']['layer']==('baseline' if phase=='capacity' else phase),'measurement layer')
    for key,g in groups.items():
        require(sorted(v['repeat_index'] for v in g['runs'])==([0,1,2] if key.startswith('capacity/') else [0]),'repeat population')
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
        if not key.startswith('capacity/'):continue
        g['process_summary']={role:{field:stats([cpu[d['run_id']]['roles'][role]['process_lifetime'][field] for d in g['runs']]) for field in
            ('elapsed_seconds','average_cpu_cores','rss_peak_sampled_bytes','minor_faults','major_faults')} for role in ROLES}
        g['process_summary']['client']['approximate_business_average_cpu_cores']=stats([cpu[d['run_id']]['roles']['client']['approximate_business_average_cpu_cores'] for d in g['runs']])
    old_focus=check_focus(focus,json.loads(OLD_RECORD.read_text()))
    comparisons={}
    for point,arm in SELECTED.items():
        ga,gb=[groups['capacity/'+point+'/'+x] for x in ('tcp',arm)]
        comparisons[point+'/tcp_to_'+arm]=r.metric_comparison(ga['summary'],gb['summary'],
            'same executable,3interleaved repeats; range is not a confidence interval')
        comparisons[point+'/tcp_to_'+arm]['paired_by_repeat']=[{'repeat_index':x['repeat_index'],
            'before_run':x['run_id'],'after_run':y['run_id'],'change_percent':{k:(q.metrics(y)[k]/q.metrics(x)[k]-1)*100 for k in q.metrics(x)}}
            for x,y in zip(sorted(ga['runs'],key=lambda d:d['repeat_index']),sorted(gb['runs'],key=lambda d:d['repeat_index']))]
    for arm in ('tcp','gather8-spin8us-turn1'):
        for c0,c1 in ((16,64),(64,256)):
            comparisons[f'capacity_scaling/{arm}/{c0}_to_{c1}']=r.metric_comparison(
                groups[f'capacity/capacity-c{c0}/{arm}']['summary'],groups[f'capacity/capacity-c{c1}/{arm}']['summary'],
                'Same artifact, fixed K4/thread/placement/resource budget; only inflight changes; three interleaved repeats; not isolated hardware capacity')
        comparisons['cross_version/c64/'+arm]=r.metric_comparison(old['groups']['selected-turn/multi/'+arm]['summary'],groups['capacity/capacity-c64/'+arm]['summary'],
            'W762d7e1c versus Xa8cb9677; artifact/time and fixed URMA resource budget changed (4MiB to14MiB per connection). No isolated RX atomic-guard attribution')
    for arm in ('tcp',SELECTED['capacity-c64']):
        g=groups['app/capacity-c64/'+arm];d=g['runs'][0]
        control=groups['capacity/capacity-c64/'+arm]['runs'][0]
        require(control['parameters']==d['parameters'] and control['contract']==d['contract'],'control/app workload contract')
        require(control['identities']==d['identities'],'control/app artifact identity')
        comparisons['app_perturbation/'+arm]=r.metric_comparison(groups['capacity/capacity-c64/'+arm]['summary'],g['summary'],
            'same executable,3control versus1later app; not paired instrumentation-overhead measurement')
        sv=d['application_stages']['server_local'];sample=d['application_stages']['client'][0]['stages']['start_to_complete']['mean_ns']/1000
        process,write=sv['process_split']['stages'],sv['write_split']['stages']
        g['population_notes']={'retained_RTT_mean_us':sample,'full_cohort_mean_us':d['rpc']['mean_us'],
            'sample_mean_change_percent':(sample/d['rpc']['mean_us']-1)*100,
            'client_sampling':sampling_policy(d),
            'server_handoff_fraction_of_process':process['reply_ready_to_process_end']['sum_ns']/process['process_begin_to_process_end']['sum_ns'],
            'server_before_submit_fraction_of_write':write['write_begin_to_write_submitted']['sum_ns']/write['write_begin_to_write_end']['sum_ns'],
            'scope':'same server samples permit local partition; no cross-host join or RTT subtraction'}
        names=('read_end_to_process_begin','process_begin_to_reply_ready','reply_ready_to_process_end',
            'process_end_to_write_begin','write_begin_to_write_submitted','write_submitted_to_write_end')
        all_stages={**sv['stages'],**process,**write}
        six={name:all_stages[name]['mean_ns']/1000 for name in names}
        require(near(sum(six.values()),sv['stages']['read_end_to_write_end']['mean_ns']/1000),'six-stage mean partition')
        g['server_six_stage_mean_us']={'ordered_names':list(names),'values':six,'sum':sum(six.values()),
            'count':sv['valid_ordered_samples'],'scope':'Same ordered server samples; elapsed time, not CPU; no cross-host join'}
        before=old['groups']['app/multi/'+arm]['runs'][0]['application_stages']['server_local']
        stages=lambda value:{**value['stages'],**value['process_split']['stages'],**value['write_split']['stages']}
        comparisons['app_cross_version/'+arm]={'scope':'W762d7e1c versus Xa8cb9677, same turn1/hash but resource budget/artifact/time differ; one app run each, no isolated optimization effect.',
            'stages':{key:{'before_count':h['count'],'after_count':stages(sv)[key]['count'],'before_mean_us':h['mean_ns']/1000,
                'after_mean_us':stages(sv)[key]['mean_ns']/1000,'change_percent':(stages(sv)[key]['mean_ns']/h['mean_ns']-1)*100}
                for key,h in stages(before).items()}}
    return {'schema_version':1,'date':'2026-10-27','sources':[q.fingerprint(p) for p in (source,previous,OLD_RECORD,HELPER,ht.HELPER,s.HELPER,r.HELPER)],
        'sampling_source':sampling_source_evidence(),
        'scope':'X57 new pairs:31standard,6capacity-functional,18control,2C64app; four old V record endpoints redecoded with partial stack/address coverage. Saved terminal only; no target workload.',
        'checks':{'new_standard_functional_pairs':31,'new_candidate_functional_pairs':6,'new_control_pairs':18,'new_app_pairs':2,
            'new_record_pairs':0,'new_process_pairs':57,'old_focus_endpoints':4,'old_focus_decode_completed_endpoints':4,'old_focus_partial_endpoints':4,
            'old_record_samples_preserved':29294,'old_focus_observed_samples':sum(f['raw_focus']['inventory']['observed_samples'] for f in old_focus),'new_record_samples':0,
            'control_CPU_endpoints':36,'app_CPU_endpoints':4,'same_endpoint_boot_ids_as_W':same_boot,
            'cross_host_business_window_alignment_verified':False,'server_local_same_request_partition':'validated',
            'clock_scope':'Server steady-clock stages are local; server proc CPU cannot be normalized to a client-host window without clock alignment.',
            'performance_acceptance':'not_established'},
        'execution':{'standard_gate':gate,'prepared':prepared,'plans':plans,'ends':ends,'print_pages':dict(pages),'supplement_sections':sections,
            'runner_order':[{'source_line':v['source_line'],'run_id':v['run_id'],'point':v['parameters']['convergence_point'],'arm':v['parameters']['convergence_arm']} for v in completion],
            'runner_order_scope':'Only18control runner completion rows printed; two app completions validated by plan/status/detail records, not extra runs',
            'raw_retrieval_seconds':stats([v['elapsed_seconds'] for v in retrieval])},
        'identities':identities,'contracts':contracts,'contract_flag_columns':flag_columns,'groups':groups,'process_cpu':cpu,'app_context':app,
        'old_record_focus':old_focus,'comparisons':comparisons,
        'limits':[
            'Clean servera8cb9677 and stable endpoint SHA across control/app; client checkout absent. Same boot IDs do not prove equal background load.',
            'Old Vfa3152 focus perf completed quickly and all29294sample headers match; all four events remain partial due to invalid samples/depth clipping. Missing dsoff means no verified address intervals.',
            'Original flat self remains distinct. Partial caller periods are not complete event percentages, current X CPU costs, or evidence of current patch benefit.',
            'Three64B concurrency levels with K4 do not establish device peak, tail guarantees, connection scale, or large READ/WRITE acceptance.',
            'Server six stages use same ordered local samples; writeSubmitted is Rocket-to-AsyncTransport handoff, not SDKpost/DMA. No cross-host join; never add P99.',
            'Hash sampling cap/drop checks pass; raw per-connection IDs are absent. Processor/executor/EventBase populations are independent.',
            'Transport lifetime counters include warmup/drain; proc/thread lifetimes differ from business getrusage. Server business CPU/RPC remains unavailable.',
            'W-to-X also increases URMA registered arena4MiB to14MiB per connection; C64 cross-version deltas cannot isolate the RX-release atomic guard.',
        ]}

def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--check',action='store_true');args=parser.parse_args()
    data=json.dumps(analyze(),indent=2,ensure_ascii=False,allow_nan=False)+'\n'
    if args.check:require(OUTPUT.read_text()==data,'X evidence differs');print('X terminal evidence reproduced exactly')
    else:OUTPUT.write_text(data);print(OUTPUT.relative_to(ROOT))


if __name__=='__main__':main()
