# SG P0 离线验证

日期：2026-10-26。源码基线 `b0a91a39a65d768f7c4371aee374a4e363465600` 加本次新增的独立 probe；未连接测试机，未调用 URMA，未修改 Core/Native 的发送能力。

[manifest.json](manifest.json) 记录源码 SHA256、编译器/CPU、命令和测量边界；[主设计与执行方法](../../40-cornflakes-scatter-gather-probes.md)。

- Release：16 项通过，[输出](release.txt)。
- ASAN/UBSAN：16 项通过，[输出](asan_ubsan_static_runtime.txt)。
- [36 项确定性形状结果](shape-results.json)：B=2048，F=1/2/4/8/16/32；maxSGE=2/16；copy/gather/hybrid。同一 B 下重建字节散列一致。
- [3 项 CPU smoke](local-cpu-smoke.json)：每项 100 万次循环，实际测 `memcpy` 和描述符数组写入，不构成性能验收。

程序约束 24 B 头部占一个 SGE，payload 上限取 SEND 4072 B、配置值、peer RX、provider message 减头部与槽容量的最小值。输入字段可跨独立 lease，但每个范围不得越过 allocation。字段顺序、零长度字段、交错 copy/borrow、阈值边界、跨帧/槽、非对齐范围、非法参数、pool/帧数预算均有校验。

2 SGE 是当前实现限制的模型；16 SGE 是拟议能力的模型，均不是设备能力查询。`eligible` 是测试输入属性，实际数据是普通堆分配；没有创建真实注册内存、并发发送引用或 DMA 安全回收。拟议的多源 Flight 和共享 immutable slice 仍未实现。

CPU 计时前已经分配、触页、生成并校验数据，循环使用重复工作集。结果排除 planner、allocator、注册、引用计数、协议编码、post、CQE 与 DMA。没有复制时该阶段是 `null`；不能将 `null` 解释成端到端 0 ns。没有设置 CPU 亲和，不从这三次 smoke 计算或承诺优化百分比。

首次动态 ASAN 启动被运行库顺序检查拒绝：`ASan runtime does not come first in initial library list`。本机存在 `/etc/ld.so.preload`；清理进程 LD_PRELOAD 没有改变该结果。随后使用 `-static-libasan -static-libubsan` 重建，完整测试通过。没有修改系统 preload 或关闭 sanitizer 检查。

```bash
c++ -std=c++20 -O1 -g -fsanitize=address,undefined \
  -static-libasan -static-libubsan -fno-omit-frame-pointer \
  -Wall -Wextra -Werror thrift/transport/urmalab/bench/ScatterGatherProbe.cpp \
  -o /tmp/fbthrift-sg-probe-asan-static
python3 thrift/transport/urmalab/bench/test_scatter_gather_probe.py \
  --binary /tmp/fbthrift-sg-probe-asan-static
```
