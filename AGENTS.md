# fbthrift / URMA 项目上下文

继续本仓库的性能、传输或测试工作时，先读取
[当前工程与性能状态](docs/fbthrift-analysis/CURRENT_STATE.md) 和
[结构化验证状态](docs/fbthrift-analysis/engineering-status.json)。

本仓库 `docs/fbthrift-analysis/` 是当前资料入口；工作区同级
`/root/redis_dev/docs/fbthrift-analysis/` 是早期快照。历史章节、旧会话和旧测试中的
状态应按版本阅读，不能覆盖更新的源码与实测证据。

实现状态、本地软件验证、目标机功能、目标机性能收益分别记账。新的硬件结果或实现
变化落地后，同步更新上述两份状态记录，并链接原始证据；保留历史失败和测量边界。

## 首版性能基线目标（2026-10-26用户纠正）

目标是性能表现、时延拆解、系统分析、瓶颈分析完成，主要性能问题收敛，
在约定负载/资源范围内不存在相比TCP显著的URMA引入瓶颈。
历史L48次或`baseline_v1.py --check`成功仅代表参考结果可复算，不能称性能基线验收完成。
继续工作先核对`docs/fbthrift-analysis/performance-baseline-acceptance.json`与第49章，
未解释的小包吞吐/CPU差距、SDK波动、未命中候选、缺失时延/系统证据必须保持未关闭。
不能以“无需全量采集”“已归档”“实现复杂”替代定点分析、优化和目标复测。
