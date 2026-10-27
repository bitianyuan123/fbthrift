#!/usr/bin/env python3
"""Verify the fixed AA known-defect baseline without querying or running target systems."""
import argparse
import hashlib
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[4]
EVIDENCE=ROOT/'docs/fbthrift-analysis/evidence/20261027-aa-results.json'
BASELINE=ROOT/'docs/fbthrift-analysis/baselines/fbthrift-urma-rpc-v1-known-defects.json'
EVIDENCE_SHA256='55ce42517d43183a5bb4b9d9cb004e197fc21c548c71b898c92c1cb91efa1a90'
ARMS=('tcp','gather8-spin8us-turn1','tcp-evb','gather8-spin8us-turn1-evb')


def require(value,message):
    if not value:raise ValueError(message)


def load_evidence(path=EVIDENCE):
    raw=Path(path).read_bytes()
    require(hashlib.sha256(raw).hexdigest()==EVIDENCE_SHA256,'AA source checksum differs from frozen evidence')
    return json.loads(raw)


def expected(evidence):
    """Derive only from frozen AA evidence and explicit, fixed baseline policy."""
    e=evidence['execution'];new=e['prepared']['binary_requirements'];checks=evidence['checks']
    require(checks['new_process_pairs']==16 and checks['new_control_pairs']==12 and
        checks['new_candidate_functional_pairs']==4 and checks['reused_standard_functional_pairs_identity_verified']==31,'AA population differs')
    require(e['print_pages']['end']['guidance']['summary_complete'],'AA printing incomplete')
    table={}
    for arm in ARMS:
        g=evidence['groups'][arm];d=g['runs'][0]
        require(len(g['runs'])==3 and all(v['measurement_profile']['layer']=='baseline' for v in g['runs']),'AA control population differs')
        table[arm]={'parameters':d['parameters'],'observed_contract_id':d['contract'],
            'actual_memory':d['actual_memory'],'metrics':g['summary'],'sampled_process_lifetime':g['process_summary'],
            'runs':[{'run_id':v['run_id'],'repeat_index':v['repeat_index'],'terminal_source_line':v['source_line']} for v in g['runs']]}
    old_sources={x['path']:x for x in evidence['sources']}
    source_names=('tmp_log/20261027/1235-005','docs/fbthrift-analysis/evidence/20261027-y-results.json',
        'docs/fbthrift-analysis/evidence/20261027-z-results.json')
    cpu=evidence['comparisons']['transport/cpu'];evb=evidence['comparisons']['transport/evb']
    return {'schema_version':1,'baseline_id':'fbthrift-urma-rpc-v1-known-defects-AA-20261027',
        'date':'2026-10-27','status':'frozen_with_known_defects','strict_performance_accepted':False,
        'decision_scope':'User authorized a first baseline with explicit defects when further causal progress is limited. This snapshot is a reproducible measured reference, not acceptance of the former no-significant-URMA-bottleneck objective.',
        'snapshot_policy':{'write_policy':'append_new_version_do_not_rewrite_this_AA_snapshot',
            'future_candidate_wins':'Create another versioned snapshot referencing AA; preserve AA executable hashes, measurements, defects and evidence hashes.',
            'latest_pointer_policy':'Any current/default pointer is maintained separately from this fixed snapshot.'},
        'source_evidence':{'path':str(EVIDENCE.relative_to(ROOT)),'sha256':EVIDENCE_SHA256,
            'supporting_sources':[old_sources[n] for n in source_names]},
        'artifact_identity':{'binary_sha256_requirements':new,
            'identity_scope':'Exact executable hashes observed in target logs and validated against the saved31functional gate. No claim that current Git HEAD equals either executable build source.',
            'observed_server_checkout':next(v for v in evidence['identities'].values() if v['role']=='server')['repositories'],
            'observed_checkout_scope':'Captured server working-tree metadata only; no independently captured build manifest or client source checkout.',
            'endpoint_inventory':evidence['identities']},
        'measured_scope':{'transport':'TCP comparison and URMA SEND','payload_bytes':64,'request_response':'64B short serialize_cpu or serialize_evb; work=0',
            'global_inflight':64,'connections':4,'connection_assignment':'round_robin; no hard16inflight limit per connection',
            'load_model':'closed_loop','client_io_threads':1,'server_io_threads':1,'server_cpu_threads_configured':3,
            'measure_ms':15000,'warmup_ms':2000,'drain_budget_ms':5000,'repeats_per_condition':3,
            'experimental_order':e['run_order'],'contracts':evidence['contracts'],
            'contract_flag_columns':evidence['contract_flag_columns'],
            'scope_limit':'This is the measured C64/K4/SEND64 scope. It does not certify all RPC workloads, all transport modes, full-mesh scaling or hardware limits.'},
        'functional_and_capture_evidence':{'saved_standard_functional_pairs_identity_verified':31,'new_byte_validation_pairs':4,'new_control_pairs':12,
            'new_total_pairs':16,'saved_gate_not_rerun':True,'new_byte_validation_plan':e['plans'][0],
            'saved_gate_identity':e['saved_functional_identity'],
            'full_functional_matrix_on_current_new_candidate':'31saved standard pairs plus4new byte checks verified; not a new all-performance-load or resource-exhaustion matrix',
            'terminal_metric_pages_complete':True,'terminal_CPU_pages_complete':True,'evidence_errors':0},
        'control_table':table,
        'transport_comparisons':{'cpu':cpu,'evb':evb},
        'descriptor_memory_validation':{'status':'observed_RSS_reduction_on_new_candidate',
            'CPU':evidence['comparisons']['RSS_Y_to_AA/gather8-spin8us-turn1'],
            'EVB':evidence['comparisons']['RSS_Y_to_AA/gather8-spin8us-turn1-evb'],
            'registered_arena_bytes_per_URMA_connection':14680064,
            'scope':'Sampled peak RSS drops about256MiB per endpoint in comparable Y/AA controls. Registered arena resources remain unchanged; RSS is not exact peak or complete physical-memory accounting.'},
        'historical_diagnostics':{'evidence_path':'docs/fbthrift-analysis/evidence/20261027-z-results.json',
            'sha256':old_sources['docs/fbthrift-analysis/evidence/20261027-z-results.json']['sha256'],
            'old_binary_sha256_requirements':e['prepared']['reference_binary_requirements'],
            'timings_measured_on_this_baseline':False,'new_app_pairs':0,'new_record_pairs':0,
            'use':'Old Z same-request server partitions locate a write/flush/completion hypothesis; never present their timings as AA measurements or subtract them from AA RTT.'},
        'known_defects':[
            {'id':'KD01','scope':'C64/K4 SEND64 serialize_evb','status':'accepted_known_defect_in_this_reference;not_closed',
                'finding':'URMA throughput lower and client user CPU/RPC higher than TCP.',
                'QPS_change_percent':evb['metrics']['qps']['change_percent'],
                'mean_RTT_change_percent':evb['metrics']['mean_us']['change_percent'],
                'client_CPU_per_RPC_change_percent':evb['metrics']['client_cpu_us_per_rpc']['change_percent'],
                'causality':'Write/flush callback arrangement and user-side transport work remain candidates; current evidence does not partition their causal contributions.'},
            {'id':'KD02','scope':'C64/K4 SEND64 serialize_cpu','status':'accepted_known_defect_in_this_reference;not_closed',
                'finding':'Throughput and average RTT improve versus TCP, but client CPU/RPC remains substantially higher.',
                'QPS_change_percent':cpu['metrics']['qps']['change_percent'],
                'client_CPU_per_RPC_change_percent':cpu['metrics']['client_cpu_us_per_rpc']['change_percent'],
                'causality':'Additional user and system work is measured; empty polls/timers/context switches are observations, not a complete causal latency decomposition.'},
            {'id':'KD03','scope':'latency and cost attribution','status':'known_evidence_limit',
                'finding':'AA has no new per-request app partition, record or BPF. Server same-business-window CPU/RPC and equal-throughput total endpoint cost are not established.',
                'restriction':'Do not assert all major URMA bottlenecks are gone or that device saturation has been reached.'}],
        'outside_measured_scope':[
            {'scope':'C1 low-concurrency CPU budget','status':'not_revalidated_on_this_candidate','restriction':'Historical results do not establish current low-concurrency power/CPU cost.'},
            {'scope':'large payload and WRITE_IMM/READ','status':'not_revalidated_performance_on_this_candidate','restriction':'Functional gate evidence is not current all-load performance evidence.'},
            {'scope':'large connection counts/full mesh/short connections','status':'not_certified_by_C64_K4_controls','restriction':'No blanket process-pool scaling, connection latency or segment-cache claim.'},
            {'scope':'SDK/provider/IRQ variability and long-tail repeatability','status':'not_resolved_by_three_short_control_repeats','restriction':'No hardware performance ceiling or long-term tail bound claimed.'}],
        'finite_optional_promotion':{'status':'one_candidate_pending_target_validation',
            'candidate':'server_shared_timer_dispatch_limit_16_to_1','candidate_budget':1,
            'measurement_change':'Server dispatch batch limit1; client remains16; compare to unchanged AA16/16 behavior.',
            'prior_budget_scope':'16 is the reviewed prior dispatcher default; it was not printed as an AA runtime knob.',
            'mechanism':'Allow EventBase/WriteBatcher flush scheduling between connection-owner callbacks.',
            'decision':'Run the one predefined candidate comparison, validate function and repeated performance, then keep or revert once. Do not start an unbounded sequence of new knobs.',
            'numeric_gate':'Use the predeclared candidate guide/report thresholds; no benefit is presumed by this snapshot.',
            'on_failure_or_inconclusive':'Retain this AA known-defect baseline and record the candidate result separately.',
            'on_success':'Publish a separate versioned candidate baseline with its own executable/evidence hashes; do not rewrite AA.',
            'strict_goal':'A candidate gain alone does not set strict_performance_accepted=true.'}}


def validate(snapshot,evidence=None):
    evidence=load_evidence() if evidence is None else evidence
    require(snapshot.get('strict_performance_accepted') is False,'known-defect baseline cannot be promoted to strict acceptance')
    require(snapshot.get('status')=='frozen_with_known_defects','baseline status changed')
    require(snapshot.get('source_evidence',{}).get('sha256')==EVIDENCE_SHA256,'baseline source checksum mismatch')
    target=expected(evidence)
    require(snapshot.get('artifact_identity',{}).get('binary_sha256_requirements')==target['artifact_identity']['binary_sha256_requirements'],'baseline executable hash mismatch')
    require(snapshot.get('historical_diagnostics',{}).get('timings_measured_on_this_baseline') is False,'old timing promoted to new measurement')
    require(snapshot==target,'fixed AA snapshot differs from its evidence-derived contents or scope')
    return {'status':'valid','baseline_id':snapshot['baseline_id'],'strict_performance_accepted':False,
        'evidence_sha256':EVIDENCE_SHA256,'note':'Checksum and contract validation only; no target workload and no performance acceptance upgrade.'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check',action='store_true',help='Check the saved AA snapshot (the default).')
    args=parser.parse_args()
    print(json.dumps(validate(json.loads(BASELINE.read_text())),ensure_ascii=False))


if __name__=='__main__':main()
