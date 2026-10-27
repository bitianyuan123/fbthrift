#!/usr/bin/env python3
"""Recompute Y same-artifact CPU/EVB controls, C256 app and current record evidence."""
import argparse
from collections import defaultdict
import importlib.util
import hashlib
import json
import subprocess
from pathlib import Path

ROOT=Path(__file__).resolve().parents[4]
SOURCE=ROOT/'tmp_log/20261027/1055-003'
PREVIOUS=ROOT/'docs/fbthrift-analysis/evidence/20261027-x-results.json'
PROFILE_HELPER=ROOT/'docs/fbthrift-analysis/validation/20261026-v-results/analyze.py'
CHECKOUT_COMMIT='9f041b9ec4f4df728cb4c1dc7152e05fe67bc94f'
HELPER=ROOT/'docs/fbthrift-analysis/validation/20261026-t-results/analyze.py'
CLIENT_SOURCE='thrift/benchmark/transport_lab/client.cpp'
SOURCE_COMMIT='a8cb96776672e606f0564ccabae908036647f847'
OUTPUT=ROOT/'docs/fbthrift-analysis/evidence/20261027-y-results.json'
spec=importlib.util.spec_from_file_location('t_evidence_helpers',HELPER)
ht=importlib.util.module_from_spec(spec);spec.loader.exec_module(ht)
s,r,q=ht.s,ht.r,ht.q
require,near,row,stats=q.require,q.near,q.row,q.stats
spec_profile=importlib.util.spec_from_file_location('v_profile_helpers',PROFILE_HELPER)
hv=importlib.util.module_from_spec(spec_profile);spec_profile.loader.exec_module(hv)
ROLES=('client','server')
SELECTED={f'capacity-c{c}':'gather8-spin8us-turn1' for c in (64,256)}
CPU_ARMS=('tcp','gather8-spin8us-turn1')


def sampling_source_evidence():
    files=[]
    for name in (CLIENT_SOURCE,'thrift/benchmark/transport_lab/RequestSampling.h'):
        result=subprocess.run(['git','show',SOURCE_COMMIT+':'+name],cwd=ROOT,capture_output=True,check=True)
        source=result.stdout.decode()
        patterns=('++sequence_','FLAGS_sample_every != 0','sampleRequestSequence','clients_[nextConnection_++ % clients_.size()]','splitmix64','kRequestSamplePolicy')
        files.append({'path':name,'bytes':len(result.stdout),'sha256':hashlib.sha256(result.stdout).hexdigest(),
            'lines':[{'line':n,'text':line.strip()} for n,line in enumerate(source.splitlines(),1) if any(p in line for p in patterns)]})
    return {'commit':SOURCE_COMMIT,'files':files,
        'scope':'Binary source is inherited from X via identical endpoint SHA; checkout updated only tools. Client checkout not independently printed. Runtime sample_policy verifies hash sampling enabled, but raw per-connection sample IDs are not printed.'}


def sampling_policy(detail):
    client=detail['application_stages']['client'][0]
    policy=client['sample_policy']
    require(policy['status']=='valid' and policy['name']=='splitmix64_threshold_v1' and policy['sample_every']==1000,'sampling policy')
    require(policy['enabled'] and policy['samples_dropped']==0 and policy['selected_in_cohort']==policy['retained']==client['counts']['retained_samples'],'sampling population')
    return {'observed':policy,'retained_fraction':policy['retained']/detail['rpc']['success'],
        'connection_coverage':'not_printed; hash selection removes the fixed modulo resonance, counts alone cannot prove per-connection representation'}


def check_capacity_parameters(p):
    p=dict(p)
    is_evb=p['convergence_arm'].endswith('-evb')
    require(p['method']==('serialize_evb' if is_evb else 'serialize_cpu'),'method/arm dispatch label')
    if is_evb:p['convergence_arm']=p['convergence_arm'][:-4]
    p['method']='serialize_cpu'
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



def analyze(source=SOURCE,previous=PREVIOUS):
    old=json.loads(Path(previous).read_text())
    prepared,ends,gate,identities,contracts,flag_columns={},{},{},{},{},{}
    pages,details,systems,sections=defaultdict(list),defaultdict(list),{},{}
    plans,summaries,completion,retrieval,profiles,elf_saved=[],{},[],[],{},{}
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
            phase=v['phase'];require(phase in ('app','perf-record','reply-dispatch') and phase not in prepared,'unexpected new phase')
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
        elif event=='x_elf_saved':
            require(v['role'] not in elf_saved,'duplicate ELF snapshot');elf_saved[v['role']]={'source_line':n,**v}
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
    require(not gate and not completion and not retrieval,'unexpected gate/runner output')
    require([p['process_pair_runs'] for p in plans]==[2,2,4,12] and set(ends)=={'app','perf-record','reply-dispatch'},'new execution count')
    require([prepared[k]['runs'] for k in ('app','perf-record','reply-dispatch')]==[2,2,16],'prepared count')
    reference_requirements=old['execution']['prepared']['capacity']['binary_requirements']
    require(all(v['binary_requirements']==reference_requirements for v in prepared.values()),'artifact differs from X')
    require({k:len(ds) for k,ds in details.items()}=={'app':2,'perf-record':2,'reply-dispatch':12} and len(systems)==18,'detail populations')
    require([p['printed_runs'] for p in pages['reply-dispatch/metrics']]==[12] and pages['reply-dispatch/metrics'][-1]['complete'],'metric pagination incomplete')
    require([p['next_offset'] for p in pages['control-cpu/system']]==[None],'CPU pagination incomplete')
    require([p['next_offset'] for p in pages['perf-record/profiles']]==[1,None],'profile pagination incomplete')
    require(set(sections)=={'app','app-threads','app-cpu'},'supplement sections')
    same_boot={role:next(v for v in identities.values() if v['role']==role)['boot_id']==
        next(v for v in old['identities'].values() if v['role']==role)['boot_id'] for role in ROLES}
    server=next(v for v in identities.values() if v['role']=='server')
    require(len(server['repositories'])==1 and not server['repositories'][0]['dirty'] and
        server['repositories'][0]['head']==CHECKOUT_COMMIT,'captured tool checkout identity changed')
    require(set(elf_saved)==set(ROLES),'ELF snapshot inventory')
    for role,value in elf_saved.items():
        require(value['sha256'] in reference_requirements[role].values(),'ELF snapshot SHA differs from executable')
    by_id={d['run_id']:d for ds in details.values() for d in ds};require(len(by_id)==16,'duplicate detailed run')
    order=sorted(details['reply-dispatch'],key=lambda d:int(d['run_id'].split('-')[0]))
    require([(d['repeat_index'],d['parameters']['convergence_arm'],d['parameters']['method']) for d in order]==
        [(repeat,arm+suffix,method) for repeat in range(3) for suffix,method in (('','serialize_cpu'),('-evb','serialize_evb')) for arm in CPU_ARMS],
        'captured ordinal/repeat dispatch order')
    groups={}
    for phase,ds in details.items():
        for d in ds:
            p=d['parameters'];key='/'.join((phase,p['convergence_point'],p['convergence_arm']));groups.setdefault(key,{'runs':[]})['runs'].append(d)
            check_capacity_parameters(p)
            c=contracts[d['contract']];require(c['timing']==dict(warmup_ms=2000,duration_ms=15000,drain_ms=5000),'timing contract')
            require(p['yield_after_rx']==0 and p['poll_turn_ns']==25000 and p['min_spin_ns']==8000,'nonexperimental budget changed')
            require(p['polls_per_turn']==(1 if p['convergence_arm'].removesuffix('-evb').endswith('-turn1') else 8),'turn arm mislabeled')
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
            require(d['measurement_profile']['layer']==('baseline' if phase=='reply-dispatch' else phase),'measurement layer')
    for key,g in groups.items():
        require(sorted(v['repeat_index'] for v in g['runs'])==([0,1,2] if key.startswith('reply-dispatch/') else [0]),'repeat population')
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
        if not key.startswith('reply-dispatch/'):continue
        g['process_summary']={role:{field:stats([cpu[d['run_id']]['roles'][role]['process_lifetime'][field] for d in g['runs']]) for field in
            ('elapsed_seconds','average_cpu_cores','rss_peak_sampled_bytes','minor_faults','major_faults')} for role in ROLES}
        g['process_summary']['client']['approximate_business_average_cpu_cores']=stats([cpu[d['run_id']]['roles']['client']['approximate_business_average_cpu_cores'] for d in g['runs']])
    hv.check_profiles(profiles,by_id)
    hv.check_self_totals(profiles)
    comparisons={}
    def compare(label,before,after,scope):
        result=r.metric_comparison(before['summary'],after['summary'],scope)
        if len(before['runs'])==len(after['runs'])==3:
            result['paired_by_repeat']=[{'repeat_index':a['repeat_index'],'before_run':a['run_id'],'after_run':b['run_id'],
                'change_percent':{k:(q.metrics(b)[k]/q.metrics(a)[k]-1)*100 for k in q.metrics(a)}}
                for a,b in zip(sorted(before['runs'],key=lambda d:d['repeat_index']),sorted(after['runs'],key=lambda d:d['repeat_index']))]
        comparisons[label]=result
    for suffix in ('','-evb'):
        compare('reply_transport/'+('evb' if suffix else 'cpu'),groups['reply-dispatch/capacity-c64/tcp'+suffix],
            groups['reply-dispatch/capacity-c64/gather8-spin8us-turn1'+suffix],
            'Same executable/placement/resource/method;3interleaved repeats; ranges are not confidence intervals')
    for arm in CPU_ARMS:
        cpu_key='reply-dispatch/capacity-c64/'+arm
        before_parameters=groups[cpu_key]['runs'][0]['parameters']
        after_parameters=groups[cpu_key+'-evb']['runs'][0]['parameters']
        require({k for k in before_parameters if before_parameters[k]!=after_parameters[k]}=={'method','convergence_arm'},
            'dispatch changed resource/workload parameters')
        require(contracts[groups[cpu_key]['runs'][0]['contract']]==contracts[groups[cpu_key+'-evb']['runs'][0]['contract']],
            'dispatch changed printed placement/thread/policy contract')
        compare('dispatch/'+arm,groups[cpu_key],groups[cpu_key+'-evb'],
            'Same artifact and64B fillSerialized request/response; serialize_cpu versus serialize_evb changes worker dispatch, IO contention and batching. Net effect is not exclusively queue delay')
        before=old['groups']['capacity/capacity-c64/'+arm];after=groups[cpu_key]
        require(before['runs'][0]['parameters']==after['runs'][0]['parameters'],'X/Y C64 parameters changed')
        compare('same_artifact_repeat/c64/'+arm,before,after,'X versus later Y CPU controls; identical binary SHA and resource contract, different time; no patch change')
        for phase in ('app','perf-record'):
            g=groups[phase+'/capacity-c256/'+arm];d=g['runs'][0]
            baseline=old['groups']['capacity/capacity-c256/'+arm]
            require(baseline['runs'][0]['parameters']==d['parameters'],'X/Y C256 parameters changed')
            compare('instrumented_c256/'+phase+'/'+arm,baseline,g,
                'Same executable and C256 workload;3earlier control versus1later instrumented run, not paired overhead measurement')
        g=groups['app/capacity-c256/'+arm];d=g['runs'][0]
        sv=d['application_stages']['server_local'];sample=d['application_stages']['client'][0]['stages']['start_to_complete']['mean_ns']/1000
        process,write=sv['process_split']['stages'],sv['write_split']['stages']
        g['population_notes']={'retained_RTT_mean_us':sample,'full_cohort_mean_us':d['rpc']['mean_us'],
            'sample_mean_change_percent':(sample/d['rpc']['mean_us']-1)*100,'client_sampling':sampling_policy(d),
            'server_handoff_fraction_of_process':process['reply_ready_to_process_end']['sum_ns']/process['process_begin_to_process_end']['sum_ns'],
            'server_before_submit_fraction_of_write':write['write_begin_to_write_submitted']['sum_ns']/write['write_begin_to_write_end']['sum_ns'],
            'scope':'same server samples permit local partition; no cross-host join or RTT subtraction'}
        names=('read_end_to_process_begin','process_begin_to_reply_ready','reply_ready_to_process_end',
            'process_end_to_write_begin','write_begin_to_write_submitted','write_submitted_to_write_end')
        all_stages={**sv['stages'],**process,**write};six={name:all_stages[name]['mean_ns']/1000 for name in names}
        require(near(sum(six.values()),sv['stages']['read_end_to_write_end']['mean_ns']/1000),'six-stage mean partition')
        g['server_six_stage_mean_us']={'ordered_names':list(names),'values':six,'sum':sum(six.values()),
            'count':sv['valid_ordered_samples'],'scope':'Same ordered server samples; elapsed time, not CPU; no cross-host join'}
        before=old['groups']['app/capacity-c64/'+arm]['runs'][0]['application_stages']['server_local']
        stage_map=lambda value:{**value['stages'],**value['process_split']['stages'],**value['write_split']['stages']}
        comparisons['app_concurrency_c64_to_c256/'+arm]={'scope':'Same binary/resources, one app each at different concurrency/time; includes queueing/batching effects',
            'stages':{key:{'before_count':h['count'],'after_count':stage_map(sv)[key]['count'],'before_mean_us':h['mean_ns']/1000,
                'after_mean_us':stage_map(sv)[key]['mean_ns']/1000,'change_percent':(stage_map(sv)[key]['mean_ns']/h['mean_ns']-1)*100}
                for key,h in stage_map(before).items()}}
    return {'schema_version':1,'date':'2026-10-27','sources':[q.fingerprint(p) for p in (source,previous,PROFILE_HELPER,HELPER,ht.HELPER,s.HELPER,r.HELPER)],
        'sampling_source':sampling_source_evidence(),
        'scope':'Y20new pairs:2C256app+2C256record+4dispatch-byte+12C64CPU/EVBcontrols. Same endpoint binary SHA as X, updated tool checkout9f041b9ec. Saved terminal only.',
        'checks':{'new_standard_functional_pairs':0,'reused_standard_functional_pairs':31,'new_candidate_functional_pairs':4,'new_control_pairs':12,'new_app_pairs':2,
            'new_record_pairs':2,'new_process_pairs':20,'control_CPU_endpoints':24,'app_CPU_endpoints':4,
            'record_endpoints':4,'record_samples':sum(d['decode']['thread_coverage']['sample_count'] for p in profiles.values() for d in p['roles'].values()),
            'same_binary_SHA_as_X':True,'same_endpoint_boot_ids_as_X':same_boot,'cross_host_business_window_alignment_verified':False,
            'server_local_same_request_partition':'validated','EVB_control_completed':True,'EVB_app_record_collected':False,
            'clock_scope':'Server steady-clock stages are local; proc CPU cannot use client business-window timestamps across hosts.',
            'performance_acceptance':'not_established'},
        'execution':{'prepared':prepared,'plans':plans,'ends':ends,'print_pages':dict(pages),'supplement_sections':sections,
            'control_run_order':[{'source_line':d['source_line'],'run_id':d['run_id'],'repeat_index':d['repeat_index'],
                'arm':d['parameters']['convergence_arm'],'method':d['parameters']['method']} for d in order],
            'control_run_order_scope':'Order reconstructed from captured run_id ordinal and repeat_index, not terminal table sort; no runner completion rows printed',
            'elf_snapshots':elf_saved},
        'identities':identities,'contracts':contracts,'contract_flag_columns':flag_columns,'groups':groups,'process_cpu':cpu,'app_context':app,
        'profiles':profiles,'comparisons':comparisons,
        'limits':[
            'Captured clean checkout9f041b9ec differs from binary-build Xa8cb9677; identical endpoint SHA establishes artifact continuity, not recompiled-code benefit. Client checkout absent.',
            'C64EVBcontrol is complete, but no EVB app/record was captured. C256 CPU-method stacks cannot directly attribute the remaining C64EVB TCP/URMA gap.',
            'Same fillSerialized workload with EVB dispatch changes worker handoff, IO-thread contention and batching; aggregate benefit is not exclusively queue time.',
            'Method names are captured condition parameters validated by the workflow; bounded contract flag tables omit --method itself. Local recomputation does not re-read target argv or raw summaries.',
            'Current C256 flat self tables have complete printed summaries and zero reported lost samples; unresolved libc/vDSO addresses remain. No inline expansion and bounded top symbols; children are inclusive and not additive.',
            'ELF snapshot SHA matches measured artifact, but target files are not transferred or locally inspected; printed save records do not establish long-term preservation.',
            'Server local six-stage partition uses same samples; writeSubmitted precedes AsyncTransport handoff, not SDKpost/DMA. No cross-host join and no P99 addition.',
            'Hash sample policy and cap/drop checks pass; per-connection IDs absent. Processor/executor/EventBase populations independent.',
            'Transport lifetime and proc/thread windows include nonbusiness periods. No same-window server CPU/RPC, hardware PMU/IRQ detail or all-load baseline acceptance.',
        ]}

def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--check',action='store_true');args=parser.parse_args()
    data=json.dumps(analyze(),indent=2,ensure_ascii=False,allow_nan=False)+'\n'
    if args.check:require(OUTPUT.read_text()==data,'Y evidence differs');print('Y terminal evidence reproduced exactly')
    else:OUTPUT.write_text(data);print(OUTPUT.relative_to(ROOT))


if __name__=='__main__':main()
