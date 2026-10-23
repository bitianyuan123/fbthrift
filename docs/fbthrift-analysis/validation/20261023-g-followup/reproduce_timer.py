#!/usr/bin/env python3
"""Reproduce six G3 controls from returned terminal text; no target operations."""
import argparse
import hashlib,json,statistics as st
from pathlib import Path
ROOT=Path(__file__).resolve().parents[4]
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--output',type=Path,required=True)
args=parser.parse_args()
log=ROOT/'tmp_log/20261023/1500-015'
raw=[]; expanded=[];columns={};section=None
for line,text in enumerate(log.read_text().splitlines(),1):
 if line<1293:continue
 try:d=json.loads(text)
 except ValueError:continue
 raw.append({'line':line,'data':d})
 event=d.get('event')
 if event=='scope':columns=d['columns'];section=d['section']
 if event in columns and 'v'in d:
  expanded.append({**{k:v for k,v in d.items() if k!='v'},'line':line,'section':section,'values':dict(zip(columns[event],d['v']))})
def get(c,r,e,side=None,section=None):
 return next(x for x in expanded if x.get('c')==c and x.get('r')==r and x['event']==e and (side is None or x.get('side')==side) and (section is None or x['section']==section))
runs=[]
for c,mode in enumerate(['adaptive','busy']):
 for r in range(3):
  run=get(c,r,'run',section='cpu');rpc=get(c,r,'rpc',section='cpu'); cohort=get(c,r,'cohort',section='cpu');arrival=get(c,r,'arrival',section='cpu')
  item={'mode':mode,'ordinal':r,'run':run,'rpc':rpc,'cohort':cohort,'arrival':arrival,'roles':{}}
  for side in ['client','server']:
   role={e:get(c,r,e,side) for e in ['proc','cpu_bounds','transport','poll_policy','transport_population','thread_population']}
   role['resource']=get(c,r,'resource',side) if side=='client' else None
   role['top_threads']=[x for x in expanded if x.get('c')==c and x.get('r')==r and x['event']=='thread' and x.get('side')==side and x['values']['cpu_seconds']>1]
   p=role['poll_policy']['values'];t=role['transport']['values']
   role['derived_same_lifetime_counter_ratios']={'timer_request_average_us':p['requested_timer_ns']/p['timer_waits']/1000 if p['timer_waits'] else None,'observed_timer_lateness_mean_us':t['poll_timer_wake_late_ns']/t['poll_timer_wake_count']/1000 if t['poll_timer_wake_count'] else None,'provider_polls_per_observed_cqe':t['poll_calls']/(t['send_cqes']+t['receive_cqes']),'progress_empty_fraction':p['empty_polls']/p['poll_calls'],'send_wrs_per_post_call':t['send_wrs']/t['post_calls']}
   item['roles'][side]=role
  runs.append(item)
summary={}
for mode in ['adaptive','busy']:
 rr=[r for r in runs if r['mode']==mode]
 fields={k:[r['rpc']['values'][k] for r in rr] for k in ['successful_rpc_per_second','mean_ns','p99_ns','max_ns']}
 fields['client_cpu_us_per_rpc']=[r['roles']['client']['resource']['values']['cpu_seconds_per_successful_rpc']*1e6 for r in rr]
 for side in ['client','server']:
  fields[side+'_process_lifetime_average_cores']=[r['roles'][side]['proc']['values']['average_cpu_cores'] for r in rr]
  fields[side+'_provider_polls_lifetime']=[r['roles'][side]['transport']['values']['poll_calls'] for r in rr]
 summary[mode]={k:{'min':min(v),'median':st.median(v),'max':max(v)} for k,v in fields.items()}
change={k:100*(summary['busy'][k]['median']/summary['adaptive'][k]['median']-1) for k in summary['adaptive']}
result={'schema_version':1,'source':str(log.relative_to(ROOT)),'source_sha256':hashlib.sha256(log.read_bytes()).hexdigest(),'scope':'G3 six new controls only; original line numbers; no new target operations','identity':[r for r in raw if r['data'].get('event') in ['identity_group','identity_end']],'completion':[r for r in raw if r['data'].get('event')=='focused_end'],'runs':runs,'summary':summary,'busy_change_percent_from_medians':change,
'limitations':['p99 is histogram bucket upper bound; per-run max did not monotonically improve.','RPC QPS uses fixed15s success window; latency/cohort includes initiated requests completed during drain; counts differ by up to59.','Client resource endpoints are 53.8..58.8us after app boundaries, reads2.6..5.81us; approximate window. Separate proc CPU bounds use ~0.50..0.63s boundary gaps with .02s quantization allowance.','Server same-RPC-window CPU unavailable because separate monotonic domains; lifetime proc averages include warmup/drain and cannot be normalized by15s RPC count.','Transport/policy are connection-lifetime sums over4 connections, not only15s; no division by RPC count. Requested timer sums overlap/cancel and are not sleep or RTT.','Threads include first/last sampled lifetime, not full process window; server19threads only16printed,3 omitted perrun, client10all.','New G3 has no app/PMU/record/BPF/OS section. G2 saved89bd profiles are not a759 busy profiles. Binary SHA matches per-role all6, server a759clean; client no repository record.','Registration count4 perendpoint and zero adaptercopy/poolmiss/error do not prove complete process zero-copy/zero-allocation or hardware registration count.','No processpool retirement acceptance inferred from data-path completed controls.'],
'hypotheses':[{'claim':'Timer-backed adaptive scheduling materially limits this SEND64B C64K4 throughput compared with bounded busy mode.','evidence':'Same binary within six runs, no overlap of QPS/mean/p99 ranges; busy removes timer while maintaining same preset owner-turn budgets.','limits':'Cannot isolate timer syscall cost vs request delay vs batching/loop scheduling. Per-thread process CPU not whole machine saturation.'},{'claim':'Lower adaptive idle timer cap is a justified next experiment; it is not yet the best parameter.','candidate':{'poll_mode':'adaptive','idle_fallback':'timer','idle_poll_min_ns':10000,'idle_poll_max_ns':10000,'active_spin_ns':50000,'min_spin_ns':8000,'polls_per_turn':8,'poll_turn_ns':25000},'baseline_max_ns':1000000,'protocol':'same saved condition/hosts/window; both endpoints max only;3baseline+3candidate randomized; retain policy/CPU/thread printing','falsifier':'If request mean caps at10us but latency/QPS remain adaptive range, exponential delay cap alone does not explain busy gain; investigate wake lateness/owner scheduling via one optional profile, not assert DMA/SDK rootcause.'}]}
out=args.output;out.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
print(json.dumps({'path':str(out),'summary':summary,'change_percent':change},indent=2))
