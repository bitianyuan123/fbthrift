#!/usr/bin/env python3
"""Recompute Z old-artifact C64 EVB app/record, partial caller focus and later functional gate."""
import argparse
from collections import defaultdict
import importlib.util
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[4]
SOURCE=ROOT/'tmp_log/20261027/1156-004'
PREVIOUS=ROOT/'docs/fbthrift-analysis/evidence/20261027-y-results.json'
X_EVIDENCE=ROOT/'docs/fbthrift-analysis/evidence/20261027-x-results.json'
HELPER=ROOT/'docs/fbthrift-analysis/validation/20261027-y-results/analyze.py'
OUTPUT=ROOT/'docs/fbthrift-analysis/evidence/20261027-z-results.json'
CHECKOUT_COMMIT='faa439be96ec646758991702230b5bb3b166a891'
spec=importlib.util.spec_from_file_location('y_evidence_helpers',HELPER)
y=importlib.util.module_from_spec(spec);spec.loader.exec_module(y)
ht,hv,s,r,q=y.ht,y.hv,y.s,y.r,y.q
require,near,row,stats=q.require,q.near,q.row,q.stats
ROLES=y.ROLES
ARMS=('tcp-evb','gather8-spin8us-turn1-evb')


def check_focus(value,old):
    rid,role=value['run_id'],value['role']
    require(rid=='0001-fa88f14d3b' and role=='client','unexpected old focus endpoint')
    prior=old['profiles'][rid];endpoint=prior['roles'][role]
    require(all(value['parameters'].get(k)==v for k,v in prior['parameters'].items()),'focus workload differs from Y')
    require(all(value['profile'].get(k)==v for k,v in prior['profile_options'].items()),'focus profile differs from Y')
    require(value['raw_stat_unchanged'] and value['recorded_self']['metadata']==endpoint['tables']['self']['metadata'],
        'focus source mutated or original self changed')
    require(value['inventory']['recorded_sample_count']==endpoint['decode']['thread_coverage']['sample_count']==4191,'focus original inventory')
    require(value['status']=='partial' and value['decode']['status']=='complete' and value['decode']['returncode']==0,'focus completion')
    require(value['decode']['invalid_lines']==0 and value['decode']['stderr_bytes']==0 and not value['decode']['aggregation_limit'],'focus parsing')
    require(value['inventory']['matches'] and value['inventory']['observed_samples']==4191,'focus observed inventory')
    require(value['decode']['capability_probe']['file_offset_status']=='available','file offset unavailable')
    require(len(value['events'])==1,'focus event population')
    event=value['events'][0]
    require(event['samples']==4191 and event['invalid_samples']==event['empty_stack_samples']==476,'focus missing stack population')
    require(not event['complete_event_period_denominator'] and event['resolved_leaf_samples']==0,'partial focus mislabeled complete')
    require(event['malformed_frame_samples']==event['depth_limit_exceeded_samples']==0,'focus malformed or depth clipping')
    require(all(x['percent_of_complete_event_period'] is None for x in event['unknown_addresses']+event['direct_callers']),
        'partial focus full-event percentages')
    return {'raw':value,'quality':{'sample_headers_match':True,'empty_stack_count':event['empty_stack_samples'],
        'empty_stack_fraction_of_headers':event['empty_stack_samples']/event['samples'],
        'kernel_and_unknown_native_leaf_identity_unverified':event['native_unverified_leaf_samples'],
        'unknown_leaf_samples':event['unknown_leaf_samples'],'resolved_unknown_leaf_samples':event['resolved_leaf_samples'],
        'full_event_period_attribution_available':False,
        'scope':'All old sample headers decoded; selected edges are inclusive observations, not additive CPU costs. Missing stacks and unverified native leaves prevent complete event-period percentages.'}}


def analyze(source=SOURCE,previous=PREVIOUS,x_path=X_EVIDENCE):
    old=json.loads(Path(previous).read_text());x=json.loads(Path(x_path).read_text())
    prepared,ends,gate,identities,contracts,flag_columns={},{},{},{},{},{}
    pages,details,systems,sections=defaultdict(list),defaultdict(list),{},{}
    plans,summaries,completion,retrieval,profiles,elf_saved=[],{},[],[],{},{}
    focus=[]; overview=[]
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
            phase=v['phase'];require(phase in ('app','perf-record') and phase not in prepared,'unexpected new phase')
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
        elif event=='profile_focus': focus.append({'source_line':n,**v})
        elif event in ('overview_scope','overview_end'): overview.append({'source_line':n,**v})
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
    require(not completion and not retrieval and not elf_saved,'unexpected runner or snapshot output')
    require([p['process_pair_runs'] for p in plans]==[2,2] and set(ends)=={'app','perf-record'},'new diagnostic execution count')
    require([prepared[k]['runs'] for k in ('app','perf-record')]==[2,2],'prepared count')
    reference_requirements=old['execution']['prepared']['app']['binary_requirements']
    require(all(v['binary_requirements']==reference_requirements for v in prepared.values()),'diagnostic artifact differs from Y')
    require({k:len(ds) for k,ds in details.items()}=={'app':2,'perf-record':2} and len(systems)==6,'detail populations')
    for phase in ('app','perf-record'):
        require([p['printed_runs'] for p in pages[phase+'/metrics']]==[2] and pages[phase+'/metrics'][-1]['complete'],'metric pagination incomplete')
    require([p['next_offset'] for p in pages['perf-record/profiles']]==[1,None],'profile pagination incomplete')
    require(set(sections)=={'app','app-threads','app-cpu'},'supplement sections')
    for section in sections: require([p['next_offset'] for p in pages[section+'/system']]==[None],'supplement pagination')
    same_boot={role:next(v for v in identities.values() if v['role']==role)['boot_id']==
        next(v for v in old['identities'].values() if v['role']==role)['boot_id'] for role in ROLES}
    server=next(v for v in identities.values() if v['role']=='server')
    require(len(server['repositories'])==1 and not server['repositories'][0]['dirty'] and
        server['repositories'][0]['head']==CHECKOUT_COMMIT,'captured tool checkout identity changed')
    require(len(focus)==1,'focus inventory');old_focus=check_focus(focus[0],old)
    require({k:v['runs'] for k,v in gate.items()}=={'v2-functional':22,'v3-functional':7,'v2-functional-send-large':2},'new functional overview')
    require(len(overview)==2 and overview[0]['workflow_status']=='completed' and overview[1]['complete'] and
        overview[1]['issues']==overview[1]['omitted_records']==0,'functional overview completion')
    error_lines=[{'source_line':n,'text':line} for n,line in enumerate(Path(source).read_text().splitlines(),1)
        if 'fbthrift server1 entry failed:' in line]
    require(len(error_lines)==1 and "[Errno 17] File exists:" in error_lines[0]['text'] and
        overview[0]['directory'] in error_lines[0]['text'],'duplicate output path failure differs')
    require(min(v['source_line'] for v in gate.values())>max(v['source_line'] for v in ends.values()) and
        error_lines[0]['source_line']>max(v['source_line'] for v in gate.values()),'build/gate/error order')
    by_id={d['run_id']:d for ds in details.values() for d in ds};require(len(by_id)==4,'duplicate detailed run')
    groups={}
    for phase,ds in details.items():
        for d in ds:
            p=d['parameters'];key='/'.join((phase,p['convergence_point'],p['convergence_arm']));groups.setdefault(key,{'runs':[]})['runs'].append(d)
            y.check_capacity_parameters(p)
            require(p['convergence_point']=='capacity-c64' and p['method']=='serialize_evb' and p['convergence_arm'] in ARMS,'EVB diagnostic workload')
            c=contracts[d['contract']];require(c['timing']==dict(warmup_ms=2000,duration_ms=15000,drain_ms=5000),'timing contract')
            require(p['yield_after_rx']==0 and p['poll_turn_ns']==25000 and p['min_spin_ns']==8000,'nonexperimental budget changed')
            require(p['polls_per_turn']==(1 if p['transport']=='urma' else 8),'turn budget changed')
            require(p['active_spin_ns']==(8000 if p['transport']=='urma' else 50000),'spin budget changed')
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
            require(d['measurement_profile']['layer']==phase,'measurement layer')
    for key,g in groups.items():
        require([d['repeat_index'] for d in g['runs']]==[0],'single diagnostic repeat')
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
    require(len(cpu)==2 and len(app)==2,'CPU/app population')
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
    hv.check_profiles(profiles,by_id);hv.check_self_totals(profiles)
    comparisons={}
    for phase in ('app','perf-record'):
        comparisons[phase+'/transport']=r.metric_comparison(groups[phase+'/capacity-c64/'+ARMS[0]]['summary'],
            groups[phase+'/capacity-c64/'+ARMS[1]]['summary'],
            'Same old executable and EVB workload; one diagnostic run per transport, not a new replicated control')
        for arm in ARMS:
            group=groups[phase+'/capacity-c64/'+arm];prior=old['groups']['reply-dispatch/capacity-c64/'+arm]
            require(group['runs'][0]['parameters']==prior['runs'][0]['parameters'],'Y/Z EVB workload changed')
            comparisons['Y_control_to_'+phase+'/'+arm]=r.metric_comparison(prior['summary'],group['summary'],
                'Three earlier Y EVB controls versus one later Z instrumented run; same binary SHA and workload, different time/window; not isolated instrumentation overhead or descriptor optimization')
    names=('read_end_to_process_begin','process_begin_to_reply_ready','reply_ready_to_process_end',
        'process_end_to_write_begin','write_begin_to_write_submitted','write_submitted_to_write_end')
    stage_map=lambda value:{**value['stages'],**value['process_split']['stages'],**value['write_split']['stages']}
    for arm in ARMS:
        g=groups['app/capacity-c64/'+arm];d=g['runs'][0];sv=d['application_stages']['server_local']
        sample=d['application_stages']['client'][0]['stages']['start_to_complete']['mean_ns']/1000
        process,write=sv['process_split']['stages'],sv['write_split']['stages']
        g['population_notes']={'retained_RTT_mean_us':sample,'full_cohort_mean_us':d['rpc']['mean_us'],
            'sample_mean_change_percent':(sample/d['rpc']['mean_us']-1)*100,'client_sampling':y.sampling_policy(d),
            'server_handoff_fraction_of_process':process['reply_ready_to_process_end']['sum_ns']/process['process_begin_to_process_end']['sum_ns'],
            'server_before_submit_fraction_of_write':write['write_begin_to_write_submitted']['sum_ns']/write['write_begin_to_write_end']['sum_ns'],
            'scope':'same server samples permit local partition; no cross-host join or RTT subtraction'}
        six={name:stage_map(sv)[name]['mean_ns']/1000 for name in names}
        require(near(sum(six.values()),sv['stages']['read_end_to_write_end']['mean_ns']/1000),'six-stage mean partition')
        g['server_six_stage_mean_us']={'ordered_names':list(names),'values':six,'sum':sum(six.values()),'count':sv['valid_ordered_samples'],
            'scope':'Same ordered server samples; elapsed time, not CPU; no cross-host join'}
        before=x['groups']['app/capacity-c64/'+arm.removesuffix('-evb')]['runs'][0]
        require({k for k in before['parameters'] if before['parameters'][k]!=d['parameters'][k]}=={'method','convergence_arm'},'X/Z C64 method comparison parameters')
        comparisons['X_cpu_to_Z_evb_app/'+arm]={'scope':'Same executable/resource/C64; one older CPU app versus one later EVB app. Dispatch changes worker handoff, IO contention and batching; not a pure queue measurement.',
            'before_run_id':before['run_id'],'after_run_id':d['run_id'],
            'stages':{key:{'before_count':h['count'],'after_count':stage_map(sv)[key]['count'],'before_mean_us':h['mean_ns']/1000,
                'after_mean_us':stage_map(sv)[key]['mean_ns']/1000,'change_percent':(stage_map(sv)[key]['mean_ns']/h['mean_ns']-1)*100}
                for key,h in stage_map(before['application_stages']['server_local']).items()}}
    return {'schema_version':1,'date':'2026-10-27','sources':[q.fingerprint(p) for p in
        (source,previous,x_path,HELPER,y.PROFILE_HELPER,y.HELPER,ht.HELPER,s.HELPER,r.HELPER)],
        'sampling_source':{**y.sampling_source_evidence(),
            'scope':'Measured diagnostic executable source a8cb is inherited from Y through identical endpoint SHA. Checkout faa439be contains newer C++ sources but the four diagnostics precede the build/deploy step; the later functional executable SHA is not printed. Client source checkout is absent.'},
        'scope':'Z old a8cb C64 EVB2app+2record; one read-only old Y C256 focus; later31functional overview after build/deploy; duplicate output-directory retry rejected. Candidate4byte+12control absent.',
        'checks':{'new_standard_functional_pairs':31,'new_candidate_functional_pairs':0,'new_control_pairs':0,'new_app_pairs':2,'new_record_pairs':2,
            'new_process_pairs':35,'app_CPU_endpoints':4,'record_endpoints':4,
            'record_samples':sum(d['decode']['thread_coverage']['sample_count'] for p in profiles.values() for d in p['roles'].values()),
            'old_focus_endpoints':1,'old_focus_sample_headers':4191,'old_focus_status':'partial',
            'same_diagnostic_binary_SHA_as_Y':True,'same_endpoint_boot_ids_as_Y':same_boot,
            'new_functional_binary_identity_printed':False,'new_descriptor_candidate_control_printed':False,
            'cross_host_business_window_alignment_verified':False,'server_local_same_request_partition':'validated',
            'performance_acceptance':'not_established'},
        'execution':{'prepared':prepared,'plans':plans,'ends':ends,'print_pages':dict(pages),'supplement_sections':sections,
            'new_functional_overview':{'plans':gate,'scope_and_end':overview,'counts_passed':31,
                'binary_identity':'not_printed; prior diagnostic SHA cannot be assigned to the subsequent rebuilt artifact'},
            'duplicate_directory_retry':{'status':'rejected_before_new_workflow_creation','errors':error_lines,
                'scope':'Second build invocation reused the already completed output path. EEXIST is not a failure of the first31functional runs.'}},
        'completeness':{
            'old_artifact_EVB_app_and_record':'collected_and_printed_complete;2app+2record',
            'old_C256_caller_focus':'decode_completed;source_unchanged;partial_attribution_due_to_empty_stacks_and_identity_limits',
            'new_functional':'31passed_overview_printed;new_executable_SHA_and_build_manifest_not_printed',
            'new_candidate_byte_and_control':'no_execution_or_result_evidence_in_this_log;do_not_infer_unrun_elsewhere',
            'second_build_invocation':'failed_before_workflow_creation:EEXIST;first_functional_result_not_invalidated',
            'app_thread_detail':'top4_per_endpoint;34records_omitted_by_requested_limit',
            'OS_BPF_UB_hardware':'not_requested_by_these_app_record_commands;no_new_outputs_in_this_log'},
        'identities':identities,'contracts':contracts,'contract_flag_columns':flag_columns,'groups':groups,'process_cpu':cpu,'app_context':app,
        'profiles':profiles,'old_record_focus':old_focus,'comparisons':comparisons,
        'limits':[
            'All four detailed diagnostics use old a8cb SHA despite clean faa439be tool/source checkout; no descriptor-pool runtime benefit can be inferred.',
            'Later build/deploy functional overview reports31passed, but no new binary SHA/build manifest or per-run functional identities are printed. Candidate4byte+12control has not appeared.',
            'Z has one app/record per transport and no new repeated control. Compare with earlier Y EVB controls as descriptive instrumentation/time differences, not causal gains.',
            'C64 EVB is a short64B work0 handler. It changes worker dispatch, IO occupancy and batching and is not a recommendation to move long handlers to IO.',
            'Method captured in workflow parameters; bounded argv flag tables omit method. No local reread of target argv/raw binary.',
            'New record self totals are complete as printed; selected top rows are bounded. Children and overlapping symbol groups are not additive.',
            'Old C256 caller decode reads all4191sample headers, but476empty stacks and unverified native identities prevent complete-event period attribution. Do not rename unresolved libc/vDSO addresses.',
            'Same-request server stages are local wall time, not CPU. writeSubmitted is before AsyncTransport handoff, not SDKpost. No cross-host latency subtraction/P99 addition.',
            'Transport/process/thread lifetime counters include nonbusiness periods. App top4 thread rows omit other threads. No server same-business-window CPU/RPC or new BPF/OS-wide/hardware counters.',
        ]}


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--check',action='store_true');args=parser.parse_args()
    data=json.dumps(analyze(),indent=2,ensure_ascii=False,allow_nan=False)+'\n'
    if args.check:require(OUTPUT.read_text()==data,'Z evidence differs');print('Z terminal evidence reproduced exactly')
    else:OUTPUT.write_text(data);print(OUTPUT.relative_to(ROOT))


if __name__=='__main__':main()
