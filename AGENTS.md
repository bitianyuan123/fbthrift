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

## 2026-10-27首版已知缺陷交付已完成

用户允许短期难以关闭的问题以明确缺陷交付。1325最终日志完成唯一最后候选：派发预算16→1
虽吞吐+16.40%、平均RTT−11.14%，但P99+22.37%违反事先5%上限，因此已选择原AA定版。
当前入口19.AB、报告62、baselines/fbthrift-urma-rpc-v1-final.json。旧AA快照不可变；
版本release_status=complete、release_quality=known_defects，原严格性能目标false，剩余候选和本版必需采集均0。
不得再运行历史AA/AA.R作为本版前置、增加候选/全景采集或以研究完备条件重新打开交付。
后续研究须有新的用户任务；缺陷和未测范围始终保留，不能改写为无URMA附加瓶颈。
选定旧AA与最后观测安装的新制品SHA不同，未自动回滚，不能把版本选择当成已部署。
