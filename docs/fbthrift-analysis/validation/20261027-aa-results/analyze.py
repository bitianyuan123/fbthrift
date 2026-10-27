#!/usr/bin/env python3
"""Recompute AA descriptor candidate C64 CPU/EVB controls from returned terminal evidence."""
import argparse
from collections import defaultdict
import importlib.util
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[4]
SOURCE=ROOT/'tmp_log/20261027/1235-005'
PREVIOUS=ROOT/'docs/fbthrift-analysis/evidence/20261027-y-results.json'
Z_EVIDENCE=ROOT/'docs/fbthrift-analysis/evidence/20261027-z-results.json'
HELPER=ROOT/'docs/fbthrift-analysis/validation/20261027-y-results/analyze.py'
OUTPUT=ROOT/'docs/fbthrift-analysis/evidence/20261027-aa-results.json'
CHECKOUT_COMMIT='167b8c8033781ab501fb8dd63c250a202bc066d6'
spec=importlib.util.spec_from_file_location('aa_y_helpers',HELPER)
y=importlib.util.module_from_spec(spec);spec.loader.exec_module(y)
s,r,q=y.s,y.r,y.q
require,near,row,stats=q.require,q.near,q.row,q.stats
ROLES=('client','server')
ARMS=('tcp','gather8-spin8us-turn1','tcp-evb','gather8-spin8us-turn1-evb')
ANOMALIES=('copied_tx_bytes','copied_rx_bytes','pool_misses','remote_credit_stalls','uncertain_posts','protocol_errors','write_errors')


def percent(before,after):
    return {'before':before,'after':after,'difference':after-before,
        'change_percent':(after/before-1)*100 if before else None}


def checked_pages(metric,cpu,final):
    require(metric['complete'] and metric['selection_complete'] and metric['whole_population_printed'],'metric page incomplete')
    require(metric['printed_conditions']==4 and metric['printed_runs']==12 and
        metric['remaining_conditions']==metric['remaining_runs']==metric['omitted_records']==metric['omitted_runs']==metric['population_error_count']==metric['error_count']==0,
        'metric population omitted or invalid')
    require(metric['next_condition'] is None,'metric cursor remains')
    require(cpu['next_offset'] is None and cpu['printed_conditions']==4 and cpu['remaining_conditions']==cpu['error_count']==0 and
        not any(cpu['omissions'].values()),'CPU page incomplete')
    guidance=final['guidance']
    require(final['status']=='complete' and final['metric_pages']==final['cpu_pages']==1 and final['profile_pages']==0,'printing completion')
    require(guidance['capture_status']=='completed' and guidance['summary_complete'] and guidance['evidence_error_count']==0,'printing guidance status')
    require(guidance['detail_status']=='selected_summary_only' and not guidance['actions'],'selected summary scope')
    require(final['selected_sections']==['metrics','cpu'],'unexpected selected sections')


def checked_identity(prepared,gate,identities,old):
    require(prepared['binary_requirements']==gate['binary_requirements'],'new gate/control binary mismatch')
    previous=old['execution']['prepared']['reply-dispatch']['binary_requirements']
    require(prepared['reference_binary_requirements']==previous,'old reference binary mismatch')
    require(set(identities)==set(ROLES),'endpoint identity inventory')
    for role,identity in identities.items():
        expected={Path(p).name:v for p,v in prepared['binary_requirements'][role].items()}
        require({b['name']:b['sha256'] for b in identity['binaries'] if b['status']=='valid'}==expected,'observed executable mismatch')
        require(set(expected.values()).isdisjoint(previous[role].values()),'endpoint still old executable')
    server=identities['server'];repo=server['repositories']
    require(len(repo)==1 and repo[0]['head']==CHECKOUT_COMMIT and not repo[0]['dirty'] and repo[0]['head_status']==repo[0]['status_status']=='valid',
        'captured checkout mismatch')


def process_stats(group,cpu):
    result={}
    for role in ROLES:
        result[role]={}
        for name in ('rss_peak_sampled_bytes','average_cpu_cores','minor_faults','major_faults','elapsed_seconds','user_cpu_seconds','system_cpu_seconds'):
            result[role][name]=stats([cpu[d['run_id']]['roles'][role]['process_lifetime'][name] for d in group['runs']])
        if role=='client':
            result[role]['approximate_business_average_cpu_cores']=stats([cpu[d['run_id']]['roles'][role]['approximate_business_average_cpu_cores'] for d in group['runs']])
            for name in ('voluntary_context_switches','involuntary_context_switches','minor_faults','major_faults','begin_offset_from_application_window_ns','end_offset_from_application_window_ns'):
                result[role]['business_'+name]=stats([cpu[d['run_id']]['roles'][role]['resource_window'][name] for d in group['runs']])
    return result


def analyze(source=SOURCE,previous=PREVIOUS,z_path=Z_EVIDENCE):
    old=json.loads(Path(previous).read_text());z=json.loads(Path(z_path).read_text())
    prepared=gate=metric_page=cpu_page=print_end=end=None
    plans=[];details=[];systems={};identities={};contracts={};flag_columns={};summaries={}
    columns={};conditions={};mode=None
    for n,v in q.decode(source):
        event=v.get('event')
        if event=='z_functional_identity':
            require(gate is None and v['status']=='validated_saved_evidence' and v['runs']==31,'saved31gate identity')
            gate={'source_line':n,**v}
        elif event=='convergence_prepared':
            require(prepared is None and v['phase']=='reply-retest' and v['runs']==16,'candidate population')
            prepared={'source_line':n,**v}
        elif event=='convergence_plan_end':
            require(v['status']=='validated','plan validation failed');plans.append({'source_line':n,**v})
        elif event=='scope':
            columns=v['columns'];conditions={}
            if v.get('selected_suite'):
                mode='metrics';require(v['selected_suite']=='diagnostic-control' and v['measurement_scope']=='uninstrumented control','control scope')
                require(len(v['plans'])==1,'control plan count')
                for p in v['plans']:require(p['expected_runs']==p['analysis_runs']==p['original_run_files']==12 and
                    not p['missing_original_runids'] and not p['missing_analysis_runids'],'original control inventory')
            else:mode='cpu';require(v['section']=='cpu','unexpected supplement')
        elif event=='condition':
            if mode=='metrics':conditions[v['c']]={'source_line':n,**v}
            else:
                require(not v['pairing_issues'],'CPU pairing issue');conditions[v['c']]=row(columns['condition'],v['v'])
        elif event=='identity':
            require(v['id'] not in identities,'duplicate identity');identities[v['id']]=v['value']
            require(v['records']==v['selected_records']==12,'identity records')
        elif event=='contract':
            require(v['id'] not in contracts,'duplicate contract');contracts[v['id']]={k:x for k,x in v.items() if k not in ('event','id')}
            flag_columns[v['id']]=columns['contract_flags']
        elif event=='run' and 'windows' in v:
            d=q.detailed_run(n,v,conditions[v['c']],columns)
            require(v['status'][3]==('valid' if d['parameters']['transport']=='urma' else 'not_requested'),'feature validation')
            for role,t in d['transport_lifetime'].items():
                t['rx_yield']=r.checked_yield(v['transport'][role]['rx_yield'],d['parameters'])
                b=t['batching'];c=t['lifetime_counters']
                t['ratios'].update(parts_per_gathered_WR=b['gathered_send_parts']/b['gathered_send_wrs'] if b['gathered_send_wrs'] else None,
                    bytes_per_gathered_WR=b['gathered_send_bytes']/b['gathered_send_wrs'] if b['gathered_send_wrs'] else None,
                    send_WR_per_CQE=c['send_wrs']/c['send_cqes'])
                t['distributions']={k:v['transport'][role]['batching'][k] for k in
                    ('histogram_upper_bounds','write_parts_histogram','accepted_post_wrs_histogram','send_gather_parts')}
                require(all(c[k]==0 for k in ANOMALIES),'transport anomaly')
            details.append(d)
        elif event=='summary':
            p=conditions[v['c']]['parameters'];arm=p['convergence_arm']
            require(v['eligible_runs']==v['runs']==3 and not any(v['missing_metric_counts']),'summary population')
            summaries[arm]={'source_line':n,'names':columns['summary'],'v':v['v']}
        elif event=='run' and 'v' in v:
            key=(v['c'],v['r']);require(key not in systems,'duplicate CPU run');meta=row(columns['run'],v['v'])
            require(meta['status']=='completed' and meta['transport_validation']=='valid' and meta['proc_parse_errors']==0,'CPU source status')
            systems[key]={'source_line':n,**meta,'condition':conditions[v['c']],'rows':defaultdict(list)}
        elif event in ('rpc','cohort','arrival','proc','resource','cpu_bounds','cpu_population'):
            data=row(columns[event],v['v']) if 'v' in v else {k:x for k,x in v.items() if k not in ('event','c','r','side')}
            systems[(v['c'],v['r'])]['rows'][event].append({'source_line':n,'side':v['side'],**data})
        elif event=='baseline_end':require(metric_page is None,'extra metric page');metric_page={'source_line':n,**v}
        elif event=='end':require(cpu_page is None,'extra CPU page');cpu_page={'source_line':n,**v}
        elif event=='convergence_print_end':require(print_end is None,'extra print end');print_end={'source_line':n,**v}
        elif event=='convergence_end':require(end is None,'extra workflow end');end={'source_line':n,**v}
    require(all(v is not None for v in (prepared,gate,metric_page,cpu_page,print_end,end)),'missing required terminal evidence')
    checked_pages(metric_page,cpu_page,print_end)
    require(end['capture_status']=='completed' and end['reporting_status']=='complete','workflow incomplete')
    require([p['process_pair_runs'] for p in plans]==[4,12] and [p['suite'] for p in plans]==['functional','diagnostic-control'],'new executed population')
    require(len(details)==len(systems)==12 and len(contracts)==4 and len(identities)==2,'detail population')
    roles={v['role']:v for v in identities.values()};checked_identity(prepared,gate,roles,old)
    by_id={d['run_id']:d for d in details};require(len(by_id)==12,'duplicate detailed run')
    order=sorted(details,key=lambda d:int(d['run_id'].split('-')[0]))
    require([(d['repeat_index'],d['parameters']['convergence_arm']) for d in order]==[(rep,arm) for rep in range(3) for arm in ARMS],'interleaved run order')
    groups={}
    for d in details:
        p=d['parameters'];arm=p['convergence_arm'];y.check_capacity_parameters(p)
        require(p['convergence_point']=='capacity-c64','unexpected capacity point')
        prior=old['groups']['reply-dispatch/capacity-c64/'+arm]['runs'][0]
        require(p==prior['parameters'],'old/new workload or capacity contract differs')
        c=contracts[d['contract']];require(c==old['contracts'][d['contract']],'old/new observed contract differs')
        require(c['timing']==dict(warmup_ms=2000,duration_ms=15000,drain_ms=5000),'timing contract')
        for role in ROLES:
            require(identities[d['identities'][role]]==roles[role],'run identity differs')
            flags=row(flag_columns[d['contract']],c[role]['flags'])
            require(not c[role]['ambiguous_flags'] and flags['io_threads']=='1' and (role!='server' or flags['cpu_threads']=='3'),'thread contract')
            memory=(d['actual_memory'] or {}).get(role,[]);require(p['transport']!='urma' or len(memory)==1,'actual memory missing')
            for m in memory:require(m['memory_mode']=='hugetlb' and m['hugepage_bytes']==2097152 and
                m['arena_mapped_bytes']==14680064 and m['connection_summary_records']==4,'actual mapped arena differs')
        require(d['measurement_profile']['layer']=='baseline','instrumented result mixed with control')
        groups.setdefault(arm,{'runs':[]})['runs'].append(d)
    require(set(groups)==set(ARMS),'arm population')
    for arm,g in groups.items():
        require([d['repeat_index'] for d in g['runs']]==[0,1,2],'repeat population')
        g['summary']=r.summarize(g['runs']);printed=summaries[arm]
        for name,value in zip(printed['names'],printed['v']):
            h=g['summary'][name];require(all(near(a,b) for a,b in zip(value,(h['median'],h['min'],h['max'],h['n']))),'printed metric summary differs')
        g['printed_summary_line']=printed['source_line']
        if g['runs'][0]['transport_lifetime']:
            g['mechanism_summary']={}
            for role in ROLES:
                base=g['runs'][0]['transport_lifetime'][role];summary={}
                for category in ('lifetime_counters','batching','ratios'):
                    summary.update({k:stats([d['transport_lifetime'][role][category][k] for d in g['runs']]) for k in base[category]})
                g['mechanism_summary'][role]=summary
    cpu={}
    for entry in systems.values():
        rid=entry['run_id'];require(rid in by_id and rid not in cpu,'CPU run identity')
        for k,v in entry['condition'].items():
            if v is not None and k in by_id[rid]['parameters']:require(v==by_id[rid]['parameters'][k],'CPU parameters differ')
        cpu[rid]=s.checked_cpu(entry,by_id[rid])
    comparisons={}
    for arm,g in groups.items():
        g['process_summary']=process_stats(g,cpu)
        oldg=old['groups']['reply-dispatch/capacity-c64/'+arm]
        comparisons['Y_to_AA/'+arm]=r.metric_comparison(oldg['summary'],g['summary'],
            'Earlier Y and later AA controls, same workload/resource/placement/boot, three repeats each, changed executable; not randomized A/B or single-function causal attribution.')
        before=process_stats(oldg,old['process_cpu'])
        comparisons['RSS_Y_to_AA/'+arm]={'scope':'Sampled process peak RSS, uninstrumented same workload/resource configuration. Includes provider/heap/library memory; not total memory capacity or registered arena allocation. Different run lifetimes and traffic.',
            'roles':{role:{'before_bytes':before[role]['rss_peak_sampled_bytes'],'after_bytes':g['process_summary'][role]['rss_peak_sampled_bytes'],
                'median_MiB':percent(before[role]['rss_peak_sampled_bytes']['median']/1048576,g['process_summary'][role]['rss_peak_sampled_bytes']['median']/1048576),
                'lifetime_minor_faults':{'before':before[role]['minor_faults'],'after':g['process_summary'][role]['minor_faults']}}
                for role in ROLES}}
    for suffix,label in (('','cpu'),('-evb','evb')):
        a=groups['tcp'+suffix];b=groups['gather8-spin8us-turn1'+suffix]
        comparisons['transport/'+label]=r.metric_comparison(a['summary'],b['summary'],
            'Same new executable, interleaved transports and three repeats; CPU and EVB are distinct service execution paths; closed-loop throughput differs, not equal-throughput total endpoint cost.')
        comparisons['transport/'+label]['median_client_CPU_partition_us']={metric:percent(a['summary'][metric]['median'],b['summary'][metric]['median']) for metric in
            ('client_cpu_us_per_rpc','client_user_us_per_rpc','client_system_us_per_rpc')}
        comparisons['transport/'+label]['median_partition_scope']='Each metric independently takes its median; user/system median deltas need not sum to total median delta.'
    for arm in ('tcp','gather8-spin8us-turn1'):
        comparisons['dispatch/'+arm]=r.metric_comparison(groups[arm]['summary'],groups[arm+'-evb']['summary'],
            'Same new executable, CPU to EVB short handler: changes dispatch, IO occupancy and batching; not a recommendation for long blocking handlers.')
    same_boot={role:roles[role]['boot_id']==next(v for v in old['identities'].values() if v['role']==role)['boot_id'] for role in ROLES}
    prior_stage={arm:z['groups']['app/capacity-c64/'+arm]['server_six_stage_mean_us'] for arm in ('tcp-evb','gather8-spin8us-turn1-evb')}
    return {'schema_version':1,'date':'2026-10-27','sources':[q.fingerprint(p) for p in (source,previous,z_path,HELPER,y.PROFILE_HELPER,y.HELPER,y.ht.HELPER,s.HELPER,r.HELPER)],
        'scope':'AA new descriptor candidate:4 functional byte checks+12 uninstrumented C64 CPU/EVB controls; prior31standard gate identity verified, not rerun. Terminal metrics/CPU summaries closed. No new app/record/OS/BPF.',
        'checks':{'new_standard_functional_pairs':0,'reused_standard_functional_pairs_identity_verified':31,'new_candidate_functional_pairs':4,'new_control_pairs':12,
            'new_app_pairs':0,'new_record_pairs':0,'new_process_pairs':16,'new_control_CPU_endpoints':24,'new_control_independent_conditions':4,
            'repeats_per_condition':3,'same_workload_and_resource_contract_as_Y':True,'same_endpoint_boot_ids_as_Y':same_boot,
            'new_binary_identity_verified_against_saved_functional_gate':True,'cross_host_business_window_alignment_verified':False,
            'performance_acceptance':'not_established_by_capture_or_printing'},
        'execution':{'prepared':prepared,'saved_functional_identity':gate,'plans':plans,'end':end,
            'print_pages':{'metrics':metric_page,'cpu':cpu_page,'end':print_end},
            'run_order':[{'run_id':d['run_id'],'repeat_index':d['repeat_index'],'arm':d['parameters']['convergence_arm']} for d in order]},
        'completeness':{'new_16_pairs':'completed_validated','selected_metrics_and_CPU_summary':'complete_no_omission_or_evidence_errors',
            'standard31':'identity_verified_from_saved_evidence_not_rerun','app_record_OS_BPF':'not_collected_in_AA',
            'server_same_business_window_CPU':'not_available_unverified_cross_host_clock_domain',
            'full_per_request_latency_partition':'not_available_in_new_AA_control;old_Z_same_request_server_partition_retained_with_old_SHA',
            'final_all_load_capacity_short_connections':'not_measured_on_new_candidate_in_this_log'},
        'identities':identities,'contracts':contracts,'contract_flag_columns':flag_columns,'groups':groups,'process_cpu':cpu,'comparisons':comparisons,
        'inherited_stage_evidence':{'source':'docs/fbthrift-analysis/evidence/20261027-z-results.json','binary_requirements':prepared['reference_binary_requirements'],
            'server_six_stage_mean_us':prior_stage,'scope':'Old Z EVB diagnostic mechanism evidence only; not remeasured on the new descriptor candidate. No subtraction from AA RTT and no proof the remaining stage gap is numerically unchanged.'},
        'limits':[
            'Measured candidate is tied to exact server/client SHA and saved31functional gate. Clean167b8c80 source checkout is observed server metadata, not proof of an independently captured build manifest; client source checkout absent.',
            'AA is closed-loop SEND64B/C64/K4 with short work0 CPU/EVB handlers. Four connections share a global64inflight limit; there is no per-connection16cap.',
            'Three repeats with nonoverlapping QPS ranges are a repeatable observed gap, not a confidence interval or equal-throughput cost measurement.',
            'Earlier Y and later AA keep contracts/bootids; descriptor-pool change plus associated runtime fix crossed versions. RSS decrease is observed, not an isolated per-allocation proof; throughput changes cannot all be assigned to descriptors.',
            'Proc RSS is sampled, not exact process maximum or total physical memory; HugeTLB registration remains14MiB per connection and is reported separately. No process-level pool change is claimed.',
            'Client getrusage window is approximate with measured offsets; process CPU/lifetime faults include warmup/drain. Server CPU cannot be normalized to client monotonic business boundaries.',
            'No new app, profile, thread, OS/BPF, device IRQ or CQ budget-hit distribution. Old Z has precise local server stage partitions, but this does not establish current per-request latency causality.',
            'Independent medians of total/user/system CPU do not add exactly. No old sampled self percentages are multiplied by new control CPU/RPC.',
            'Transport lifetime anomaly counters are zero in printed coverage; this does not prove no allocations, copies or waits in the whole RPC stack.',
            'New app/record absence is planned scope, not missing terminal pages; do not rerun these16pairs or full prior campaigns merely to print again.',
        ]}


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--check',action='store_true');args=parser.parse_args()
    data=json.dumps(analyze(),indent=2,ensure_ascii=False,allow_nan=False)+'\n'
    if args.check:require(OUTPUT.read_text()==data,'AA evidence differs');print('AA terminal evidence reproduced exactly')
    else:OUTPUT.write_text(data);print(OUTPUT.relative_to(ROOT))


if __name__=='__main__':main()
