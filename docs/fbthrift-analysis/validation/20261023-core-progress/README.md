# Core 空 CQ 推进局部验证（2026-10-23）

对应新日志 `tmp_log/20261023/0840-002` 中 Core::progress 热点。硬件捕获先于本次修改；本目录是本地软件验证，不是 ARM/UB、网络、RPC 吞吐或时延收益。

`Core::progress` 原先在每次 poll 前默认初始化 16 个 Completion；本地结构大小24字节，共384字节。新实现冷建固定数组，外层调用独占；嵌套推进走独立栈数组，避免覆盖尚未处理的 CQE。Provider 必须覆写返回前缀所有字段，Native/Fake 均满足。0预算推进不借用CQ数组。未改释放/唤醒原子、信用、ACK或DMA隔离合同。

## 回归

- 独立 Release：5/5 程序；Core 43 场景。
- 独立 Debug + ASan/UBSan：7/7 程序，包含 Native ABI shim；开启泄漏检查。
- 新场景分别在 SEND/WRITE/READ 下制造三层重入，外层poll已有结果但尚未处理；检验CQ存储隔离、结果不变、顺序交付、回调一次及TX归还。临时变体删除重入保护后必然在存储地址检查处失败。此变体不在运行源码中。
- 首次 sanitizer 启动被本机 `/etc/ld.so.preload` 中 libonion 的加载顺序阻止。最终用命令级 `LD_PRELOAD=/lib/x86_64-linux-gnu/libasan.so.8` 将ASan置前，未修改系统预加载配置。原失败和最终状态见 validation.json。

## 微基准

```bash
python3 docs/fbthrift-analysis/validation/20261023-core-progress/compare.py \
  --baseline 6429b2107b --output /tmp/core-progress.json
```

两个变体均用相同 FakeProvider、驱动、GCC14.2和 `-std=c++20 -O2 -g1 -fno-omit-frame-pointer -pthread`。脚本先完成两个编译，再按 before/after/after/before/before/after 执行；固定可用CPU集合中的第一个CPU（本次0，未承诺独占）。每个模式/budget组合在每次执行内重复5次，每次100万次，另预热1万次。每个条件最终15个样本，下面是线程CPU时间中位数；所有墙钟和线程CPU原始样本、完整编译命令、源码SHA256见 result.json。

| 模式 | budget | 改前 CPU ns/次 | 改后 CPU ns/次 |
|---|---:|---:|---:|
| send | 0 | 16.220 | 16.999 |
| send | 1 | 31.914 | 21.382 |
| send | 64 | 32.116 | 21.389 |
| write_imm | 0 | 27.838 | 29.149 |
| write_imm | 1 | 43.805 | 33.643 |
| write_imm | 64 | 44.071 | 34.066 |
| read | 0 | 33.032 | 33.508 |
| read | 1 | 45.956 | 37.005 |
| read | 64 | 46.141 | 36.401 |

budget=1和64时每次progress在首个空poll退出，因此不是64次设备轮询。没有待发/待完成数据；计时包括现有唤醒原子、释放检查和pump bookkeeping；不包含设备、网络或RPC工作。外部翻译单元调用与返回值/计数检查防止删除循环。budget=0不访问CQ，观察到约0.5–1.3ns差值，应如实保留，不把所有路径写成提升。普通空poll下降约9–11ns，仍需目标机以相同负载、二进制身份和采样条件验证。

中位数表可从 summary.json 读取。独立测试日志为 release-ctest.txt / sanitizer-ctest.txt。validation.json保存测试状态和文件哈希。当前worktree hash而非HEAD作为改后源码身份；后续提交不影响这次原始结果的身份。
