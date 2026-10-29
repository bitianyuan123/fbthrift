# 独立库与 fbthrift 的职责

通用传输实现已迁入 [urmalib](https://gitcode.com/m0_55516326/urmalib)。
本轮验收的库提交为`ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec`。
fbthrift 从安装包链接 Core、native 和可选 Folly 组件；不再保留私有实现。
现有 RPC wire、SEND/WRITE_IMM/READ、注册 IOBuf 和完成处理算法保持。
本次软件回归通过不代表新的硬件性能结论，原已知缺陷交付和严格性能目标未通过的状态不变。

## 库与应用各自执行什么

```text
fbthrift                         independent urmalib
TransportFactory::connect()
  validate(Options)
  submit(setupExecutor) --------> makePreparedCore()
                                  RetirementService::reserve()
                                  makeNativeProvider()
                                  Core(config, provider, processPool)
  TCP hello: magic+Endpoint <---- Core::endpoint()
  submit(setupExecutor) --------> Core::connect(peerEndpoint)
  construct UrmaAsyncTransport -> FollyTransport(EventBase, Core, retirement)
  RocketRoutingHandler          [handshake completed]

Rocket encode
  getIOBufFactory() -----------> FollyTransport::getIOBufFactory()
                                  return cached factory_
                                  registered Lease -> IOBuf
  writeChain(IOBuf) -----------> FollyTransport -> Core -> Provider

EventBase callback -----------> FollyTransport::drive()
                                  CQ completion -> Core -> registered RX lease
  Rocket read callback <------- movable IOBuf / IOBuf chain

connection close ------------> Core::close()
                                RetirementService::submit(resources)
                                background worker waits for DMA safety
                                and last application reference
```

`TransportFactory.cpp` 仍处理 URMARPC3 magic、TCP hello 封装、Wangle admission、
Thrift worker 和 Rocket 路由。hello 内的 160 字节 `Endpoint`、注册资源、对端导入、
CQ/信用、超时轮询和内存寿命属于库。TCP 只用于现有建链流程，没有改为数据 fallback。
通用资源准备与取消回收从 Factory 移走；选择配置及把结果交回 EventBase 仍由应用负责。

| 代码 | 实际责任 | 为什么位于这里 |
|---|---|---|
| 库 `Core.cpp`、`NativeProvider.cpp` | SEND/WRITE_IMM/READ、segment/Jetty、CQ、信用、DMA安全 | 不理解业务协议 |
| 库 `FollyTransport.cpp` | AsyncTransport、注册IOBuf工厂、写入/接收回调、EventBase/CQ/timer驱动 | 只依赖Folly，不依赖Thrift/Rocket |
| 库 `ProcessMemoryPool.cpp`、`ArenaMemory.cpp` | 预注册池、窗口、槽租约、大页和回退 | 通用资源机制 |
| 库 `PreparedReservoir.h` | 预备资源有界储备、异步补充、失败和停止 | 不依赖Thrift Options或路由 |
| 库 `NativePreparedCore.cpp` | 冷准备、预留退役容量、未交给传输前取消回收 | 不应在应用重复维护DMA资源寿命 |
| 本仓 `UrmaAsyncTransport.h` | `BufferedTransport`/`IOBufFactoryProvider`转发与`rs`协议标识 | Thrift的能力发现和Rocket约定 |
| 本仓 `TransportFactory.cpp` | listener/client工厂、hello封装、Wangle生命周期、Rocket接入 | 应用协议与框架职责 |
| 本仓 benchmark/serializer | 业务方法、RESP之外的RPC编码、请求计时和吞吐统计 | 库不能解释业务请求 |

旧 public 头路径保留为 `<urmalab/...>` 转发；通用 `.cpp`、C runtime、generic tests 已移出本仓。
本仓只留薄绑定测试和 FakeProvider 测试夹具。CPU探针的旧Python入口转发到独立库。
TCP benchmark 的小型空闲位图是通用位操作工具，不处理URMA资源；保留本地实现使TCP-only构建不依赖SDK。

## 所有权交接

```cpp
// setup/refill executor: cold path; never per RPC
prepared = urmalab::makePreparedCore(queues, native, retirement, processPool);
// prepared owns Core and reserved retirement slot
prepared->core->connect(peerEndpoint);

// EventBase: allocate object storage before moving the retirement reservation.
// storage is a unique_ptr<void> with an operator-delete deleter (see establish()).
storage = allocate_object_storage(sizeof(UrmaAsyncTransport)); // pseudocode
slot = std::exchange(prepared->slot, std::nullopt);
transport = new (storage.get()) UrmaAsyncTransport(
    evb, move(prepared->core), retirement, local, peer, strict, slot, polling);
storage.release();
prepared.reset(); // no longer owns Core or the slot

// cancellation before handoff: library destructor
PreparedCore::~PreparedCore() {
    if (!slot) return;
    if (!core) retirement->releaseReservation(*slot);
    else {
        core->bindOwner();
        core->close();
        retirement->submit(*slot, core->resources());
    }
}
```

上面是与 `Handshake::establish()` 对应的简化流程；分配失败发生在交接前，构造失败由传输的退役保护负责。完整异常处理、超时和Wangle回调见源码。
取消不会直接证明DMA停止，也不会提前归还仍由应用IOBuf持有的内存。
新增库测试验证：未创建Core的失败归还预留容量；创建后取消进入后台退役；
应用仍持有资源时不能重新借出容量，最后引用释放后才能重新接纳。

## 构建与共享库

标准接入使用 `-DTHRIFT_URMA=ON -DURMALIB_PREFIX=/path/to/install`。
`--urmalib-source`/`URMALIB_SOURCE_DIR` 只用于显式开发构建，不复制SDK源码。
无独立Folly安装包时可以借用当前应用的Folly target构建并安装SDK子目录，
随后切回PREFIX模式完成安装消费者验证。[完整构建命令](../../tools/fbthrift-build/README.md#8-使用独立-urma-库构建)

C++ `UrmaLab 0.3.0/ABI3` 与 C `UrmaLib 0.2.0/ABI1` 分别导出。
保留 `apache::thrift::urmalab` 名称是C++源码兼容安排，不表示库链接了Thrift。
两个既有wire协议没有合并，不声称C/C++连接或注册domain可以互通。

Core/native支持static和shared。Folly组件默认STATIC+PIC；仅当实际Folly target为
SHARED_LIBRARY且请求共享SDK时，才构建共享Folly组件。
不能把静态Folly分别合入适配器so与应用：本地曾观察到MemoryIdler gflag重复注册，
使应用在启动时退出。已通过匹配依赖类型修复，不用关闭gflag检查掩盖重复初始化。
详细失败与修复见[软件记录](validation/urmalib-mechanisms/shared-folly-regression.json)。

构建工具记录独立库头文件、库文件和应用制品hash。硬件分发入口将实际链接的
`liburmalab_*.so` 放在私有`install/lib`，通过`$ORIGIN/../lib`加载，并随应用分发。
不替换系统liburma。`THRIFT_URMA=OFF`不需要库；CTest注册也随配置更新，不复用旧URMA测试目录。

## 软件验证与测量边界

[结构化证据](validation/urmalib-mechanisms/validation.json)保留命令、结果、源码身份和日志。
本地独立源库static/shared各10项；实际安装库消费者static/shared各13项；TCP-only9项；
构建/身份/分发离线测试107项；打包3项；CPU探针功能16项均已通过。
共享组使用shared Core/native和static Folly，不能写成已验证shared Folly。
最后使用正式 `build.py` 从安装包构建13个目标，再通过13项CTest；
实际分发helper复制13个程序及两个SDK共享库到独立目录，验证加载路径来自私有`install/lib`，
并执行11个确定性软件测试。见[构建身份](validation/urmalib-mechanisms/installed-build-helper.json)
和[重定位记录](validation/urmalib-mechanisms/runtime-relocation.json)。

Core、Arena、ProcessMemoryPool、NativeProvider、PollingPolicy等7个文件与迁移前逐字节一致。
Folly类重命名并去除两项Thrift继承；注册IOBuf/CQ/EventBase算法保留，原完整测试改为消费公开安装接口。
Prepared冷路径除新增空retirement参数检查外保持原逻辑。

本次没有访问UB设备、运行目标机负载或重新打开原性能基线。
本地FakeProvider与native ABI shim验证接口及生命周期，不能证明硬件DMA、CPU成本或时延无回退。
新安装制品的硬件验收应比较相同配置/负载的迁移前后功能和性能；原AA缺陷仍保留，
不因库化成功而宣称已消除小包、C1或尾延迟差距。
