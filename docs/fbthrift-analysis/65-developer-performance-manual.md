# 开发者手工构建、双机运行与性能观察

本页供后续修改代码、增加负载或定位瓶颈时使用。**第一版已经定版，不要求现在执行下列构建、测试或采集。**
交付结论见[62](62-20261027-ab-final-baseline.md)，已选定制品及缺陷见[最终清单](baselines/fbthrift-urma-rpc-v1-final.json)，当前只读核验入口见[19.AB](19-performance-diagnostics-workflow.md#ab-finalized)。

AA选定server SHA为`353e45756a82359474f6a63867733a6d53562c3da79bb249b3ba46b8b3331b96`，client SHA为`05486757b6d4f3f3cc49d8ee3c20b73cd7448bf33b0f5a2936dffd681360e45f`。
1325最后实验使用另两个制品，server预算1因P99恶化被拒绝。当前checkout重新构建得到的是**新实验制品**；不能因分支名、Git HEAD或命令相同就称其为AA。
本页不覆盖原`/home/bty/dev_fbthrift/install`、AA备份、原始结果或运行中的工具目录。

## 1. 先确定要运行哪一层

|操作|回答的问题|不会证明的事项|
|---|---|---|
|构建、软件测试、TCP smoke|依赖、代码和本机基本功能是否可用|URMA硬件和双机性能|
|双机功能，逐字节校验开启|实际TCP/URMA、内容和关闭流程是否正确|无采样性能|
|control|同负载、同制品、同资源下的吞吐、RTT、CPU/RPC|具体函数耗时、纯网络时延|
|app|同服请求阶段、codec、executor、EventBase与样本覆盖|跨机同请求因果链|
|perf-stat|选定事件的计数、任务CPU及PMU覆盖|函数调用链|
|perf-record|on-CPU样本、self/children、调用链及线程归属|等待时间、逐RPC精确CPU|
|BPF syscall/offcpu|系统调用墙钟分布、离核运行和runnable等待|无栈/FD证据时的具体锁或连接归因|

这些层应分开运行。改动引入的新测量不更改AA历史结果。perf/BPF运行中的业务读数用于估计采集扰动，不填进control三重复。

## 2. 依赖与在线/离线边界

真实入口是[build.py](../../tools/fbthrift-build/build.py)，固定源码来自[github_hashes](../../build/deps/github_hashes)。完整准备规则见[构建参考](../../tools/fbthrift-build/README.md)。

|依赖|本次源码固定提交前12位|作用|
|---|---|---|
|Folly|`c517b06a4bfc`|EventBase、CPU/IO线程池、IOBuf、Future、同步及异步socket|
|Fizz|`7924cf1d5ecd`|TLS相关构建依赖；本实验明文连接并不因此启用TLS|
|Wangle|`16e660e4c1df`|接入、连接管理等网络设施|
|mvfst|`473f490101e2`|RPC构建依赖中的QUIC支持；本实验数据面不使用QUIC|

构建机需要CMake≥3.24、Ninja、C/C++编译器和C++20标准库。当前已用过ARM64 Clang17；脚本仍会实际检查coroutine、concepts、span、ranges及链接能力，不能只看版本号。
依赖解包需要`tarfile.data_filter`，即Python3.12+或带相应安全回移的版本；lab分析工具本身主要使用Python标准库。

基础开发库包括Boost context/filesystem/program_options/regex、FastFloat、fmt、gflags、glog、libevent、OpenSSL、ZLIB、Zstd、xxhash、libsodium及Linux线程/atomic支持。发行版包名不同，以CMake实际查找结果为准。
Google Benchmark只在`ProtocolBench`/`--benchmarks`开启时需要；普通TransportLab不需要。LibUring查找和Folly头文件能力同时由工程关闭，当前使用libevent路径。不要重新启用头文件分支却漏链接库。

`build.py --offline`只禁止该脚本下载四份固定源码。Folly/fbthrift的CMake后备依赖及外部构建仍可能尝试联网。
完整离线环境还须预装与目标架构/发行版匹配的工具链和开发库，或通过`CMAKE_PREFIX_PATH`提供；四个tar包并不等于完整离线SDK。
不要将另一主机的`CMakeCache.txt`、动态库或编译目录当成依赖安装包。

## 3. 隔离构建、IDL生成及应用测试

以下构建在**server1**执行。先选一份专用源码checkout；示例路径需要在两机保持一致。这里不假设当前源码能重建出AA相同SHA。

```bash
# 已有专用实验checkout后执行；不要把LAB_SRC指向活动采集的checkout。
set -euo pipefail
export LAB_SRC=/home/bty/fbthrift_experiments/dev-src
export LAB_WORK=/home/bty/fbthrift_experiments/build-native-001
export LAB_INSTALL=/home/bty/fbthrift_experiments/install-native-001
export LAB_RUN=/home/bty/fbthrift_experiments/run-native-001
cd "$LAB_SRC"
test ! -e "$LAB_WORK"
test ! -e "$LAB_INSTALL"
test ! -e "$LAB_RUN"
mkdir -p "$LAB_RUN"
unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
```

在线准备只下载/解包源码，不编译：

```bash
python3 -B tools/fbthrift-build/build.py --work "$LAB_WORK" --prepare-only
```

离线准备是上一条的替代，不必两条都跑。缓存路径应含四份`name-完整提交.tar.gz`：

```bash
python3 -B tools/fbthrift-build/build.py --work "$LAB_WORK" \
  --prepare-only --offline \
  --dependency-cache /home/bty/fbthrift_dependency_archives
```

在线机器可以用`bundle.py --work "$LAB_WORK" --output /新路径/source.tar.gz`生成源码及依赖归档包，输出必须尚不存在；包和`.sha256`一起传入测试环境。
它不包含系统开发包、驱动、设备配置或运行库。导入归档与安装系统开发依赖是两个动作。

配置Native构建：

```bash
python3 -B tools/fbthrift-build/build.py --work "$LAB_WORK" \
  --lab --urma --urma-include /usr/include/ub/umdk/urma \
  --compiler clang++-17 --c-compiler clang-17 --linker default \
  --offline --configure-only
```

目标机编译器可能叫`clang++`/`clang`，应先用`command -v`核对后替换两个名称。若切换编译器，使用新`LAB_WORK`；不要改旧缓存。
TCP-only配置去掉`--urma`和`--urma-include`，同样使用独立工作目录；公平比较通常用同一份Native应用在运行时选择TCP或URMA。
URMA provider通过`dlopen`加载运行库，构建时`--urma-include`不是运行时`--urma_library`；两者要与部署的SDK匹配。

构建依赖关系是：

```text
Folly/Fizz/Wangle/mvfst + Thrift compiler
  ├─ thriftcpp2
  └─ TransportLab.thrift --gen cpp2
       └─ fbthrift_transport_lab_idl
            ├─ fbthrift_transport_lab_server
            └─ fbthrift_transport_lab_client
                 + fbthrift_urma_rpc / Core / Native / AsyncTransport（THRIFT_URMA=ON）
```

可按层查看真实构建：

```bash
cmake --build "$LAB_WORK/build" --parallel 2 --target thriftcpp2
cmake --build "$LAB_WORK/build" --parallel 2 --target fbthrift_transport_lab_idl
cmake --build "$LAB_WORK/build" --parallel 2 \
  --target fbthrift_transport_lab_server fbthrift_transport_lab_client
```

[TransportLab.thrift](../../thrift/benchmark/transport_lab/TransportLab.thrift)定义普通binary和IOBuf两类数据，以及工作线程方法（`serializeCpu`）和事件线程方法（`serializeEvb`）。
后者通过`@cpp.ProcessInEbThreadUnsafe`在Folly EventBase事件循环线程内执行；方法名中的Evb不表示额外线程池。
[CMakeLists.txt](../../thrift/benchmark/transport_lab/CMakeLists.txt)调用`thrift_generate`；[ThriftLibrary.cmake](../../thrift/cmake/ThriftLibrary.cmake)把编译器目标、include和IDL文件列为生成依赖。
生成目录在构建树对应的`thrift/benchmark/transport_lab/gen-cpp2/`。不需要下载另一版`thrift`命令，也不要编辑生成代码替代IDL修改。
payload由client/server运行时产生，并不是把测试数据提前序列化进可执行文件。

上面直接调用CMake不会刷新`completed-build.json`。需要可追溯实验制品时，用同一选项完成构建脚本；默认`--lab`实际选择8个目标：两个应用和6个软件测试。

```bash
python3 -B tools/fbthrift-build/build.py --work "$LAB_WORK" \
  --lab --urma --urma-include /usr/include/ub/umdk/urma \
  --compiler clang++-17 --c-compiler clang-17 --linker default \
  --offline --jobs 2

for LAB_TEST in fbthrift_transport_lab_histogram_test \
  fbthrift_response_factory_test fbthrift_tcp_tx_buffer_pool_test \
  fbthrift_transport_lab_client_stage_test \
  fbthrift_transport_lab_request_sampling_test \
  fbthrift_transport_lab_reply_timestamp_test; do
  "$LAB_WORK/build/bin/$LAB_TEST"
done

python3 -B thrift/benchmark/transport_lab/smoke_test.py \
  --bin-dir "$LAB_WORK/build/bin" --artifacts "$LAB_RUN/tcp-smoke"
```

软件测试结束即退出；smoke在本机启动短时TCP进程，结果放入所给目录。它不是完整31项双机功能门禁。
Core/Native假设备状态机、注册池和关闭测试的独立构建见[32](32-independent-urma-sdk.md)及[SDK](../../thrift/transport/urmalab/SDK.md)；假设备通过不能代替真实设备测试。
`--target ProtocolBench`会启用Google Benchmark，适合协议编码微基准；不能用它的单机codec结果代替RPC端到端吞吐。

脚本设置`CMAKE_SKIP_INSTALL_RULES=ON`。下面只保存独立实验可执行文件和身份，**不是安装一个通用fbthrift开发包**：

```bash
mkdir -p "$LAB_INSTALL/bin" "$LAB_INSTALL/metadata"
install -m 755 "$LAB_WORK/build/bin/fbthrift_transport_lab_server" "$LAB_INSTALL/bin/"
install -m 755 "$LAB_WORK/build/bin/fbthrift_transport_lab_client" "$LAB_INSTALL/bin/"
cp "$LAB_WORK/build-manifest.json" "$LAB_WORK/completed-build.json" "$LAB_INSTALL/metadata/"
sha256sum "$LAB_INSTALL/bin/"fbthrift_transport_lab_*
ldd "$LAB_INSTALL/bin/fbthrift_transport_lab_client"
```

默认请求编译参数为`-O2 -g1 -DNDEBUG -fno-omit-frame-pointer`；依赖可能追加参数，以`compile_commands.json`为准。
改变优化、调试信息或frame pointer后就是新制品，需与相同构建策略的对照比较。`-g1`不保证每个内联函数有完整调试信息。

在agent1创建同名独立`LAB_SRC`及`LAB_INSTALL`，复制本次应用和匹配工具源码；不能覆盖活动任务的agent脚本。
两机须是兼容的架构/运行环境，分别记录`ldd`、可执行文件SHA、`/usr/lib64/liburma.so`实际链接目标及SDK/provider版本。运行库路径相同不证明内容相同。
runner内含从agent1到server1控制器的结果取回；测试网络内部必须允许该SSH流量。禁止的是把测试文件传出受限环境时，可在server1打印下文摘要。

## 4. benchmark的负载与线程语义

依据：[client.cpp](../../thrift/benchmark/transport_lab/client.cpp)、[server.cpp](../../thrift/benchmark/transport_lab/server.cpp)、[测量参考](../../thrift/benchmark/transport_lab/measurement-reference.md)。

|参数|实际含义|
|---|---|
|client `io_threads`|EventBase工作线程数；每个线程持有自己的连接/请求槽|
|`connections=K`|进程总Rocket连接数；按线程分配，连接在窗口内复用|
|`inflight=C`|进程总在途上限；不是每连接C，也不是每连接固定C/K|
|`closed_loop`|槽位完成后经后续EventBase轮次再发；异步callback驱动，`rate_rps=0`|
|`open_loop`|按全局`rate_rps`安排到达；达到在途上限或生成器迟到时记录丢弃，不等同闭环|
|`serialize_cpu`|普通binary/std::string编码路径，handler走CPU执行路径|
|`serialize_evb`|同类数据，IDL注解让handler在EventBase执行；不能把长计算放这里而仍期待IO无阻塞|
|`echo_*`|IDL Buffer映射IOBuf；`shared`与`serialize_copy`具有不同输入内存/编码合同|
|`noop_*`|框架空业务参照，不代表真实序列化负载|
|`work_iterations`|handler整数计算工作量；0也仍有框架、编码、内存和传输工作|
|`connection_rounds`|同进程多次connect/load/drain/close；建链与关闭必须单独统计|

client要求`connections >= io_threads`且`inflight >= io_threads`。CPU方法并不意味着客户端同步逐个等待；C=1也仍使用异步RPC。
server配置`cpu_threads=3`不代表进程只有3个线程；IO、资源池及provider/退役线程也消耗CPU。事件线程方法下空闲的CPU工作线程池不能计作有效业务并行度。
client主控制线程的等待与IO线程的异步推进应区分。futex、eventfd、epoll、timerfd的名称不能单独确定某段业务开销归属。

```cpp
// 负载语义示意，实际实现见client.cpp；不是额外API。
for (worker : io_workers) {
  worker.connections = distribute(K);
  worker.slots = distribute(C);
  on_completion(slot) { record_result(); schedule_next_eventbase_turn(slot); }
}
// QPS用窗口完成数；latency用窗口内发起并在drain中完成的请求cohort。
```

## 5. 直接手工启动server/client

这一节用于看清两个进程的启动、ready、请求及关闭；不自动产生runner的`run.json`、主机身份和proc快照。
需要完整可比较证据时用下一节的JSON计划，不要把手工stdout伪装成标准结果目录。

两机均先设置前面的`LAB_SRC/LAB_INSTALL/LAB_RUN`；为每次运行创建**不存在的新目录**。示例是SEND64B/C64/K4、预算16，不是重新执行AB候选。
以下公共参数在**两机各自的Bash终端**定义；`LAB_TRANSPORT=tcp`和`urma`分开执行并更换`LAB_CASE`目录：

```bash
LAB_TRANSPORT=urma
LAB_CASE="$LAB_RUN/manual-urma-001"
mkdir "$LAB_CASE"
LAB_PORT=19391
if [ "$LAB_TRANSPORT" = tcp ]; then LAB_PORT=19390; fi
LAB_COMMON=(
  "--transport=$LAB_TRANSPORT" --host=76.53.151.39 "--port=$LAB_PORT"
  --iobuf_mode=serialize_copy --urma_device=bonding_dev_0 --urma_eid_index=0
  --urma_tp_type=1 --urma_bonding=standalone-iodie --urma_library=/usr/lib64/liburma.so
  --urma_strict_zero_copy=true --urma_transfer_mode=send
  --urma_memory_mode=prefer_hugetlb --urma_hugepage_bytes=2097152
  --urma_slot_bytes=8192 --urma_tx_slots=1040 --urma_rx_slots=1040
  --urma_max_parts=1040 --urma_max_writes=512 --urma_send_chunk_bytes=4072
  --urma_batch_size=16 --urma_signal_every=16 --urma_send_gather_parts=8
  --urma_poll_mode=adaptive --urma_idle_fallback=timer
  --urma_spin_ns=8000 --urma_min_spin_ns=8000
  --urma_polls_per_turn=1 --urma_poll_turn_ns=25000
  --urma_idle_poll_min_ns=10000 --urma_idle_poll_max_ns=10000
  --urma_shared_poll_timer=true --urma_shared_timer_dispatch_limit=16
  --urma_callback_batch_writes=false --urma_yield_after_rx=false
  --urma_process_pool=false --urma_prepared_connections=0
)
```

参数定义来自[TransportConfig.h](../../thrift/benchmark/transport_lab/TransportConfig.h)。这套资源只解释此示例：slots为每连接容量，进程池关闭；不能直接套到大包或短连接mesh。
实际设备需满足队列深度，HugeTLB不足时`prefer_hugetlb`允许记录回退；比较时按实际页型分组。不修改系统大页/IRQ设置来让结果静默通过。
WRITE_IMM/READ可用`urma_transfer_mode`选择，但消息大小、RX窗口、Part/WR及源数据寿命要按[14](14-v2-transport-and-validation.md)重新预算；不能只改一个flag就声称完成大包对照。

**server1终端A**：

```bash
(
  set -euo pipefail
  taskset --cpu-list 48-51 numactl --membind=1 \
    "$LAB_INSTALL/bin/fbthrift_transport_lab_server" "${LAB_COMMON[@]}" \
    --io_threads=1 --cpu_threads=3 --max_request_bytes=64 --max_response_bytes=64 \
    --verify_request=false --enable_observer=false --sample_every=0 \
    --profile_every=0 --scheduler_sample_every=0 --observer_records=0 \
    --duration_ms=120000 --run_id=manual-001 \
    --ready_file="$LAB_CASE/server.ready" --output="$LAB_CASE/server.jsonl" \
    >"$LAB_CASE/server.stdout" 2>"$LAB_CASE/server.stderr" &
  LAB_SERVER_PID=$!
  printf '%s\n' "$LAB_SERVER_PID" > "$LAB_CASE/server.pid"
  trap 'kill -TERM "$LAB_SERVER_PID" 2>/dev/null || true; wait "$LAB_SERVER_PID" || true' INT TERM EXIT
  printf 'server PID=%s; ready=%s\n' "$LAB_SERVER_PID" "$LAB_CASE/server.ready"
  wait "$LAB_SERVER_PID"
  trap - INT TERM EXIT
)
```

server就绪后生成`server.ready`，错误在stderr；没有ready不要启动client。服务最多运行120秒，正常结束会输出汇总和传输统计；提前结束在终端A按Ctrl-C，trap只向本次子进程发TERM并等待。
最终统计可能在退出时才写出，运行中空JSONL不必然是故障。不要`killall`或按程序名停止其他人的进程。退出失败、强杀、无末尾统计都要保留。

**agent1终端B**在确认ready后执行：

```bash
taskset --cpu-list 0-3 numactl --membind=0 \
  "$LAB_INSTALL/bin/fbthrift_transport_lab_client" "${LAB_COMMON[@]}" \
  --io_threads=1 --connections=4 --inflight=64 --load_model=closed_loop --rate_rps=0 \
  --method=serialize_cpu --request_bytes=64 --response_bytes=64 --work_iterations=0 \
  --warmup_ms=2000 --duration_ms=15000 --timeout_ms=5000 \
  --verify_payload=false --sample_every=0 --connection_rounds=1 \
  --run_id=manual-001 --output="$LAB_CASE/client.jsonl" \
  >"$LAB_CASE/client.stdout" 2>"$LAB_CASE/client.stderr"
```

client自身有2秒预热、15秒测量和请求超时/排空；建链、线程启动、关闭及URMA退役另计，墙钟不保证恰好17秒。
本例不限制整个命令的外层墙钟；若环境异常，终端B按Ctrl-C停止本次进程并保留stderr，不把非零退出当成功。
功能检查应另开目录，将两端`verify_request/verify_payload`同时改true；通过后性能轮再关闭。不能把逐字节检查开销混进control。
`serialize_evb`是client的method选择；server同一服务已同时提供工作线程与事件线程两类方法。

## 6. 用JSON计划手工运行一层，保存可分析原件

标准runner比上一节多保存：实际argv/环境/资源绑定、两端二进制SHA、主机身份、ready、退出、业务验证、proc和profiler文件。
[plan.schema.json](../../tools/fbthrift-lab/plan.schema.json)是结构定义，[run.py](../../tools/fbthrift-lab/run.py)负责执行，[host_agent.py](../../tools/fbthrift-lab/host_agent.py)按自有PID和starttime管理子进程。
`collect.py`和`host_agent.py`是内部模块/JSON协议agent，不存在本页可直接调用的`collect.py --pid ...`接口。

下面在**server1**生成完整计划；只读本次实验应用以计算SHA，不访问SSH或设备。先完成第3节独立构建/复制，保留`LAB_SRC/LAB_WORK/LAB_INSTALL/LAB_RUN`。
示例采用生成器支持的**64B/C4/K1、serialize_cpu、SEND**，与第5节C64/K4例子不同，也不复现AA资源合同。它用于演示专家分层操作；不是本版的新门槛或待办。

```bash
cd "$LAB_SRC"
bash tools/fbthrift-build/run-server1.sh --plan-only \
  --output "$LAB_RUN/plan-seed" --suites functional --scale quick \
  --diagnostic-points 64:4 --warmup-ms 2000 --duration-ms 15000 --repeats 1 \
  --address 76.53.151.39 --server-cpus 48-51 --server-numa 1 \
  --urma-device bonding_dev_0 --urma-eid-index 0 \
  --urma-bonding standalone-iodie --urma-library /usr/lib64/liburma.so \
  --urma-shared-poll-timer 1 --urma-memory-mode prefer_hugetlb \
  --urma-hugepage-bytes 2097152 \
  --peer root@76.53.151.40 --peer-root "$LAB_SRC" --peer-python python3 \
  --peer-cpus 0-3 --peer-numa 0 --peer-urma-device bonding_dev_0 \
  --peer-urma-eid-index 0 --peer-urma-bonding standalone-iodie \
  --peer-urma-library /usr/lib64/liburma.so

# plan-only的默认应用位置是checkout/install。改为第3节独立install，保留原seed。
python3 -B - <<'PYBASE'
import hashlib, json, os
from pathlib import Path
src, install, out = [Path(os.environ[n]).resolve()
                     for n in ('LAB_SRC', 'LAB_INSTALL', 'LAB_RUN')]
p = json.loads((out / 'plan-seed/two-host-plan.json').read_text())
p['variables']['bin_dir'] = str(install / 'bin')
p['binary_requirements'] = {}
for role in ('server', 'client'):
    binary = install / 'bin' / ('fbthrift_transport_lab_' + role)
    p[role]['argv'][0] = str(binary)
    p[role]['binaries'] = [str(binary)]
    p['binary_requirements'][role] = {
        str(binary): hashlib.sha256(binary.read_bytes()).hexdigest()}
for host, cfg in p['hosts'].items():
    cfg['artifact_root'] = str(out / 'agents' / host)
    cfg['repositories'] = [str(src)]
    cfg['metadata_files'] = [str(install / 'metadata' / name)
                             for name in ('build-manifest.json', 'completed-build.json')]
with (out / 'manual-base.json').open('x') as f:
    json.dump(p, f, indent=2); f.write('\n')
print(json.dumps(p['binary_requirements'], indent=2))
PYBASE

python3 -B tools/fbthrift-lab/v2_plans.py \
  --base "$LAB_RUN/manual-base.json" --output "$LAB_RUN/plans-generated" \
  --diagnostic-points 64:4 --urma-memory-mode prefer_hugetlb \
  --urma-hugepage-bytes 2097152 \
  --perf-events task-clock,cycles,instructions,context-switches,cpu-migrations,page-faults
```

这里默认两机部署相同实验制品和相同绝对路径，远端实际SHA由runner在启动前重新核验；不能只用server1哈希声称agent1已匹配。
两个生成入口只写计划，但会生成其他备用矩阵；**不要执行生成的`RUN-DEFAULT.sh`**。下面仅派生两条件的7个层，不改生成原件：

```bash
python3 -B - <<'PYLAYERS'
import json, os, sys
from pathlib import Path
src, out = [Path(os.environ[n]).resolve() for n in ('LAB_SRC', 'LAB_RUN')]
sys.path.insert(0, str(src / 'tools/fbthrift-lab'))
import run
from v2_plans import set_flag
destination = out / 'plans'
destination.mkdir(exist_ok=False)
layers = ('functional', 'diagnostic-control', 'app', 'perf-stat',
          'perf-record', 'bpf-syscalls', 'bpf-offcpu')
for layer in layers:
    template = 'diagnostic-control' if layer == 'functional' else layer
    p = json.loads((out / 'plans-generated' / (template + '.json')).read_text())
    p['cases'] = [c for c in p['cases'] if c['transfer_mode'] == 'send']
    assert len(p['cases']) == 2 and {c['transport'] for c in p['cases']} == {'tcp', 'urma'}
    assert all(c['payload_bytes'] == 64 and c['inflight'] == 4 and c['connections'] == 1
               and c['method'] == 'serialize_cpu' for c in p['cases'])
    p['repeats'] = 3 if layer == 'diagnostic-control' else 1
    p['randomize'] = False
    p['purpose'] = 'Future expert manual example: ' + layer + '; independent of frozen AA/AB'
    for host, cfg in p['hosts'].items():
        cfg['artifact_root'] = str(out / 'manual-agents' / layer / host)
    if layer == 'functional':
        p.update(warmup_ms=200, duration_ms=500)
        set_flag(p, 'server', 'verify_request', 'true')
        set_flag(p, 'client', 'verify_payload', 'true')
    if layer == 'app':
        set_flag(p, 'server', 'observer_records', 200000)
    run.validate_plan(p)
    for repeat, case in run.matrix(p):
        variables = {**p.get('variables', {}), **case, 'run_id': 'validation',
                     'artifact_dir': '/validation', 'repeat_index': repeat,
                     **{k: p[k] for k in ('warmup_ms', 'duration_ms', 'drain_ms')}}
        for role in ('server', 'client'):
            run.start_spec(p[role], variables, role)
        run.expand(p['urma_requirements'], variables)
    with (destination / (layer + '.json')).open('x') as f:
        json.dump(p, f, indent=2); f.write('\n')
    print(json.dumps({'layer': layer, 'conditions': len(p['cases']),
                      'repeats': p['repeats'], 'runs': len(run.matrix(p)),
                      'profile': p['profile'], 'executed': False}))
PYLAYERS

for LAB_LAYER in functional diagnostic-control app perf-stat perf-record bpf-syscalls bpf-offcpu; do
  python3 -B tools/fbthrift-lab/run.py "$LAB_RUN/plans/$LAB_LAYER.json" \
    --output "$LAB_RUN/${LAB_LAYER}-001" --validate-only
done
```

计划生成和校验结束即退出。最终功能2轮、control6轮、每个诊断层2轮；目前全部未执行。功能只是本示例两条件的内容检查，不等同历史31项功能覆盖。
server的ready/output、client时长、run_id等模板由真实生成器保留；plan的`timeout_seconds`不替代client `timeout_ms`，`drain_ms`也不是client命令行flag。
先手工选`functional`运行并确认两个run和分析状态均有效，再选`diagnostic-control`或所需诊断层；不在一个循环中自动执行7层：

```bash
# server1；LAB_PLAN指向已经审阅的完整计划，LAB_LAYER取新的简单目录名。
LAB_PLAN="$LAB_RUN/plans/functional.json"
LAB_LAYER=functional-001
python3 -B "$LAB_SRC/tools/fbthrift-lab/run.py" "$LAB_PLAN" \
  --output "$LAB_RUN/$LAB_LAYER" --validate-only

# 只有下一条才运行负载；output必须不存在。
python3 -B "$LAB_SRC/tools/fbthrift-lab/run.py" "$LAB_PLAN" \
  --output "$LAB_RUN/$LAB_LAYER"
```

`--validate-only`不创建结果目录，也不证明设备/远端SDK可用。真实执行失败默认停止后续case；不要用`--keep-going`掩盖失效对照。
Ctrl-C中断控制器会进入自有进程清理；仍需看退出/cleanup记录，不能因为shell返回就认定所有远端进程已结束。
计划每个case都有90秒业务等待上限，server另有30秒退出宽限；每端record解码还可占300秒，因此整个计划不能按`case数×17秒`估算上限。

结果目录形态：

```text
<layer>/plan.json, analysis.json
<layer>/<run-id>/run.json, proc.jsonl, server-host.json, client-host.json
<layer>/<run-id>/server/server.jsonl, server.stderr, server.perf-record.data, ...
<layer>/<run-id>/client/client.jsonl, client.stderr, client.perf-record.data, ...
```

保存原`analysis.json`；另行复算使用新输出路径：

```bash
python3 -B "$LAB_SRC/tools/fbthrift-lab/analyze.py" "$LAB_RUN/$LAB_LAYER" \
  --output "$LAB_RUN/${LAB_LAYER}-reanalysis.json"
```

孤立`run.py`结果不是完整workflow；下文`baseline_terminal/system_terminal`需要有`workflow-index.json`及`analysis/<plan>.json`的工作流。
不要凭文件存在手写`completed`来伪造工作流；对孤立层可先查看analysis中每个run、client summaries和profiles，再用现有工作流生成入口组织下一次专家实验。

## 7. control、app、stat、record、BPF怎样分别配置

各层用不同计划/结果目录；保持可比负载、制品、绑定、窗口和内存配置。完整生成器为[v2_plans.py](../../tools/fbthrift-lab/v2_plans.py)，默认诊断点可能比预期多，必须先看`cases/repeats`再运行。
`--diagnostic-points 64:4`表示64字节/在途4；该显式选择器只支持64/65536字节及C1/4。它不等于K4或AA的C64，K、线程、slot、采样与实际argv仍须逐项审阅。

|层|应用参数|采集配置（`plan.profile`字段）|
|---|---|---|
|功能|两端字节校验true；短时独立运行|mode = none|
|control|server observer/profile/scheduler/sample全关；client sample0；字节校验关|mode = none|
|app|server enable_observer=true，sample/profile/scheduler各1000，observer_records=200000；client sample1000、max_samples200000|mode = none；app是应用采样，不是外部profiler模式|
|stat|同control应用开关|mode = perf-stat；server/client各10秒；events = task-clock,cycles,instructions,context-switches,cpu-migrations,page-faults|
|record|同control应用开关|mode = perf-record；参数见下表|
|syscalls|同control应用开关|mode = bpf-syscalls；server/client各10秒|
|offcpu|同control应用开关|mode = bpf-offcpu；server/client各10秒|

字段由已有计划生成器写入；以下是record配置的含义，不是独立命令：

| 字段 | 值 | 含义 |
|---|---|---|
| mode | perf-record | 采样CPU调用栈 |
| roles | server、client | 分别采集两端进程 |
| duration_seconds | 10 | 每端采集持续时间 |
| frequency | 99 | 采样频率目标，实际样本数另查 |
| call_graph | dwarf,8192 | DWARF调用栈，用户栈快照8192字节 |
| decode / per_thread | true / true | 解析并保留线程分组 |
| decode_timeout_seconds | 300 | 解析总时间预算 |
| detail / inline | summary / false | 默认摘要，不展开内联函数；保留原始采样供后续解析 |

app的`observer_records`是同服CallTimestamps保留容量；`profile_contexts/profile_records`是另一套processor观测容量，不能混为一个采样总体。
client通过确定性hash实现期望1/N采样，不是每第N条固定取样；丢弃、保留上限、无序或缺timestamp都会改变可解释范围。
启用app前先为当前业务方法确认这些观测点存在；缺失不是零耗时。

profiler在runner观察到client启动后约warmup时长启动，应用测量窗从连接ready后安排，二者不是同一个起点；慢建链时仍可能错窗。
工具保存profiler寿命与业务窗口，报告需要明确重叠和缺口。不要将10秒perf事件除以15秒业务RPC总数得到“精确每RPC硬件成本”。

## 8. 挂到自有PID上的手工perf

下列命令在**被观察进程所在机器**执行，PID只取本次自建进程；先核验`/proc/<pid>/exe`、starttime和对应输出目录。
示例不设置权限、IRQ或系统参数。若权限/PMU事件不支持，应保留失败，不能悄悄删事件后仍沿用原实验名称。

```bash
LAB_PID=本次自有进程PID
readlink -f "/proc/$LAB_PID/exe"
cat "/proc/$LAB_PID/stat"
perf version --build-options
perf list
sysctl kernel.perf_event_paranoid kernel.kptr_restrict

LC_ALL=C perf stat --no-big-num -x ';' \
  -o "$LAB_CASE/manual.perf-stat.txt" \
  -e task-clock,cycles,instructions,context-switches,cpu-migrations,page-faults \
  -p "$LAB_PID" -- sleep 10
```

将`LAB_PID`替换为整数。这是独立10秒采集，结束即退出；Ctrl-C停止profiler，不停止被观察应用。
`sysctl`在此仅查询，不使用`-w`。能否采样由用户权限、内核限制、容器能力及PMU事件共同决定；管理员/root也不能保证目标事件存在。`perf list`列出候选事件，实际采集返回码及`<not supported>/<not counted>`决定本次是否有效。
`running_percent`/事件运行时间不同则有复用影响，不能将不兼容计数简单相除。IPC只对相同运行条件的cycles/instructions才有解释力。
`task-clock`是CPU时间，函数wall阶段不是CPU时间；两者不能互相补齐。

另一次独立record：

```bash
LC_ALL=C perf record -o "$LAB_CASE/manual.perf-record.data" \
  -F 99 --sample-cpu -T -P -g --call-graph dwarf,8192 \
  -p "$LAB_PID" -- sleep 10
```

这与[host_agent.profile](../../tools/fbthrift-lab/host_agent.py)的参数一致。采样频率、栈类型、栈快照字节数都会改变开销与展开质量。
frame-pointer采样可作为另一项明确配置，但必须确认所有相关库的实际构建；不能在结果差时换展开方式却当成原轮完整证据。
对运行进程采样后不要立即替换其ELF/DSO；解码需要原二进制和匹配build-id。

## 9. record慢、addr2line失败与只读重新解码

历史现场children解码占满300秒，stderr重复`addr2line ... could not read first record`；ELF build-id匹配也不能排除符号器/版本交互。
工程默认改为先取得无栈TID库存、平面self/children，不展开inline；完整调用链按`detail=full`另导出。实现见[host_agent.py](../../tools/fbthrift-lab/host_agent.py)与[decode_profile.py](../../tools/fbthrift-lab/decode_profile.py)。

具体参数不是“关闭所有调用栈”：self和children使用`perf report --call-graph none --no-inline`，仍分别统计自身/累计热点；库存使用`perf script -G -F pid,tid`以减少符号化工作。`detail=full`另执行`perf script --header --no-inline -F comm,pid,tid,cpu,time,event,period,ip,sym,dso`，**不加`-G`**，保留原样本调用链；原始perf.data始终保留。

在**perf.data原端点**、应用已停且原ELF/DSO仍可读时：

```bash
python3 -B "$LAB_SRC/tools/fbthrift-lab/decode_profile.py" \
  "$LAB_CASE/manual.perf-record.data" \
  --output "$LAB_CASE/decode-summary-001" --role server \
  --timeout-seconds 300 --detail summary
```

输出目录必须不存在；不改输入perf.data或原run.json，不重跑RPC。客户端文件使用`--role client`。
需要栈时另给新目录及`--detail full`；默认不要加`--inline`。完整解码仍可能因栈本身缺失、丢样、权限或符号问题部分失败。
`decode=valid`只证明解码与线程覆盖校验通过，不证明所有符号精确、栈完整或采样窗正确。

```bash
# 原端点，只读解码；命令结束或300秒预算耗尽后返回。
python3 -B "$LAB_SRC/tools/fbthrift-lab/decode_profile.py" \
  "$LAB_CASE/manual.perf-record.data" \
  --output "$LAB_CASE/decode-full-001" --role server \
  --timeout-seconds 300 --detail full

# 完整打印较小的诊断JSON；不要用tail代替其状态和覆盖检查。
cat "$LAB_CASE/decode-summary-001/server.perf-record.decode.json"
cat "$LAB_CASE/decode-full-001/server.perf-record.decode.json"
```

300秒是perf步骤及报告校验的共享预算，不包括前置文件SHA和工具版本探测，因此不是整个命令的严格墙钟上限。超时会停止当前perf进程组并保存已完成/部分输出；Ctrl-C同样清理进程组，保存`interrupted`状态并返回130。机器掉电、SIGKILL等无法保证收尾，需据实标记。self/children文本和full script可能很大，前台先打印decode JSON，再按关心线程/符号展开；不要把Top8摘要说成完整调用链。

先打印`*.decode.json`、各步骤stderr及耗时/字节数；`timeout`和`budget_exhausted`要分别记录。
不要删除`~/.debug/.build-id`、移动现场二进制或无限提高超时来隐藏问题。已有失败的业务执行与后续独立解码修复要分开保存。

## 10. BPF与外部PROF工具

工程提供两种BPF模式：syscall按TID/系统调用号记录次数、错误和墙钟直方图；offcpu按线程切出至切入记录时长，并在已核验`sched_switch`布局时计算runnable等待。
生成器见[host_agent.bpf_program](../../tools/fbthrift-lab/host_agent.py)，通常通过第7节profile配置使用。
offcpu包含runqueue等待，不能把两者相加；`prev_state`解释与内核格式有关，未验证时工具关闭runqueue归因并说明原因。
系统调用号需要匹配目标架构，不能套用x86编号解释ARM64。

若需手工查看bpftrace程序，标准runner将生成的`server.bpf-*.bt`/`client.bpf-*.bt`留在端点目录；它含当次PID和预置TID，**不能直接拿去采下一次进程**。
新增syscall/栈专项可使用现有[syscall_focus说明](../../tools/fbthrift-lab/syscall_focus.md)，先看帮助和只读进程身份，显式`--capture`才采集。
任何BPF命令都另留编译/权限错误、丢事件、起止时间和停止状态；“生成了文本文件”不等于成功。

本工程没有通用vendor `PROF`命令适配器，也没有已核对的PROF CLI、版本或报告schema，不能编造`prof record`等命令。
若使用鲲鹏/厂商性能工具，应由该版本官方CLI提供命令；将它作为**单独外部采集层**，至少登记：

| 记录项 | 必须保存的内容 |
|---|---|
| 工具和命令 | 实际名称、版本和已核对的完整参数 |
| 被测对象 | 进程组ID、进程启动时间、可执行文件哈希 |
| 采集范围 | 系统、进程或CPU集合，过滤条件 |
| 时间 | 时钟域、起止时间，与业务窗口的已验证重叠范围 |
| 样本 | 事件、频率、计数器复用、丢样和过滤 |
| 执行结果 | 返回码、错误、原始输出和解析文件路径 |


外部PROF结果尚不能被`analyze.py`自动解释。可先同PID、同TID、同CPU/NUMA和同版本对照其热点/内存/调度输出；无法对齐时保留独立时间范围，不修改业务指标。

## 11. OS、线程与内存的手工观察

以下命令仍在目标进程本机执行，观察自己的实验；sysstat工具可选，未安装不要把空输出当零压力。

```bash
ps -L -p "$LAB_PID" -o pid,tid,psr,pcpu,stat,comm
cat "/proc/$LAB_PID/status"
cat "/proc/$LAB_PID/smaps_rollup"
cat "/proc/$LAB_PID/numa_maps"
pidstat -t -u -r -w -p "$LAB_PID" 1 10
vmstat 1 10
```

`pidstat/vmstat`10个1秒间隔样本后退出，可Ctrl-C停止；proc文件是一次快照。`ps %CPU`不是这一秒精确CPU利用率。
`vmstat`首行通常是启动以来平均，和后续区间行分开解释。
`/proc/<pid>/task/<tid>/schedstat`用于线程运行/等待累计值，需相同PID starttime/TID身份的起止差分；只读一次不能得到速率。
分析表至少分开：

|子系统|已有证据|判读边界|
|---|---|---|
|CPU|进程/线程user、system、task-clock，on-CPU热点|spin也是CPU工作；进程外daemon、IRQ不自动归属目标进程|
|调度|voluntary/involuntary context switches、schedstat、offcpu/runqueue|futex慢不等于CPU池一定不足；需线程与调用点|
|内存|RSS/PSS、HugeTLB、minor/major fault、NUMA映射|预注册容量、实际触页、普通RSS、DMA可回收状态是不同量|
|I/O|proc io、磁盘/块设备增量|perf.data写盘可能影响采样；不能算成RPC数据面I/O|
|网络/UB|TCP统计、接口字节、传输post/CQE/timer计数|URMA数据面未必进入TCP/netdev统计；CQ/IRQ/设备计数需设备归属|
|资源池|arena/lease、pool miss、credit stall、注册/导入和退役记录|生命周期累计不等于业务窗速率；0 copy只覆盖对应adapter计数|

标准collector已有proc快照、线程、smaps、CPU/内存/vmstat/网络/I/O/IRQ/PSI。`os_terminal.py`会检查计数回退、CPU列变化、截断与缺项。
手工增加高频smaps、BPF栈或系统级profiler会产生额外开销，应记录频率并与无采样control分开。
没有验证的UB端口、JFC/IRQ映射和设备计数，就把设备内部排队写为unknown，不用总RTT减几个不相同的均值来补一个“网络时间”。

## 12. 结果读取与终端打印完整性

对完整工作流`LAB_WORKFLOW`，下面全是**只读**命令，不发RPC、不启动profiler；每条可以独立执行，不用遇错即退的串行块吞掉后续节。

```bash
set +e  # 只读打印可能以返回码2报告缺项；继续打印其他节，逐项检查末尾状态。
python3 -B tools/fbthrift-lab/baseline_terminal.py "$LAB_WORKFLOW" \
  --suite diagnostic-control --max-bytes 65536
python3 -B tools/fbthrift-lab/system_terminal.py "$LAB_WORKFLOW" \
  --section cpu --max-bytes 32768
python3 -B tools/fbthrift-lab/system_terminal.py "$LAB_WORKFLOW" \
  --section app --max-bytes 32768
python3 -B tools/fbthrift-lab/system_terminal.py "$LAB_WORKFLOW" \
  --section transport --max-bytes 32768
python3 -B tools/fbthrift-lab/system_terminal.py "$LAB_WORKFLOW" \
  --section threads --thread-limit 4 --max-bytes 32768
python3 -B tools/fbthrift-lab/profile_terminal.py "$LAB_WORKFLOW" \
  --mode perf-record --top 8 --thread-limit 4 --compact --max-bytes 65536
python3 -B tools/fbthrift-lab/os_terminal.py "$LAB_WORKFLOW" --compact --max-bytes 32768
```

perf-stat由`system_terminal --section cpu`输出事件与运行比例；`baseline_terminal`没有`--suite perf-stat`选项。
BPF摘要使用`profile_terminal --mode bpf-syscalls`或`bpf-offcpu`。只读过滤如`--symbol-contains Core`保留原百分比分母，不因过滤后只剩少量符号就重新归一。

必须看每页末尾：

- `next_condition`非空：metrics用`--start-condition N`续打；`--condition N`可单独选缺失条件，不能与start-condition同时使用。
- `next_offset`非空：system/profile/OS用`--offset N`续打；必须使用该工具自己的游标，不能复用另一节的`c`编号。
- `error_count/missing/population_error_count`非零：说明证据或解析问题；Top线程/符号的`omitted`只表示未展开，两者不可混淆。
- `selection_complete`只说明选中部分；`whole_population_printed`或跨页run_id并集才能确认总体。返回2不自动意味着应重跑负载。

若`stop_reason`表示下一个完整条件/运行放不进剩余预算，按返回游标续打；如果一项都放不下，提高`--max-bytes`或降低Top明细后再读同一项。原件缺失、解析不支持和stdout分页是三类问题：只有分页可由续打解决。末尾`next_offset=null`仍须同时检查错误和捕获状态。

孤立`run.py`层没有workflow索引，不能直接用上述工作流命令。需要完整人工审阅时，可以在server1将这层的JSON原样格式化到前台：

```bash
python3 -m json.tool "$LAB_RUN/$LAB_LAYER/analysis.json"
```

它不裁剪内容，也不替代原始run/端点文件验证；终端滚屏必须容纳完整输出。app分析可能较长，保存终端文本时保留首尾，不用`head`/`tail`截取后宣称完整。两条件教程便于手工阅读，已有完整工作流优先使用上面的有游标摘要工具。

例如先看到12/15 control并报告stdout预算耗尽，下一页补齐3项，可以证明选定metrics总体完整；单看第一页或最后一行都不够。
测试文件不能离开环境时，将终端保存为文本并包含scope/columns、身份/合同、所有选定run及末尾完整性记录。重复打印已有原件不会改善丢失的原始样本。

## 13. 时延、CPU与负载分析的固定口径

```text
QPS = window.success / window.elapsed
mean RTT = cohort内成功请求延迟之和 / cohort成功数
client CPU/RPC ≈ 近似资源窗(user_cpu + system_cpu) / window.success
server六段均值之和 = 同一批server有序样本的read_end→write_end均值
```

完成窗口与发起cohort不同，排空完成请求可能只进入后者。闭环C是上限，完成到下一次提交间隙不属于任何RPC，所以不能用`C/meanRTT`替代QPS。
P99为直方图桶上界；不能平均三轮P99替代合并分布，也不能相加六段P99得到总P99。
各列中位数来自不同run时，user中位＋system中位不必等于total中位。每轮原始值、配对方向和TCP异常低值都应保留。

server业务窗CPU/RPC目前通常缺失，因为两机单调时钟域未证实相同；lifetime CPU/RSS不能除client业务窗RPC数伪装成同窗成本。
app本地六段可按相同样本拆分，但processor、executor、EventBase、client callback是不同总体。
Rocket `onResponse`可能紧邻replyReceived补发requestSent通知；那段几十纳秒callback间隙不是网络往返。
`write_begin→write_submitted`包括WriteBatcher/IO安排；`write_submitted→write_end`包括传输提交、队列、完成和回调安排，不等同CQE或链路延迟。

工程已支持的分析链是“配置/身份与实际机制 → control表现和每RPC成本 → app局部阶段 → on-CPU/等待/OS证据”。
每一步标注测量版本、时间域、总体、采样覆盖和缺失。已知缺陷与未覆盖场景按原样交付，不把追加采集自动变成本版的验收条件。

## 14. 本页命令核验与限制

本页于2026-10-27按当前源码核对。已本地运行构建入口、bundle、v2_plans、run、analyze、decode_profile、system/baseline/profile/OS打印工具及smoke的`--help`；
已核对`TransportConfig.h`、client/server的真实gflags、IDL及CMake目标。参数用下划线的应用gflags与使用连字符的Python工具参数不能互换。
实际命令未在本轮启动双机负载、构建新制品、修改系统设置或运行perf/BPF。

本地检查结果：21个Bash代码块通过`bash -n`，12个入口help成功，直接server/client示例的62个不同应用flag均在源码定义，26处相对链接目标存在。
第6节两段计划生成命令已原样执行，仅把环境变量换为本机源码、已有实验ELF和新的临时输出；7份最终计划全部通过`run.py --validate-only`及模板展开检查。它们的轮数分别为2/6/2/2/2/2/2，执行数为0；本机ELF仅用于读取SHA，不代表目标端制品或硬件验证。

代码块中的实验路径与`本次自有进程PID`须根据本次环境设置；第6节计划生成会读取第3节实际构建的应用，缺失即停止。构建/运行依赖目标机开发包、CPU/NUMA、SDK、设备容量与权限；本地help和语法检查不能证明这些条件。
已有完整自动流程见[16](16-two-host-workflow.md)；本页把步骤展开供专家操作，并不要求按历史指南重复已经完成的AA/AB实验。
