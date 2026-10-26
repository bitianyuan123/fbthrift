from pathlib import Path
import concurrent.futures, hashlib, json, os, shutil, subprocess, time
old=Path('/tmp/fbthrift-k-continuation-20261026')
new=Path('/tmp/fbthrift-t-shared-timer-20261026')
source=Path('/root/redis_dev/fbthrift/thrift/transport/urmalab')
shutil.copytree(source,new/'snapshot',dirs_exist_ok=True)
mode='release'
(new/mode/'bin').mkdir(parents=True,exist_ok=True)
commands=json.loads((old/mode/'commands.json').read_text())
for c in commands.values():
    c['argv']=[a.replace(str(old),str(new)) for a in c['argv']]
(new/mode/'commands.json').write_text(json.dumps(commands,indent=2)+'\n')
def run(name):
    c=commands[name]
    start=time.monotonic()
    r=subprocess.run(c['argv'],cwd=c['cwd'],text=True,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=180)
    log=new/mode/(name+'.log')
    log.write_text(r.stdout)
    return dict(name=name,returncode=r.returncode,seconds=time.monotonic()-start,log=str(log))
results={'compiler':subprocess.check_output(['/usr/bin/clang++-19','--version'],text=True).splitlines()[0],
    'source_sha256':{str(p.relative_to(new/'snapshot')):hashlib.sha256(p.read_bytes()).hexdigest() for p in (new/'snapshot').rglob('*') if p.is_file()},
    'commands':str(new/mode/'commands.json')}
with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
    results['compile']=list(ex.map(run,[k for k in commands if k!='link']))
print('compile',[(r['name'],r['returncode']) for r in results['compile']],flush=True)
if not any(r['returncode'] for r in results['compile']):
    results['link']=run('link')
    print('link',results['link']['returncode'],flush=True)
    if not results['link']['returncode']:
        env=dict(os.environ,ASAN_OPTIONS='detect_leaks=0:abort_on_error=1',UBSAN_OPTIONS='halt_on_error=1:print_stacktrace=1')
        start=time.monotonic()
        argv=[str(new/mode/'bin/urmalab_transport_test')]
        r=subprocess.run(argv,text=True,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,env=env,timeout=60)
        (new/mode/'test.log').write_text(r.stdout)
        results['test']={'argv':argv,'returncode':r.returncode,'seconds':time.monotonic()-start,'output':r.stdout,'environment':{'ASAN_OPTIONS':env['ASAN_OPTIONS'],'UBSAN_OPTIONS':env['UBSAN_OPTIONS']}}
        print('test',r.returncode,r.stdout,flush=True)
(new/'validation-release.json').write_text(json.dumps(results,indent=2)+'\n')
if results.get('test',{}).get('returncode')!=0: raise SystemExit(1)
