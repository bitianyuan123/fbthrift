# Core 网络字节序访问的本地验证

依据 `tmp_log/20261023/0949-006:7622` 与 `:7584`，新二进制的
2 MiB SEND 中，`get64` 在 client/server 的 self `cycles:P` 表分别占
5.53%/3.79%。这不是进程 CPU 利用率，也不是端到端时延比例。

`Core.cpp` 的 `get32/get64/put32/put64` 改为固定宽度 `memcpy` 加字节序转换。
这里的 4/8 字节 `memcpy` 是允许非对齐、避免别名未定义行为的整数访问表达式，
不是新增数据 payload 的 staging copy；在常见 GCC 目标上可降低为 load/store
与 byteswap。网络字节序、访问宽度及现有输入校验不变。big-endian 使用原生值，
mixed-endian 保留逐字节路径；本机只验证了 little-endian x86_64。

`CoreTest` 新场景使用固定黄金字节，在 16 种地址偏移检查读/写，检查写入前后
哨兵不变，并对精确 4/8 字节输入运行 ASan。它不依赖 get/put 相互回读来建立
预期。全部 Core 场景为 44 项；Release 5/5 CTest、ASan+UBSan 7/7 CTest 通过。
Native 两项使用本地 ABI shim，不是 UB 硬件验收。保存日志见
[release-ctest.txt](release-ctest.txt)、[sanitizer-ctest.txt](sanitizer-ctest.txt)。

## 复现局部微基准

```bash
python3 docs/fbthrift-analysis/validation/20261023-core-wire-integers/compare.py \
  --baseline 552323e72a \
  --output /tmp/core-wire-integers.json
```

仅需本地 Git 旧提交、Python 3 和 C++20 编译器；不联网、不连接测试机。
脚本在临时目录分别构建旧 Core 和当前 Core，固定同一可用 CPU，使用相同
`-std=c++20 -O2 -g1 -fno-omit-frame-pointer -pthread`。执行顺序为
before/after/after/before/before/after；每项每次 7 个样本、每样本 3,000,000 次。
每种条件覆盖 16 个非对齐偏移，输出 checksum 防止移除读取结果。

[原始结果](result.json)记录源码 SHA256、旧完整提交、编译器、编译命令、
执行次序、wall/thread CPU 时间；[汇总](summary.json)使用每版 21 个样本的
thread CPU 时间中位数。当前宿主 CPU 并非独占；wall time 包含调度影响，
本表不作为任何吞吐承诺。

| 外部 helper 调用 | 旧 CPU ns | 新 CPU ns |
|---|---:|---:|
| get32 | 2.597 | 1.625 |
| get64 | 3.885 | 1.943 |
| put32 | 2.592 | 1.623 |
| put64 | 3.246 | 1.942 |
| SEND header：2×get32 + 2×get64 | 11.672 | 5.824 |
| READ offer：2×get32 + 5×get64 | 21.737 | 10.042 |

**范围：** 驱动与 Core 分别编译、不开 LTO，测量驻留缓存的数据转换及函数调用。
它不测 inlined caller、RPC、DMA、CQ、缓存失效或 ARM/UB。编译器对真实调用处的
内联决策和 ARM 指令选择仍需要目标机新二进制与相同负载验证。此前 0949 日志
不是本次字节序优化的验收结果；D 轮询实验仍在进行，未改任何轮询默认值。
