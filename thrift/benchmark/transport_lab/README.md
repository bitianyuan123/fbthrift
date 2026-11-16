# TransportLab：可控 Rocket RPC 负载

TransportLab 是真实生成客户端/服务端的 C++ RPC 程序。它通过同一业务方法对照 TCP 与 URMA，不是裸传输原语测试。

| 入口 | 内容 |
|---|---|
| [开发者指南](../../../docs/urma/developer-guide.md) | 依赖、IDL 生成、构建目标、手工双端启动 |
| [配置参考](../../../docs/urma/configuration.md) | 客户端/服务端参数、线程、并发、注册资源及采样 |
| [测试指南](../../../docs/urma/testing.md) | 负载、功能、稳定性、性能与 perf/BPF |
| [综合性能](../../../docs/urma/performance.md) | 统计分母、阶段解释、实测结果和剩余问题 |

```text
TransportLab.thrift → thrift 编译器 → generated client / processor
client.cpp → RocketClientChannel → AsyncTransport → server.cpp handler
```

| 方法 | 数据行为 | 执行位置 |
|---|---|---|
| `noop_cpu` / `noop_evb` | 空返回 | 工作线程 / EventBase 事件线程 |
| `echo_cpu` / `echo_evb` | IOBuf 字段；shared 或 serialize_copy | 工作线程 / EventBase 事件线程 |
| `serialize_cpu` / `serialize_evb` | 普通 binary/string 字段编解码 | 工作线程 / EventBase 事件线程 |

客户端为异步负载发生器，`connections=K`、`inflight=C` 为全局总数；按 IO 线程静态分配。闭环在完成后补发，开环按固定间隔计划到达。建链不计入 RPC RTT；连接循环另记录 setup/close。未采样 control 与 app/perf/BPF 诊断分开运行。

关键源码：[IDL](TransportLab.thrift)、[client.cpp](client.cpp)、[server.cpp](server.cpp)、[TransportConfig.h](TransportConfig.h)、[ClientStageProfile.h](ClientStageProfile.h)、[ServerStageProfile.h](ServerStageProfile.h)、[StageProfile.h](StageProfile.h)、[SchedulingProfile.h](SchedulingProfile.h)。

本地 software-provider 与原生 TCP 用例能检查接口、回调、内容和寿命；真实 URMA 三模式、设备故障、稳定性及性能须在匹配 SDK 的双机上验收。原生 fbthrift stream/sink/interaction 测试不会由本目标自动改走 URMA。
