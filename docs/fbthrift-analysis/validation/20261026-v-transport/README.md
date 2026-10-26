# V 轮共享 timer arm 合并验证

实测输入：`tmp_log/20261026/2230-015`，URMA client timerfd 字面 self 为 5.63%，
其中 `do_timerfd_settime.part.0` 为 3.50%。这些是采样权重，不能直接换算为优化收益。

```cpp
schedule(deadline) { insert(deadline); runAfterLoop(reconcile); }
reconcile() {
  if (pending.empty()) return;
  if (!kernel_deadline && earliest_deadline <= now()) {
    runInLoop(dispatch_at_most_16, false); // 下一轮，backend 不会阻塞
  } else {
    arm_earliest_if_needed(); // 保留已有较早 kernel deadline
  }
}
```

物理 arm 从单个 drive 尾部移到同轮正常回调之后。同轮取消无需 arm；其他回调运行到
逻辑 deadline 之后时，下一轮用用户态 continuation 推进，无需新 timerfd arm/read。
真实空闲且 deadline 尚未到达仍必须 arm/read；已有 kernel arm 不增加 disarm，可能
保留一次 stale wake。并未改 spin/count/time 预算、CQ arm/recheck、DMA/lease、wire 或 SDK ABI。
独立 timer 保持原路径。修改只在 Folly adapter 的私有实现，公共 C++ 布局没有变化。

Release 与 ASan/UBSan 均通过 41 个 scenario。新测试覆盖：同轮正常回调或 after-loop
回调关闭两端，物理 settime/read 均为零；同轮慢回调跨过 deadline，第一轮物理
settime/read/dispatch 均为零，第二轮阻塞式 loopOnce 派发两个 owner、一次 continuation，
50ms 防挂死回调未触发。旧代码加新测试会在 `timerArms(*pair) == 0` 处失败；失败原件保留。
原有 16 owner 公平性、future deadline、stale wake、错误回调销毁所有 owner、迁移、
retirement 与跨线程 lease 场景仍通过。LSan 未开启，原因是既有不确定 DMA 隔离场景有意
保留资源；Folly/系统依赖没有在本轮重新插桩。没有真实 URMA 硬件验证或目标收益承诺。

可使用上轮的 `../20261026-u-dispatch-rx/replay-adapter.py` 对当前源码复跑两种 mode，
输出目录必须不存在。该脚本依赖已有 `/root/redis_dev/.build-fbthrift-lab` 和 clang++-19。
`*-commands.json` 保留本轮实际 compile/link 参数；验证前应核对 JSON manifest 的源码哈希。
下一轮用同制品 TCP/URMA control 对照，并检查 settime/read、timer requests、due continuations、
CPU/RPC、QPS、RTT 和 server 写分段。不要用 record 下吞吐替代 control，也不要仅凭 arm 数下降验收。
