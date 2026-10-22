# `retainedWriteBytes()` 本地算法验证

`benchmark.cpp` 对相同的 FakeProvider/Core 工作负载执行 getter：恰好一个
Core-owned、尚未提交的 TX lease，返回值每次应为 128 B。增加 operation/part
容量而保持活跃数据不变，可以区分容量扫描和常数时间计数。每条件 100,000 次
调用、重复 5 次；独立编译 Core、不启用 LTO，并用编译器屏障和输出 checksum
防止 getter 被删除或移出循环。

`result.json` 保存 2026-10-22 本地 GCC 14.2 / x86_64 的原始结果及源码哈希。
旧版本为 `fa21f11431`，新版本为本轮工作树。编译标志相同：
`-std=c++20 -O2 -g1 -fno-omit-frame-pointer -pthread`。

| `maxWrites × maxParts` | 旧 getter 中位数 ns/call | 新 getter 中位数 ns/call |
|---|---:|---:|
| 8 × 8 | 45.8521 | 1.89246 |
| 64 × 32 | 1650.7 | 1.86546 |
| 256 × 64 | 17087.9 | 1.94325 |

该测试没有网络、IRQ、真实 DMA 或 CPU 跨核共享，不代表 ARM/UB 的 RPC 吞吐、
时延或整体加速倍数。未绑定独占 CPU；时间包含函数调用、循环与屏障，不能认为
1.9 ns 是纯粹的单次成员读取时间。它验证的是原成本随预留容量增加，新读取
成本不再随容量增加；实际硬件收益仍需新二进制对照。

在仓库任意路径运行：

```bash
python3 docs/fbthrift-analysis/validation/20261022-core-getter/compare.py \
  --baseline fa21f11431 --output /tmp/fbthrift-core-getter-result.json
```

脚本只读 Git 和工作树，在临时目录用同一命令编译两个版本，运行完成后清理。
结果记录展开后的编译命令、基线 commit、Core 哈希、驱动哈希和全部样本。
