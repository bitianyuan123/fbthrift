# 双机 TCP / URMA 测试：操作指南

本页用于当前 **server1 → agent1** 环境。按下面顺序操作即可；每段都可以在新 Bash 终端执行，无需保留上一终端的变量。所有测试命令在 **server1** 执行。

1. 第一次使用：保存环境配置。
2. 首次运行或代码更新：构建、部署、功能测试。
3. 功能通过：运行 TCP / URMA 性能对照。
4. 查看结果；失败时回传少量文本。

依赖安装查[构建说明](../../tools/fbthrift-build/README.md)。参数含义、扩展测试和性能解释查[测试参考](16-two-host-reference.md)，历史问题查[故障说明](16-two-host-troubleshooting.md)。这些参考文档不必先读完。

## 1. 保存环境配置（只做一次）

已有 `.fbthrift-lab-results/host-args.sh` 的用户直接进入第 2 步。以下值沿用此前 Redis 双机验证配置，无需重新手工采集 NUMA 或 EID。

```bash
cd /home/bty/dev_fbthrift
LAB_PEER=root@76.53.151.40
LAB_HOST_ARGS=(
  --address 76.53.151.39
  --peer "$LAB_PEER" --peer-root /home/bty/dev_fbthrift
  --server-cpus 48-51 --server-numa 1
  --peer-cpus 0-3 --peer-numa 0
  --urma-device bonding_dev_0 --urma-eid-index 0
  --expected-eid 4245:4944:0000:0000:0000:0000:0100:0000
  --urma-bonding standalone-iodie
  --peer-urma-device bonding_dev_0 --peer-urma-eid-index 0
  --peer-expected-eid 4245:4944:0000:0000:0000:0000:0200:0000
  --peer-urma-bonding standalone-iodie
  --urma-include /usr/include/ub/umdk/urma
  --urma-library /usr/lib64/liburma.so
  --peer-urma-include /usr/include/ub/umdk/urma
  --peer-urma-library /usr/lib64/liburma.so
)
mkdir -p .fbthrift-lab-results
declare -p LAB_PEER LAB_HOST_ARGS > .fbthrift-lab-results/host-args.sh
```

需要改变 CPU、NUMA、设备或目录时，修改这一块后重新执行。服务端口默认使用 TCP `19390`、URMA 建链 `19391`。

## 2. 更新代码，构建、部署并做功能测试

**首次运行、代码更新或需重建时执行本段。** 它会检查两端环境、增量编译、运行本机回归、部署 agent1，再执行双机功能测试；不需要另外运行一次 preflight，也不要删除已有编译缓存。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  source .fbthrift-lab-results/host-args.sh
  git pull --ff-only
  ssh -T -o BatchMode=yes -o ConnectTimeout=10 "$LAB_PEER" \
    'if [ -e /home/bty/dev_fbthrift/.git ]; then git -C /home/bty/dev_fbthrift pull --ff-only; fi'

  mkdir -p /home/bty/fbthrift_diag
  LAB_PARENT=$(mktemp -d /home/bty/fbthrift_diag/functional-XXXXXXXX)
  LAB_RESULT="$LAB_PARENT/run"
  printf '%s\n' "$LAB_RESULT" > .fbthrift-lab-results/latest-run-path.txt
  printf 'RESULTS_PATH=%s\n' "$LAB_RESULT"

  bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
    --stages preflight,build,deploy,run,analyze \
    --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 2 \
    --suites functional --scale quick --urma-memory-mode prefer_hugetlb \
    --output "$LAB_RESULT" \
    2>&1 | tee "$LAB_PARENT/console.log"
  python3 -m json.tool "$LAB_RESULT/status.json"
)
```

本块选择 `prefer_hugetlb`：URMA 优先申请大页，不可用时记录原因并回退普通内存，继续验证 URMA；TCP 保持原分配方式。无需为跑通功能先配置大页池。

看到 `status=completed`、`two_host_executed=true` 后进入第 3 步。功能覆盖 TCP、URMA SEND / WRITE_IMM / READ、数据校验和进程池；设备容量不足时，条件大包 SEND 会单独标为跳过。**只看到本机 TCP smoke 通过，还没有完成双机 URMA 验证。**

若环境重启后复测、代码及 SDK 都没变化，可把本块的阶段改为 `--stages preflight,run,analyze`，并跳过两端 `git pull`；其余步骤不变。若首次缺少依赖，按[构建准备参考](16-two-host-reference.md#构建与环境)处理后重试。

## 3. 运行 TCP / URMA 性能对照

已完成 `1600-002` 首轮基线的用户，直接执行本节，把下方参数改为 `--warmup-ms 2000 --duration-ms 5000 --repeats 3`；无需重复构建。已有结果及差异见[本轮分析](18-two-host-results-20261021.md)。

功能通过后执行。它复用第 2 步的制品，先再核验功能，然后测试 **16 组短基线**：请求/响应各 64 B 或 64 KiB、1 条连接、1 或 4 个在途请求，比较 TCP 与 URMA 三种传输方式。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  source .fbthrift-lab-results/host-args.sh
  mkdir -p /home/bty/fbthrift_diag
  LAB_PARENT=$(mktemp -d /home/bty/fbthrift_diag/baseline-XXXXXXXX)
  LAB_RESULT="$LAB_PARENT/run"
  printf '%s\n' "$LAB_RESULT" > .fbthrift-lab-results/latest-run-path.txt
  printf 'RESULTS_PATH=%s\n' "$LAB_RESULT"

  bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
    --stages preflight,run,analyze --suites baseline --scale quick \
    --urma-memory-mode prefer_hugetlb \
    --warmup-ms 1000 --duration-ms 3000 --repeats 1 \
    --output "$LAB_RESULT" 2>&1 | tee "$LAB_PARENT/console.log"
  python3 -m json.tool "$LAB_RESULT/status.json"
)
```

先用第 4 步检查成绩。URMA 结果的 `observed_arena_memory` 显示两端实际分配；回退到 `system` 的轮次不能算大页成绩。做严格大页与普通内存对照时，分别把本块模式改为 `hugetlb`、`system`，其余负载保持一致；大页准备和判读见[内存模式说明](17-memory-allocation.md)。短基线通过后，原样重跑本块，只把时间和重复数改为 `--warmup-ms 2000 --duration-ms 5000 --repeats 3`，得到正式重复测量的起点。每次命令都会创建新结果目录。

## 4. 查看是否通过、性能怎样

以下命令读取上面保存的最近一次结果路径；无需找回上一终端的变量。查看更早一轮时，将 `LAB_RESULT` 改为当时打印的 `RESULTS_PATH`。

```bash
cd /home/bty/dev_fbthrift
LAB_RESULT=$(cat .fbthrift-lab-results/latest-run-path.txt)
python3 -B - "$LAB_RESULT" <<'PY'
import collections, json, pathlib, sys
b = pathlib.Path(sys.argv[1])
print('RESULTS_PATH', b)
for name in ('status.json', 'workflow-index.json'):
    p = b / name
    if not p.is_file():
        print(name, 'not_created'); continue
    v = json.loads(p.read_text())
    print(name, v.get('status'), v.get('error'))
    for item in v.get('plans', []):
        if item.get('selected'):
            print('PLAN', item['id'], item['status'], item.get('reason'))
p = b / 'analysis/v2-comparison.json'
if p.is_file():
    v = json.loads(p.read_text())
    print('RUN_STATUS', dict(collections.Counter(r['status'] for r in v['runs'])))
    print('TRANSPORT', dict(collections.Counter(r['transport_validation']['status'] for r in v['runs'])))
    for g in v['aggregate']:
        h = g.get('latency', {}).get('summary', {})
        us = lambda name: None if h.get(name) is None else round(h[name] / 1000, 3)
        print('PERFORMANCE', json.dumps(g['parameters'], ensure_ascii=False),
              'QPS=', g['successful_rpc_per_second'],
              'avg_us=', us('mean_ns'), 'p99_us=', us('p99_ns'),
              'per_run_QPS=', g.get('qps_per_run'))
PY
```

判断顺序：

1. `status=completed`，必需功能计划 `passed`；两端正常退出，传输和特性验收通过。客户端成功但服务端崩溃不算通过。`skipped` 是未覆盖，`blocked` 是未执行。
2. 性能轮次为 `completed`，实际 `TRANSPORT` 为 `valid`，才比较 QPS、平均时延、P99。
3. 只比较相同 payload、连接/在途数量和线程配置的 TCP / URMA 组。QPS 越高越好，时延越低越好；缺失值不是零。单轮短基线不代表稳定收益。

进一步分析 CPU、建链和池复用，见[性能判读与扩展测试](16-two-host-reference.md#性能判读与扩展测试)。
需要定位性能差异时，直接按[性能诊断操作指南](19-performance-diagnostics-workflow.md)执行同负载的应用采样、perf/BPF；它们与无采样对照分别运行，不混入正式成绩。

## 5. 失败时提供什么

**先回传第 4 步输出，再附控制台最后 40 行即可，不需要上传整包。** 新版失败记录直接包含两端退出状态、验收原因、客户端业务摘要和每端 stderr 最后 1 KiB（注明省略量）；退出码 2 且 stderr 为空时，看 `client_workload_summary` 中的 warmup、cohort 和 transport_shutdown；出现 `SIGABRT` 等退出异常时，先定位崩溃，再看缺失的汇总。

```bash
cd /home/bty/dev_fbthrift
LAB_RESULT=$(cat .fbthrift-lab-results/latest-run-path.txt)
tail -n 40 "$(dirname "$LAB_RESULT")/console.log"
```

完整原件保留在 `RESULTS_PATH`，控制台在同级父目录的 `console.log`。需要哪一个端点或设备日志，再按首次错误补取。修复后重新执行第 2 步，自动使用新目录；不要修改旧结果来制造通过。

<a id="16112-ssh-提示混入-json导致部署后报解析错误"></a>
<a id="16111-编辑器目录导致入口拒绝"></a>
旧版 16.11 的问题分析已移至[故障说明](16-two-host-troubleshooting.md)。旧版 16.2 的环境设置现在是第 1 步；原有构建、测试入口统一为第 2 步。
