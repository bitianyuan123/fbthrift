import hashlib,json,pathlib,socket,subprocess,sys,time
root=pathlib.Path('/root/redis_dev/fbthrift')
bindir=pathlib.Path('/root/redis_dev/.build-fbthrift-lab/build/bin')
out=pathlib.Path('/tmp/fbthrift-s-tcp-submit-smoke');out.mkdir(exist_ok=True)
sys.path.insert(0,str(root/'tools/fbthrift-lab'));import stage_evidence
sys.path.insert(0,str(root/'thrift/benchmark/transport_lab'));import smoke_test
sock=socket.socket();sock.bind(('127.0.0.1',0));port=sock.getsockname()[1];sock.close()
ready=out/'ready.json';ready.unlink(missing_ok=True)
server=[str(bindir/'fbthrift_transport_lab_server'),f'--port={port}','--io_threads=1','--cpu_threads=3','--sample_every=1000','--observer_records=4096','--profile_every=0','--scheduler_sample_every=0','--verify_request','--max_request_bytes=65536','--max_response_bytes=65536',f'--ready_file={ready}',f'--output={out / "server.jsonl"}','--run_id=s-submit-local']
client=[str(bindir/'fbthrift_transport_lab_client'),f'--port={port}','--method=serialize_cpu','--request_bytes=64','--response_bytes=64','--work_iterations=0','--io_threads=1','--connections=4','--inflight=64','--warmup_ms=100','--duration_ms=1000','--timeout_ms=2000','--sample_every=1000','--verify_payload',f'--output={out / "client.jsonl"}','--run_id=s-submit-local']
hashes={role:hashlib.sha256(pathlib.Path(argv[0]).read_bytes()).hexdigest() for role,argv in [('server',server),('client',client)]}
with (out/'server.stderr').open('w') as err:
 p=subprocess.Popen(server,stdout=err,stderr=subprocess.STDOUT)
 try:
  deadline=time.monotonic()+20
  while not ready.exists():
   if p.poll() is not None: raise RuntimeError('server exited before ready')
   if time.monotonic()>deadline: raise TimeoutError('ready timeout')
   time.sleep(.02)
  with (out/'client.stderr').open('w') as cerr:
   result=subprocess.run(client,stdout=cerr,stderr=subprocess.STDOUT,timeout=20)
  assert result.returncode==0,result.returncode
 finally:
  if p.poll() is None:p.terminate()
  try:p.wait(timeout=10)
  except subprocess.TimeoutExpired:p.kill();p.wait();raise
assert p.returncode==0,p.returncode
client_summary=smoke_test.validate(out/'client.jsonl')
assert client_summary['cohort']['success']>0 and client_summary['cohort']['error']==0
rows=[json.loads(s) for s in (out/'server.jsonl').read_text().splitlines() if s.strip()]
smoke_test.validate_server_transports(rows)
value=stage_evidence.server_summary(rows)
assert value['status']=='valid',value
assert value['raw_samples']>10,value['raw_samples']
for name in ('process_split','write_split'):
 assert value[name]['status']=='valid',value[name]
 assert value[name]['partition_sum_check']=='valid'
 assert value[name]['coverage_check']=='valid'
 assert value[name]['counts']==dict(valid_samples=value['raw_samples'],missing=0,invalid=0,excluded_invalid_base=0)
raw=[r for r in rows if r.get('record_type')=='server_stage_sample']
for r in raw:
 sequence=[r[k] for k in ('read_end_ns','process_begin_ns','reply_ready_ns','process_end_ns','write_begin_ns','write_submitted_ns','write_end_ns')]
 assert sequence==sorted(sequence) and min(sequence)>0,r
 assert sum(b-a for a,b in zip(sequence,sequence[1:]))==sequence[-1]-sequence[0]
summary={'status':'passed','scope':'local real TCP C64 K4 one-second instrumentation wiring test; not target performance', 'binary_sha256':hashes,'server_argv':server,'client_argv':client,'server_exit':p.returncode,'client_exit':result.returncode,'successful_rpc':client_summary['cohort']['success'],'sampled_client':client_summary['client_stages']['valid_samples'],'server_local':value,'same_sample_full_partition':'six adjacent intervals using replyReady and writeSubmitted validated per raw retained request'}
(out/'validation.json').write_text(json.dumps(summary,indent=2)+'\n')
print(json.dumps({'status':'passed','success':summary['successful_rpc'],'client_samples':summary['sampled_client'],'server_samples':value['raw_samples'],'process_split':value['process_split']['status'],'write_split':value['write_split']['status'],'path':str(out/'validation.json')}))
