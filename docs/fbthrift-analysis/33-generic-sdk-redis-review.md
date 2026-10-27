# 独立 SDK 接入复审：Redis GET/SET、跨线程释放与短连接

2026-10-27接入复核：当前SDK为0.3.0/ABI3，真实产物为`UrmaLab::core/native`，没有C ABI、Redis adapter、
外部注册对象发送API或通用ConnectionDriver。下面的Redis路径是标注源码基点的设计对照，不是已经迁移到本SDK的实现。
[64章](64-urma-sdk-application-integration.md)给出当前可运行的打包/消费步骤与所有权约束；
[62章](62-20261027-ab-final-baseline.md)已完成RPC首版带缺陷定版，Redis迁移与新应用验证不是本版前置。

以下日期记录保留当时状态。2026-10-23 I更新：31功能、六项双端退役、两项record全部通过；退役收尾降到30.5–46.3ms而通知数量级不变。短周期timer系统调用得到采样支持，当时新增可选同EventBase共享timer，目标收益待J；详见[37章](37-20261023-i-retirement-and-timer-profile.md)。以下H/G/F.2状态按各自版本保留，当时步骤为19.J。

2026-10-23 H更新：六项双端退役终态已通过，SEND K4的10µs cap提高吞吐并增加系统态CPU；本轮新增退役调度/时钟修改尚待设备验收，见[36章](36-20261023-h-retirement-and-idle-cap.md)。Provider新增默认false的重试提示，旧二进制SDK/派生provider消费者须重新编译。

2026-10-23。源码审阅基点：fbthrift `63764b54afe313c8eb7cceefe01d17b2c3fc5f7d`，
平级 Redis `d06076e7ac125b41bf938220af15cf0238be37af`。本章的 SDK 包装和软件示例是后续修改；
包中 `SOURCE.json` 的逐文件哈希用于确定实际构建内容，不能只用 Git 基点代替修改后源码。
原实现边界见[32章](32-independent-urma-sdk.md)，通用方法见[28章](28-app-on-urma-performance-method.md)。

**当前可以交付 Linux C++20 的 core/native 源码包。Redis 不能只替换链接库就接入。**
本轮新增安装后的独立 SEND 软件示例，覆盖 RESP GET/SET 形状的字节、Unposted 后续推进、
跨线程 RX lease 释放、取消回调和关闭后的窗口复用；它不运行 Redis，不使用网络或设备，
不证明现有 Redis wire 互通、真实 URMA 退役或性能收益。

## 33.1 用户拿到源码包后实际怎样使用

```bash
# 在 fbthrift checkout 导出；输出必须是仓库外的新目录。
python3 tools/urma-package/package.py --output /tmp/urmalab-export-unique

# 在目标架构的构建环境解压，不要求 fbthrift/Folly 源码或在线下载。
tar -xzf /path/to/urmalab-source.tar.gz -C /path/to/new-directory
cmake -S /path/to/new-directory/urmalab-source -B /path/to/core-build \
  -DCMAKE_BUILD_TYPE=RelWithDebInfo -DURMALAB_NATIVE=OFF \
  -DURMALAB_FOLLY=OFF -DCMAKE_INSTALL_PREFIX=/path/to/sdk
cmake --build /path/to/core-build --parallel 4
ctest --test-dir /path/to/core-build --output-on-failure
cmake --install /path/to/core-build

# 安装后的独立消费者，只通过 CMake package 查找 SDK。
cmake -S /path/to/sdk/share/urmalab/examples/stream_consumer \
  -B /path/to/consumer-build -DCMAKE_PREFIX_PATH=/path/to/sdk
cmake --build /path/to/consumer-build --parallel 4
ctest --test-dir /path/to/consumer-build --output-on-failure
```

| 环节 | 必需依赖 | 是否在线 | 没有完成的工作 |
|---|---|---|---|
| core 源码编译 | Linux、CMake ≥3.24、C++20 编译器/标准库、Threads | 不下载依赖；依赖须预先安装 | 不生成 Thrift IDL，不构建 Folly/Thrift 编译器 |
| native 编译 | 上述依赖及与部署 SDK 匹配的 URMA 头 | 本地 `-DURMALAB_NATIVE=ON -DURMA_INCLUDE_DIR=...` | 不分发 vendor SDK，不自动安装驱动 |
| native 运行 | 同架构/ABI、liburma、provider、设备/权限和配置 | 是否联网由部署负责 | liburma 的存在不证明设备可用或模式合同成立 |
| 应用链接 | `find_package(UrmaLab 0.3.0 EXACT CONFIG REQUIRED COMPONENTS core native)` | 仅安装目录 | C++ ABI 未承诺跨工具链/跨版本稳定；旧0.1/0.2 EXACT请求明确拒绝 |
| 控制面接入 | 地址、认证、异步建链、Endpoint 交换和超时 | 由应用部署决定 | SDK 没有通用 TCP listener/bootstrap 客户端 |

只需要 core 时请求 `COMPONENTS core` 并链接 `UrmaLab::core`；native 链接
`UrmaLab::native`，依赖传递包含 core、Threads 和必要的动态装载库。
消费者不需要 SDK 头，公开 `NativeProvider.h` 没有 vendor 类型。
x86 本机生成的 SDK 二进制不能复制到 AArch64 执行；源码包可在目标架构的离线构建环境重新编译。

```cmake
# 也可在应用构建中嵌入解压后的源码。目录不必命名为 urmalab。
set(URMALAB_TESTS OFF CACHE BOOL "" FORCE)
set(URMALAB_INSTALL OFF CACHE BOOL "" FORCE)
add_subdirectory(/path/to/urmalab-source sdk)
target_link_libraries(my_application PRIVATE UrmaLab::core)
```

```cpp
#include <urmalab/Core.h> // build tree 与安装目录采用同一种包含路径
```

本轮修复前，构建树的 PUBLIC include 仅指向模块根，安装后的头却位于 `include/urmalab/`；
上述包含方式在 `add_subdirectory` 中失败。本轮 CMake 用 `configure_file(COPYONLY)` 建立跟踪源头更新的
构建期目录，保留已有平铺包含方式；不维护第二套头文件实现。打包器同时验证源码目录改名后的嵌入构建、
安装目录迁移和外部消费者。[CMake](../../thrift/transport/urmalab/CMakeLists.txt)、
[打包器](../../tools/urma-package/package.py)

## 33.2 能复用什么：接口是 C++ 对象，不是 socket 替换层

```text
Application
  connection/bootstrap/authentication + scheduler + buffer/parser contract
          |
          v
Core: ordered byte stream + SEND / WRITE_IMM / READ + credits + leases
          |
          v
Provider: prepare/connect/post/poll/arm/retire
          |
          v
NativeProvider: SDK/context/registered segment/import/queue/CQE lifetime
```

`ProcessMemoryPool` 提供进程域内的全局 TX 槽和独占 RX/control 窗口；`NativeProcessPool`
复用 context、注册和导入缓存。它们不提供通用变长对象分配器、任意地址注册句柄、应用对象 pin API，
也不为不可信 peer 自动建立硬件隔离域。一个导出 segment 覆盖同权限域池；窗口范围校验不是独立内存保护边界。
[公共接口](../../thrift/transport/urmalab/Core.h)、[进程池](../../thrift/transport/urmalab/ProcessMemoryPool.h)、
[native 域](../../thrift/transport/urmalab/NativeProvider.h)

`Core::write` 只接收由**该 Core**借出的 TX `Lease`；相同进程池中另一连接的 lease、RX lease 或任意
`ub_registered_span` 都不能直接提交。`Core.cpp` 的验证条件包括：

```cpp
// Core.cpp:459 起的实际合同，节选逻辑。
if (!part || part.receive_ || part.resources_.get() != resources_.get()
    || !part.size()) status = Status::Invalid;
// 拒绝也 reset 所有输入 lease，并且同步调用一次 callback。
```

因此“进程共享注册池”不等于“任意已注册对象可以由任意连接直接发出”。当前公开 `Lease` 无 clone/slice
所有权构造 API；RX 是只读，`mutableData()` 返回空，`resize/trimStart` 拒绝 RX。
如果 parser 只消耗一部分，应由桥接层保存 `Lease + offset`，最后引用释放前不归还 credit。
不能把 `Lease` 的地址强转成 Redis 的 SDS 或 registered span。

现有 Folly adapter 接了 `AsyncTransport/IOBuf` 及 Thrift 的两个扩展接口，未进入独立包。
Rocket 的监听、hello、预备连接管理留在 `TransportFactory`。SDK 的 `Endpoint` 是固定 160 字节的
wire 描述，不包含通用地址解析、认证和应用版本协商；不能直接将它当作已认证连接。

## 33.3 用真实 Redis GET/SET 路径检查六个合同

Redis 的连接层是 C 函数表 `ConnectionType`，含 read/write/writev、短写、pending output、
事件循环绑定、延后回调和阻塞模式，不是只含三个 I/O 函数。
[src/connection.h:49](../../../redis/src/connection.h)、
[src/urma.c:1344](../../../redis/src/urma.c)

| 合同 | Redis 当前源码事实 | 接入此 SDK 需要补什么 |
|---|---|---|
| 连接/协议 | `ub_stream` 有自己的 TCP 控制消息、HELLO、credit/FIN、wire 1–6；native Endpoint 采用另一 UBL1 布局 | C opaque wrapper；双方单独启用新 transport；异步 bootstrap、认证和版本拒绝，不能与旧端直接互连 |
| owner/事件 | `urmaProcessActiveCq` 有界推进；实际命令回调延后到持久化屏障之后 | 将 Core 的同步 read/write/error 回调变成就绪记录，接到 ae 的正确阶段；CQ fd、release fd、async fd 和 timer 各有进度来源 |
| GET 输出 | `BULK_STR_REF` 展开 RESP 前缀、对象、CRLF；注册对象走 `connUrmaWritevSources` | 第一阶段显式 copy 兼容普通 writev；直接对象发送需新增外部 registered-region/source-pin 合同，当前 Lease API 不支持 |
| SET 输入 | 大参数可使用 registered SDS querybuf，并在满足连续/完整条件时移交给对象 | RX lease 是有限连接窗口，不能直接永久成为 DB value；要么显式物化，要么另做注册对象目标 READ/存储管理 |
| 回压 | 短写返回已接受前缀，剩余回复仍由 Redis 管理；EAGAIN 后可写恢复 | Core operation 接受、Provider post 与 Redis 返回字节数分开；有界 staging/请求表/回调排队和可写恢复，不能把 `Status::Ok` 当字节数 |
| 关闭/资源 | 先解除 ae 事件和业务回调，再维护退役；fork child 不操作父进程 DMA 状态 | 预留退休容量；C 回调存活期；取消只结束业务等待，DMA 与最后 lease 不随之释放；补 fork 进程身份防护和验收 |

具体差异不能被 C ABI 包装消除：

```c
/* Redis src/urmatransport/ub_stream.h:223–237，已有 API 合同。
 * 返回一个接受前缀；未接受后缀仍归调用者，handle 继续存在。
 */
ssize_t ub_stream_write_registered_ready(
    ub_stream *, unsigned handle, size_t offset, size_t length, unsigned *ready);

/* SDK Core.h:212–214，另一种合同。
 * 接受或拒绝都消费全部传入 Lease；结果通过一次 callback 告知。
 */
// Status Core::write(Lease* parts, size_t count, WriteCallback, void*);
```

C wrapper 应逐函数定义返回值和所有权，不能给上面两个函数换同名 typedef 后转调。
建议未来普通 C `writev` 接口保留“输入返回后可复用”的复制语义，另立 move-only 的 registered lease API。
wrapper 必须将构造/初始化异常映射为状态，回调不得抛出异常；Core 返回 `Status::Ok` 之后仍可能已在
`pump()` 中遇到 provider 错误并同步调用回调。桥接请求表必须在调用 `write()` **之前**建立。

GET 的源码链：

```text
networking.c processEncodedBufferForWrite
  → prefix + registered robj/SDS payload + CRLF
  → connUrmaWritevSources
  → ub_stream_writev_sources_ready_checked_pid
  → provider pin/local CQ/safe retirement
  → owner-thread decrRefCount
```

[networking.c:2675](../../../redis/src/networking.c)、
[networking.c:2836](../../../redis/src/networking.c)、
[urma.c:1126](../../../redis/src/urma.c)。`urmaSourceRetain/Release` 明确断言 Redis 主线程；
`ub_source_ref` 将源 lease 绑定到首次 pin 的线程，其他 reaper 不能任意执行对象析构。
[ub_stream.h:14](../../../redis/src/urmatransport/ub_stream.h)

SET 的源码链：

```text
registered querybuf allocation/growth
  → registered read or ordinary copy
  → RESP bulk validation
  → complete large bulk owns querybuf, or materialize argument
  → DB object lifetime
```

[networking.c:201](../../../redis/src/networking.c)、
[networking.c:3651](../../../redis/src/networking.c)、
[sds.c:274](../../../redis/src/sds.c)。Redis 注册对象池的 pin 带 context/epoch/generation/PID，
miss 是 try 操作，不同步注册；它解决的是数据库对象寿命。[ub_registered_pool.h](../../../redis/src/urmatransport/ub_registered_pool.h)
SDK RX 窗口解决连接的有限接收信用，两者不能直接互换；否则几个长寿命 SET value 即可占满窗口，停止后续请求。

## 33.4 新的软件场景验证了什么

源文件：[examples/stream_consumer/main.cpp](../../thrift/transport/urmalab/examples/stream_consumer/main.cpp)。
它从安装 SDK 编译，只链接 `UrmaLab::core`，自带限定 SEND 的单 owner 内存 provider。
provider 的 memcpy 仅模拟设备拷贝，返回 endpoint 使用 `SIM1` 标记，不能与 NativeProvider 建链。
每端两 TX 槽、两 RX 槽、一个连接窗口，SEND payload 上限 64 字节；不是 benchmark。

```text
SET k v bytes → Core enqueue
  provider Unposted；没有 CQ，也没有完成回调
  应用再次安排有界 turn → SEND完成 → server收到RX lease
server发送 +OK
  worker只释放RX lease → release fd就绪
  owner consumeReleaseEvents + progress → 原RX槽重新post
GET k → server发送 $1\r\nv\r\n
  client保留RX lease
另一个GET已进入Core但provider仍Unposted → close
  Cancelled回调恰好一次；retire为软件provider证明，无真实DMA
销毁两个Core
  client RX window仍占用1，不能重新借出；lease内容仍可读
worker释放最后RX lease
  window占用归零，下一连接可借用
```

测试区分三种事情：

```cpp
Status::Ok                 // Core 接管本操作，不是 Redis 命令成功。
WriteResult{Ok, bytes}     // 传输写完成，不证明 DB 执行或持久化完成。
response == "+OK\r\n"       // 本软件例子的固定回应，不是运行 Redis 命令处理器。
```

示例故意按完整固定字符串检查 GET/SET 字节，未实现通用 RESP parser、数据库、TTL、pipeline、AOF 或复制。
其收件箱使用普通 string 复制，发送前也将命令文本复制入最终 TX lease；不能把它称为端到端零复制示例。
跨线程只执行 `Lease::reset()`，不并发调用 Core owner API，不执行 Redis `robj` 引用操作。

## 33.5 关闭、错误与背压必须可编程

[28章](28-app-on-urma-performance-method.md)的六个合同足以覆盖问题类别，接入验收还需要每个接口的执行表。
下面是 SDK 现状及桥接要求，不是新增 C ABI 已实现的声明：

| 调用/事件 | 当前语义 | 桥接层必须保持 |
|---|---|---|
| `acquireTx()` 空 lease | 关闭或容量耗尽，未注册新内存 | 判断状态并回压；普通堆回退须显式策略，不宣称严格零复制 |
| `write()` 拒绝 | 所有输入 lease 被消费，回调同步一次 | 不再重用输入指针/handle；请求表能承受同步完成 |
| Provider `Unposted` | 明确未提交，Core保留操作 | 调度下一 turn；不能只等不存在的CQ中断 |
| Provider `Uncertain` | 可能有DMA，Core失败并保留资源 | 不重新发整条SET，也不自动切TCP重放 |
| read 回调暂停 | 持有lease会占用RX信用 | 连接和应用持有量有上限；解析部分消费不能提前返还整槽 |
| `close(TimedOut/Cancelled)` | 终结业务回调不等于撤销DMA或远端执行 | 给调用方报告结果未知，不把timeout映射成可安全重试 |
| provider retire 成功 | 队列不再访问arena | 仍须等待外部lease/资源引用释放才回收窗口 |
| 最后跨线程lease释放 | 资源通知/引用释放可以发生在worker | Redis对象析构仍回到其owner；不把释放注册槽能力泛化成所有应用对象线程安全 |

`Core::retire()` 是可能阻塞的控制 API。真实事件循环应先解除回调/事件源，移交 `resources()` 给预留容量的
`RetirementService`；服务对象必须活过任务与最后引用。示例为简洁直接调用同步软件 retire，不建议照搬到 ae 热路径。
公开 SDK 当前未提供 Redis 所需的 fork/PID guard，`ArenaMemory` 也未自行设置 `MADV_DONTFORK`；
不能因为 vendor SDK 可能有 fork 支持就省略应用验证。现有 Redis 在 `connUrmaClose` 的 PID 检查和注册池 fork
边界需保留或等价实现。[Core.h:243](../../thrift/transport/urmalab/Core.h)、
[urma.c:949](../../../redis/src/urma.c)

## 33.6 渐进接入与本轮交付

| 步骤 | 进入范围 | 必须通过的检查 |
|---|---|---|
| 当前独立SDK | 同源C++库、源码/安装包、独立软件消费者 | 同一包含方式、迁移目录、运行依赖闭包、lease/retry/close软件检查 |
| C桥接试验 | 独立C harness，不替换Redis生产transport | opaque类型、版本/size、异常边界、短写/消费语义、同步回调、owner/PID检查 |
| 单独Redis transport选择 | 两端新bootstrap与wire，先普通copy合同 | GET/SET值、分片/多命令、慢消费者、ae屏障、重入、断连、fork、资源上限 |
| 注册对象接口 | 单独设计source pin和持久目标存储 | GET保留对象/完成前改写，SET DB寿命不占死RX，epoch/domain与partial/uncertain |
| 目标性能与长稳 | 固定制品/负载/内核/内存环境的TCP与新transport | 同窗CPU/请求、RTT/P99、copy范围、actual WR/CQE、FD/注册池/退役收敛 |

本轮已落实两个可本地核验的改动：构建树公共头路径修复；安装后 stream consumer 与打包验收。
没有把尚未定义的外部 registered source、C ABI、Redis fork/ae桥接伪装成已完成库接口，也没有迁移 Redis 生产源码。
本地结果见[SDK复审验证](validation/20261023-sdk-redis-review.json)。真实设备和 Redis 接入验收仍未完成，
本轮未访问或修改目标环境。
