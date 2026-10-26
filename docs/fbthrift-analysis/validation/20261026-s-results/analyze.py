#!/usr/bin/env python3
"""Recompute S four-arm controls, same-request reply split and old-R supplements."""
import argparse
from collections import defaultdict
import importlib.util
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[4]
SOURCE=ROOT/'tmp_log/20261026/1915-012'
PREVIOUS=ROOT/'docs/fbthrift-analysis/evidence/20261026-r-results.json'
HELPER=ROOT/'docs/fbthrift-analysis/validation/20261026-r-results/analyze.py'
OUTPUT=ROOT/'docs/fbthrift-analysis/evidence/20261026-s-results.json'
spec=importlib.util.spec_from_file_location('r_evidence_helpers',HELPER)
r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)
q=r.q
require,near,row,stats,compare=q.require,q.near,q.row,q.stats,q.compare
ROLES=('client','server')
ARMS=('tcp','gather8','gather12','gather8-spin8us')


def checked_split(app):
    r.checked_app(app)
    server=app['server_local'];split=server['process_split'];n=server['valid_ordered_samples']
    require(split['status']==split['coverage_check']==split['partition_sum_check']=='valid','reply split status')
    require(split['retained_samples']==split['counts']['valid_samples']==n and
            all(split['counts'][k]==0 for k in ('missing','invalid','excluded_invalid_base')),'reply split coverage')
    stages=split['stages']
    for h in stages.values():
        require(h['count']==n and near(h['sum_ns']/n,h['mean_ns']),'reply split arithmetic')
    require(stages['process_begin_to_reply_ready']['sum_ns']+stages['reply_ready_to_process_end']['sum_ns']==
            stages['process_begin_to_process_end']['sum_ns'],'reply split additive sums')
    require(near(stages['process_begin_to_process_end']['mean_ns'],server['stages']['process_begin_to_process_end']['mean_ns']),
            'reply subset differs from complete server population')
    return app


def checked_cpu(entry,original):
    rpc,cohort=r.one(entry,'rpc','client'),r.one(entry,'cohort','client')
    q.rpc_validate(rpc,cohort)
    require(rpc['success']==original['rpc']['success'] and rpc['count']==original['rpc']['latency_count'] and
            near(rpc['mean_ns']/1000,original['rpc']['mean_us']),'CPU run population differs from business')
    out={'source_line':entry['source_line'],'roles':{}}
    for role in ROLES:
        proc,bounds=r.one(entry,'proc',role),r.one(entry,'cpu_bounds',role)
        require(proc['status']=='valid' and near(proc['average_cpu_cores'],
            (proc['user_cpu_seconds']+proc['system_cpu_seconds'])/proc['elapsed_seconds']),'process CPU denominator')
        data={'process_lifetime':proc,'cpu_bounds':bounds}
        if role=='server':
            require(bounds['status']=='not_computed' and bounds['cpu_seconds_per_successful_rpc_lower'] is None and
                bounds['cpu_seconds_per_successful_rpc_upper'] is None and r.one(entry,'cpu_population',role)['total']==0,'server clock domain')
        else:
            resource=r.one(entry,'resource',role)
            require(resource['status']=='valid' and near(resource['cpu_seconds_per_successful_rpc']*1e6,
                original['client_resource']['total_us_per_rpc']),'client resource differs')
            require(near(resource['cpu_seconds_per_successful_rpc'],
                (resource['user_cpu_ns']+resource['system_cpu_ns'])/1e9/rpc['success']),'client resource denominator')
            require(bounds['success_denominator']==rpc['success'],'CPU bounds denominator')
            for b in ('lower','upper'):
                seconds,ratio=bounds['cpu_seconds_'+b],bounds['cpu_seconds_per_successful_rpc_'+b]
                require((seconds is None and ratio is None) or near(seconds/rpc['success'],ratio),'CPU bound arithmetic')
            data['resource_window']=resource
            data['approximate_business_average_cpu_cores']=(resource['user_cpu_ns']+resource['system_cpu_ns'])/(resource['end_monotonic_ns']-resource['begin_monotonic_ns'])
        out['roles'][role]=data
    return out


def analyze(source=SOURCE,previous=PREVIOUS):
    old=json.loads(Path(previous).read_text())
    old_by_id={v['run_id']:v for k,g in old['groups'].items() if k.startswith('app/') for v in g['runs']}
    prepared,ends,gate,identities,contracts,flag_columns={},{},{},{},{},{}
    pages,details,systems,sections=defaultdict(list),defaultdict(list),{},{}
    phase,mode,context,conditions,columns=None,None,None,{},{}
    plans,summaries,completion,retrieval=[],{},[],[]
    for n,v in q.decode(source):
        event=v.get('event')
        if event=='supplement_section':
            generation='old_R' if not prepared else 'new_S'
            context=generation+'/'+v['section'];require(context not in sections,'duplicate supplement section')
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
            phase=v['phase'];require(phase in ('cpu-candidates','app') and phase not in prepared,'unexpected new phase')
            prepared[phase]={'source_line':n,**v};context='new_S/'+phase;mode='metrics'
        elif event=='convergence_plan_end':
            require(v['status']=='validated','plan not validated');plans.append({'source_line':n,**v})
        elif event=='convergence_cpu_section':context='new_S/control-cpu';mode='system'
        elif event=='scope':
            columns=v['columns'];conditions={}
            if v.get('selected_suite'):
                mode='metrics';context='new_S/'+phase
                for p in v['plans']:
                    require(p['expected_runs']==p['analysis_runs']==p['original_run_files'] and
                        not p['missing_original_runids'] and not p['missing_analysis_runids'],'original/analysis inventory')
        elif event=='condition':
            if mode=='metrics':conditions[v['c']]={'source_line':n,**v}
            else:
                require(not v['pairing_issues'],'system pairing issue');conditions[v['c']]=row(columns['condition'],v['v'])
        elif event=='identity':
            require(v['id'] not in identities or identities[v['id']]==v['value'],'identity id changed')
            identities[v['id']]=v['value']
        elif event=='contract':
            val={k:x for k,x in v.items() if k not in ('event','id')}
            require(v['id'] not in contracts or contracts[v['id']]==val,'contract id changed')
            contracts[v['id']]=val;flag_columns[v['id']]=columns['contract_flags']
        elif event=='run' and 'windows' in v:
            d=q.detailed_run(n,v,conditions[v['c']],columns)
            for role,t in d['transport_lifetime'].items():
                t['rx_yield']=r.checked_yield(v['transport'][role]['rx_yield'],d['parameters'])
                b=t['batching'];t['ratios']['parts_per_gathered_WR']=b['gathered_send_parts']/b['gathered_send_wrs'] if b['gathered_send_wrs'] else None
                require(all(t['lifetime_counters'][k]==0 for k in ('copied_tx_bytes','copied_rx_bytes','pool_misses','remote_credit_stalls',
                    'uncertain_posts','protocol_errors','write_errors')),'transport anomaly')
            if phase=='app':d['application_stages']=checked_split(v['application_stages'])
            details[phase].append(d)
        elif event=='summary':
            p=conditions[v['c']]['parameters'];key='/'.join((phase,p['convergence_point'],p['convergence_arm']))
            require(v['eligible_runs']==v['runs'] and not any(v['missing_metric_counts']),'summary population')
            summaries[key]={'source_line':n,'names':columns['summary'],'v':v['v']}
        elif event=='run' and 'v' in v:
            key=(context,v['c'],v['r']);require(key not in systems,'duplicate system run')
            meta=row(columns['run'],v['v'])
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
            require(v['capture_status']=='completed' and v['reporting_status']=='complete','workflow incomplete')
            ends[phase]={'source_line':n,**v}
        elif event is None and 'run_id' in v:
            require(v['status']=='completed' and v['error'] is None,'runner failed');completion.append({'source_line':n,**v})
        elif event=='diagnostic_phase' and v['transition']=='end':
            require(v['phase']=='raw_retrieval' and v['status']=='completed','retrieval failed');retrieval.append(v)

    require({k:v['runs'] for k,v in gate.items()}=={'v2-functional':22,'v3-functional':7,'v2-functional-send-large':2},'standard function count')
    require([p['process_pair_runs'] for p in plans]==[8,24,2] and set(ends)=={'cpu-candidates','app'},'new execution count')
    require(prepared['cpu-candidates']['runs']==32 and prepared['app']['runs']==2 and
        prepared['cpu-candidates']['binary_requirements']==prepared['app']['binary_requirements'],'prepared identity/count')
    require(len(details['cpu-candidates'])==24 and len(details['app'])==2 and len(systems)==36,'detail populations')
    require([p['printed_runs'] for p in pages['new_S/cpu-candidates/metrics']]==[12,12] and
        pages['new_S/cpu-candidates/metrics'][-1]['complete'] and
        pages['new_S/app/metrics'][-1]['complete'],'metric pagination incomplete')
    require([p['next_offset'] for p in pages['new_S/control-cpu/system']]==[5,None],'CPU pagination incomplete')
    require(set(sections)=={g+'/'+s for g in ('old_R','new_S') for s in ('app','app-threads','app-cpu')},'supplement sections')
    new_by_id={d['run_id']:d for ds in details.values() for d in ds}
    require(len(new_by_id)==26 and not set(new_by_id)&set(old_by_id),'old/new run collision')
    require(len(completion)==24 and len(retrieval)==48 and
        {v['run_id'] for v in completion}=={v['run_id'] for v in details['cpu-candidates']},'runner repetition')
    require([(v['parameters']['convergence_point'],v['parameters']['convergence_arm']) for v in completion]==
        [(p,a) for _ in range(3) for p in ('small','multi') for a in ARMS],'interleaved execution order')
    for v in completion:require(v['parameters']==new_by_id[v['run_id']]['parameters'],'runner parameters differ')
    groups={}
    for phase,ds in details.items():
        for d in ds:
            p=d['parameters'];key='/'.join((phase,p['convergence_point'],p['convergence_arm']))
            groups.setdefault(key,{'runs':[]})['runs'].append(d)
            c=contracts[d['contract']];require(c['timing']=={'warmup_ms':2000,'duration_ms':15000,'drain_ms':5000},'timing contract')
            require(p['yield_after_rx']==0,'yield unexpectedly enabled')
            for role in ROLES:
                identity=identities[d['identities'][role]]
                expected={Path(k).name:v for k,v in prepared[phase]['binary_requirements'][role].items()}
                require({b['name']:b['sha256'] for b in identity['binaries'] if b['status']=='valid'}==expected,'executable identity mismatch')
                flags=row(flag_columns[d['contract']],c[role]['flags'])
                require(not c[role]['ambiguous_flags'] and flags['io_threads']=='1' and (role!='server' or flags['cpu_threads']=='3'),'thread budget')
                require(c[role]['placement']['cpu_set']==('0-3' if role=='client' else '48-51') and
                    c[role]['placement']['numa_node']==('0' if role=='client' else '1'),'placement changed')
                for name in ('poll_mode','idle_fallback','idle_poll_min_ns','idle_poll_max_ns','shared_poll_timer','send_gather_parts','yield_after_rx','min_spin_ns'):
                    require(flags['urma_'+name]==str(p[name]),'observed contract flag')
                require(flags['urma_spin_ns']==str(p['active_spin_ns']),'spin flag contract')
                memory=(d['actual_memory'] or {}).get(role,[])
                require(p['transport']!='urma' or len(memory)==1,'actual memory missing')
                for mem in memory:
                    require(mem['memory_mode']=='hugetlb' and mem['hugepage_bytes']==2097152 and
                        mem['arena_mapped_bytes']==(2097152 if p['convergence_point']=='small' else 4194304) and
                        mem['connection_summary_records']==p['connections'],'actual arena changed')
            require(d['measurement_profile']['layer']==('baseline' if phase=='cpu-candidates' else 'app'),'measurement layer')
    for key,g in groups.items():
        require(sorted(v['repeat_index'] for v in g['runs'])==([0,1,2] if key.startswith('cpu-candidates/') else [0]),'repeat population')
        g['summary']=r.summarize(g['runs']);printed=summaries[key]
        for name,v in zip(printed['names'],printed['v']):
            name={'total_us_per_rpc':'client_cpu_us_per_rpc','user_us_per_rpc':'client_user_us_per_rpc','system_us_per_rpc':'client_system_us_per_rpc'}.get(name,name)
            s=g['summary'][name];require(all(near(a,b) for a,b in zip(v,(s['median'],s['min'],s['max'],s['n']))),'summary mismatch')
        g['printed_summary_line']=printed['source_line']
        if g['runs'][0]['transport_lifetime']:
            g['mechanism_summary']={}
            for role in ROLES:
                counters=g['runs'][0]['transport_lifetime'][role]['lifetime_counters']
                m={k:stats([v['transport_lifetime'][role]['lifetime_counters'][k] for v in g['runs']]) for k in counters}
                m.update({k:stats([v['transport_lifetime'][role]['ratios'][k] for v in g['runs']]) for k in g['runs'][0]['transport_lifetime'][role]['ratios']})
                m['rx_progress_yields']=stats([v['transport_lifetime'][role]['rx_yield']['count'] for v in g['runs']])
                g['mechanism_summary'][role]=m
    cpu,app={},{}
    for (ctx,_,_),entry in systems.items():
        generation,section=ctx.split('/');rid=entry['run_id'];original=(old_by_id if generation=='old_R' else new_by_id)[rid]
        for k,v in entry['condition'].items():
            if v is not None and k in original['parameters']:require(v==original['parameters'][k],'system condition differs')
        rpc,cohort=r.one(entry,'rpc','client'),r.one(entry,'cohort','client');q.rpc_validate(rpc,cohort)
        require(rpc['success']==original['rpc']['success'] and near(rpc['mean_ns']/1000,original['rpc']['mean_us']),'system RPC differs')
        if section.endswith('cpu'):
            cpu[generation+'/'+rid]=checked_cpu(entry,original)
        else:
            arm=original['parameters']['convergence_arm'];target=app.setdefault(generation+'/'+arm,{'run_id':rid,'identities':original['identities'],'contract':original['contract'],
                'reference_scope':'previous R evidence identities/contracts' if generation=='old_R' else 'this S evidence identities/contracts'})
            require(target['run_id']==rid,'app/thread run mismatch')
            target[section]={'source_line':entry['source_line'],'rows':dict(entry['rows'])}
            if section=='app':
                for cov in entry['rows']['app_coverage']:
                    f=cov['fields'];require(all(f.get(k,0)==0 for k in ('records_dropped','context_pool_misses','invalid_timestamps')),'observer coverage')
                for s in entry['rows']['app_stage']:
                    if s['side']=='server' and s['population']=='server_summaries':
                        h=original['application_stages']['server_local']['stages'][s['stage']]
                        require(s['count']==h['count'] and near(s['mean_ns'],h['mean_ns']) and s['max_ns']==h['max_ns'],'server stage supplement changed')
                    if s['side']=='client' and s['population']=='request_samples' and s['stage']=='successful_latency':
                        h=original['application_stages']['client'][0]['stages']['start_to_complete']
                        require(s['count']==h['count'] and near(s['mean_ns'],h['mean_ns']) and s['max_ns']==h['max_ns'],'client sample supplement changed')
    require(len(cpu)==28 and len(app)==4,'CPU/app populations')
    for key,v in app.items():
        v['thread_summary']={}
        for role in ROLES:
            pop=next(x for x in v['app-threads']['rows']['thread_population'] if x['side']==role)
            ts=[x for x in v['app-threads']['rows']['thread'] if x['side']==role]
            require(len(ts)+pop['omitted_records']==pop['records_total'],'thread print population')
            leader=max(ts,key=lambda x:x['cpu_seconds'] or 0)
            v['thread_summary'][role]={'printed':len(ts),'omitted':pop['omitted_records'],'printed_cpu_seconds':sum(t['cpu_seconds'] or 0 for t in ts),
                'leader':{k:leader[k] for k in ('tid','start_ticks','comm','cpu_seconds','user_cpu_seconds','system_cpu_seconds','runqueue_wait_ns','voluntary_ctxt_switches','nonvoluntary_ctxt_switches')},
                'scope':'sampled thread lifetime; top4 only, never normalize by business-window RPC count'}
    for key,g in groups.items():
        if not key.startswith('cpu-candidates/'):continue
        g['process_summary']={role:{field:stats([cpu['new_S/'+v['run_id']]['roles'][role]['process_lifetime'][field] for v in g['runs']]) for field in
            ('elapsed_seconds','average_cpu_cores','rss_peak_sampled_bytes','minor_faults','major_faults')} for role in ROLES}
        g['process_summary']['client']['approximate_business_average_cpu_cores']=stats([cpu['new_S/'+v['run_id']]['roles']['client']['approximate_business_average_cpu_cores'] for v in g['runs']])
    comparisons={}
    for point in ('small','multi'):
        for a,b in (('tcp','gather8'),('tcp','gather12'),('tcp','gather8-spin8us'),('gather8','gather12'),('gather8','gather8-spin8us')):
            ga,gb=[groups['cpu-candidates/'+point+'/'+x] for x in (a,b)];label=point+'/'+a+'_to_'+b
            if a=='gather8':
                pa,pb=ga['runs'][0]['parameters'],gb['runs'][0]['parameters'];changed='send_gather_parts' if b=='gather12' else 'active_spin_ns'
                require({k for k in pa if pa[k]!=pb[k]}=={'convergence_arm',changed},'candidate changes another parameter')
                for role in ROLES:
                    ca,cb=[contracts[x['runs'][0]['contract']][role] for x in (ga,gb)]
                    fa,fb=[row(flag_columns[x['runs'][0]['contract']],contracts[x['runs'][0]['contract']][role]['flags']) for x in (ga,gb)]
                    require(ca['placement']==cb['placement'] and {k for k in fa if fa[k]!=fb[k]}=={'urma_send_gather_parts' if b=='gather12' else 'urma_spin_ns'},'candidate changes another contract flag')
            comparisons[label]=r.metric_comparison(ga['summary'],gb['summary'],'same executable and phase; three interleaved repeats; observed ranges are not confidence intervals')
            comparisons[label]['paired_by_repeat']=[{'repeat_index':x['repeat_index'],'before_run':x['run_id'],'after_run':y['run_id'],
                'change_percent':{k:(q.metrics(y)[k]/q.metrics(x)[k]-1)*100 for k in q.metrics(x)}} for x,y in
                zip(sorted(ga['runs'],key=lambda x:x['repeat_index']),sorted(gb['runs'],key=lambda x:x['repeat_index']))]
        for arm in ('tcp','gather8'):
            comparisons['cross_version/'+point+'/'+arm]=r.metric_comparison(old['groups']['candidate/'+point+'/'+arm]['summary'],
                groups['cpu-candidates/'+point+'/'+arm]['summary'],'R e2a0fd vs S0a13aad; different time and multiple code changes; no isolated patch attribution')
    for arm in ('tcp','gather8'):
        g=groups['app/multi/'+arm];d=g['runs'][0]
        comparisons['app_perturbation/'+arm]=r.metric_comparison(groups['cpu-candidates/multi/'+arm]['summary'],g['summary'],
            'same executable three controls versus one later app; not paired instrumentation-overhead measurement')
        stages=d['application_stages'];full=d['rpc']['mean_us'];sample=stages['client'][0]['stages']['start_to_complete']['mean_ns']/1000
        split=stages['server_local']['process_split']['stages']
        g['population_notes']={'retained_RTT_mean_us':sample,'full_cohort_mean_us':full,'sample_mean_change_percent':(sample/full-1)*100,
            'server_handoff_fraction_of_process':split['reply_ready_to_process_end']['sum_ns']/split['process_begin_to_process_end']['sum_ns'],
            'scope':'fraction uses one server sample population; no subtraction from client RTT or joining independent observers'}
    return {'schema_version':1,'date':'2026-10-26','sources':[q.fingerprint(source),q.fingerprint(previous),q.fingerprint(HELPER),q.fingerprint(r.HELPER)],
        'scope':'Old R app supplements are separate from new S65 process pairs; no target access or workload execution by this analyzer.',
        'checks':{'old_R_app_pairs_reprinted':2,'new_standard_functional_pairs':31,'new_candidate_functional_pairs':8,'new_control_pairs':24,
            'new_app_pairs':2,'new_process_pairs':65,'new_record_pairs':0,'new_control_CPU_endpoints':48,'app_CPU_endpoints_old_and_new':8,
            'server_clock_domain_verified':False,'performance_acceptance':'not_established'},
        'execution':{'standard_gate':gate,'prepared':prepared,'plans':plans,'ends':ends,'print_pages':dict(pages),'supplement_sections':sections,
            'runner_order':[{'source_line':v['source_line'],'run_id':v['run_id'],'point':v['parameters']['convergence_point'],'arm':v['parameters']['convergence_arm']} for v in completion],
            'raw_retrieval_seconds':stats([v['elapsed_seconds'] for v in retrieval])},
        'identities':identities,'contracts':contracts,'contract_flag_columns':flag_columns,'groups':groups,'process_cpu':cpu,'app_context':app,'comparisons':comparisons,
        'limits':[
            'Target server source is0a13aad clean; client repository is unprinted but both executable SHA values match across new control/app. Old R supplements retain their prior identities.',
            'Same-request replyReady observes CPU executeRequest processBegin reset through payload preparation and reply handoff. Handoff includes publication/queue/IO consumption; not exclusive queue wait or pure CPU.',
            'Client channel timings may synthesize write completion. Server samples can cover warmup/drain; no cross-host request join. Distinct sample populations cannot be added/subtracted into RTT; P99 values cannot be added.',
            'Client getrusage approximate business windows, process lifetimes and per-thread lifetimes differ. Server CPU/RPC remains unavailable for unverified clocks. No hardware IRQ, PMU, bandwidth or capacity measurement this round.',
            'Post/poll/timer/SG counters cover connection lifetime; no normalization by15-second business RPC count. Plan flags and reported feature validation are printed; raw observed spin fields and TX bitmap-RMW counter are not independently printed.',
            'SG12/spin8us have control results but no app-stage/record profiles; current new app is only TCP/gather8 standard50us. Do not assign its handoff/write stages to the faster-spin candidate.',
            'Top4 threads per endpoint omit other lifetimes; lossless paging does not mean every thread was expanded. Flat historical Q profiles are not new S hotspot evidence.',
            'Three repeats and max/P99 observations do not establish extreme tails or saturation. Cross-version differences cannot assign benefit to one source change. Performance baseline remains unaccepted.',
        ]}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--check',action='store_true');args=p.parse_args()
    data=json.dumps(analyze(),indent=2,ensure_ascii=False,allow_nan=False)+'\n'
    if args.check:require(OUTPUT.read_text()==data,'S evidence differs');print('S terminal evidence reproduced exactly')
    else:OUTPUT.write_text(data);print(OUTPUT.relative_to(ROOT))


if __name__=='__main__':main()
