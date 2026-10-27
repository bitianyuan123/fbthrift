# W轮传输实现审阅与RX归还握手优化

本轮输入为[0845-001](../../../tmp_log/20261027/0845-001)。目标统计与时延拆解见
[57章](../57-20261027-w-timer-results-and-baseline-gaps.md)，本文件记录源码判断、修改合同及本地反例。
修改基点为`52ec6c6e6e153bbe214f37b8dde309226955e544`；测试清单与哈希见
[transport manifest](20261027-w-transport.json)。本地模拟器测试不表示目标URMA收益。

## 1. 已测timer改动的效果及剩余开销

W的multi client timer settime中位1,253,552次，相比V减少约6.01%；client CPU/RPC
3.158017µs，相比V减少0.91%，仍比同轮TCP的2.050389µs高54.02%。server settime为489,041次，
相比V只减少约0.21%。跨版本时段统计范围重叠，不能将这些差额全部归于after-loop。

client/server Core poll中位6,104,048/3,539,342次，空poll比例约91.98%/88.04%。
这些是生命周期累计，不是业务窗精确速率。`ProgressBatch`可覆盖多次poll，因此不能用
`2 * poll_calls`断言可删除的原子操作数。四端旧record focus返回129且没有读入样本，
本轮没有新的caller证据，旧V的timerfd或urmalab采样百分比不能乘W的CPU/RPC。

共享timer当前策略为：owner先登记绝对deadline，after-loop再决定是否需要物理arm；
只有新deadline已经到期且没有旧物理arm时，才能使用next-turn续跑。未来deadline仍需timer，
已经编程的旧deadline仍可能产生一次stale readiness。after-loop不是“整个迭代以后再也没有工作”，
后续注册的after-loop回调仍可能产生工作。不能通过取消全部物理arm来消除其统计而保持原等待语义。

## 2. 实施：没有待收集RX lease时省略通知握手RMW

源码：[Core.cpp](../../../thrift/transport/urmalab/Core.cpp)，入口为`Resources`、`deliver`、
`collectReleased`、`beginProgressBatch`、`endProgressBatch`和`setReadCallback`。
只修改Core私有实现与Core测试，公开头/布局、SDK 0.2.0/ABI2、wire和provider接口没有变化。

```cpp
// 源码逻辑摘录。outstandingRxLeases只由Core owner访问。
deliver() {
    rx[slot] = kHeld;
    ++outstandingRxLeases;
    read_callback(Lease(resources, slot));
}
collectReleased() {
    list = releaseHead.exchange(empty, memory_order_acquire);
    for (slot : list) {
        --outstandingRxLeases;
        // 原有SEND repost、READ free target、WRITE连续信用规则保持。
    }
}
begin_outer_progress() {
    if (outstandingRxLeases || releaseArmed.load(memory_order_relaxed))
        releaseArmed.exchange(false, memory_order_acq_rel);
    // 原有eventfd计数与有需要时的consume保持。
}
end_outer_progress() {
    if (outstandingRxLeases)
        releaseArmed.exchange(true, memory_order_acq_rel);
    repostReleased();
    if (bulk_mode) pumpBulk();
}
```

`outstandingRxLeases`包含应用尚未归还的lease，也包含已经发布到`releaseHead`但owner尚未
acquire收集的节点。因此，“归还队列当前为空”不能作为省略条件：应用可能仍持有RX lease。
计数为零表示所有已交付lease的归还发布均被owner收集；某生产者仍可能完成其最后的
`releaseArmed.exchange(false)`或eventfd写，但不能再次发布该lease。

计数为零也不保证入口完全没有RMW：外层退出先arm，最终drain随后收集最后一个lease时，
可能留下`releaseArmed=true`。下一次入口保留一次exchange将其清理。其后的纯空轮没有这两次RMW。
真实lease存在时，原acquire/release交换、arm后的最终drain与跨线程eventfd路径全部保留。

### 直接交付入口的回归与修复

`setReadCallback()`可直接交付暂停读取期间已缓存的数据，调用者不必再执行`progress()`。
只改progress握手会产生一个真实回归：此前空轮不再留下`armed=true`，直接交付后的外线程归还
没有eventfd唤醒。新增测试在这个中间版本确定失败，记录在
[missing-direct-arm-result.json](20261027-w-transport/missing-direct-arm-result.json)。

最终实现仅在`!progressBatchDepth_ && read_ && readyCount_`时，为这次直接`deliver()`建立
`ProgressBatch`。已经处在progress内的重入不额外建立scope；空或暂停的callback安装也不建立。
直接交付结束前执行相同的最终arm/drain，不要求调用者人为增加一次poll。

### 并发与寿命合同

- 每个RX lease先增加owner计数再交给回调；只有acquire取得归还节点后才减少计数。Lease析构从不访问该普通计数，也不访问已销毁的Core。
- producer先于最终arm完成交换时，owner acquire取得其发布并最终drain；producer晚于arm则看到true并写eventfd。计数仍为正的归还不跳过这个握手。
- 嵌套progress只在最外层开关通知；final drain期间仍保持depth=1。同步callback消费、callback内重入与下一次新lease交付不会遗漏重新arm。
- `pendingReposts_`重试、READ待执行请求和WRITE信用并不等同于应用持有lease。即使计数为零，最终repost/pump仍执行；未将它们放入省略分支。
- close/retire不因这个计数提前释放arena、segment或DMA引用。应用lease保持Resources寿命；owner销毁后外线程归还仍只访问Resources。CQE完成、信用推进及不确定DMA隔离不变。
- 加入每个RX lease一增一减的普通owner操作，换取合格空scope省去RMW。没有目标机该RMW的self成本权重，不能承诺总体CPU下降百分比，也不能称multi差距已消除。

## 3. 验证与反例

生产源码的release CTest为5/5；Core共68场景。native ASan+UBSan+LSan为7/7，
其中Native使用shim，不是设备测试。Folly adapter单独ASan+UBSan为41场景；adapter沿用
既有不确定DMA保留测试，关闭LSan，不代表无泄漏证明。

新增或扩展覆盖：

- SEND/WRITE_IMM/READ各512次外线程最后归还，和入口、嵌套progress、最终arm竞争；要么owner已收集，要么releaseFd可读。
- 三模式在空闲、同步消费、callback内nested progress与再次持有lease之间交替；重新持有后必须能通过eventfd唤醒。
- 三模式暂停读取、缓存RX、恢复callback并同步交付，再由外线程归还；在下一次poll前验证releaseFd。
- owner close、retire、析构后仍可读已交付RX数据；最后外线程lease归还才销毁Resources。
- 原有65槽×4生产者×3模式×8轮的发布可见性测试、全部未posted重试、末次release驱动READ/WRITE信用测试保持。

独立[计数探针](20261027-w-transport/release-arm-probe.cpp)只在validation副本包装原三个
`releaseArmed.exchange`表达式，增加线程局部计数并执行原交换，不在生产源码增加统计或测试接口。
旧基点连续1024次无lease scope执行2048次exchange，按新断言预期失败；新实现三模式均为0。
持有lease的scope仍为2次；final drain留下的旧true在下一入口仍有1次清理。release及ASan/UBSan
执行均通过。此反例证明删除了指定操作，不是RPC吞吐或真实设备成本测量。

## 4. 本轮审阅但未加入的修改

| 方向与源码 | 审阅结果 | 下一证据或实现前提 |
|---|---|---|
| 多连接active callback再统一进一层driver；`UrmaAsyncTransport::scheduleProgress/runLoopCallback` | 当前Folly `EventBase::swapAndRunLoopCallbackList`已对整批使用一个RequestContextSaverScopeGuard，连续相同context不反复恢复；重新建队列仍须保存每个owner context，不能据此声称省去每callback一次完整context切换。本轮不加这层结构。 | caller明确显示队列/上下文成本，且原型证明能减少真实操作并保留公平、销毁与context合同。 |
| 把绝对one-shot timer变成固定周期timer；`SharedPollTimer` | 能减少settime，但引入相位量化、无工作tick和空闲CPU。它改变等待策略，不是可直接删除的冗余调用。 | 单独参数化实验，固定容量/业务比较CPU、尾部、tick与迟到；不能在本补丁中混入。 |
| 继续减少CQ poll；`NativeProvider::poll` | 当前每次正常前台调用直接poll_jfc，turn1已显式生效；CQ可能在任意时刻到达，跳过会改变推进/等待。空poll多不证明某个poll调用冗余。 | 当前制品caller与容量曲线判定轮询成本，策略实验要同时测时延与CPU；设备通知/退役另有合同。 |
| 强制凑满post16/gather8 | W实际WR/post约1.53/1.97，与当前可用请求和低延迟推进有关。为了计数好看而等批会增加业务等待，不能当作无代价优化。 | 保留实际Part/WR/post分布；若有可在同一已就绪批次内合并的确定重复操作再修改。 |
| 删除MetadataPool/FreeSlotBitmap原子和引用；`MetadataPool::wrap/release`、`FreeSlotBitmap::acquire/releaseMask` | IOBuf可以跨线程释放，注册TX也允许factory在其他线程申请；owner、IOBuf、DMA引用寿命不同。这些操作承担真实同步，不能因当前一次负载未争用就改普通变量。 | 用匹配build-ID的caller定位主成本，另证明可批量归还的同一所有权域；不能删除DMA/IOBuf最后引用保护。 |

本轮只有“未交付/未收集RX lease计数条件下省略通知握手”进入生产代码。
下一轮依[19.W](../19-performance-diagnostics-workflow.md#w-capacity-cost)执行新制品功能与固定资源容量，
不再重复相同两点的微改循环。容量预算变化也影响内存和元数据，不能将新旧C64差额全归该RMW修改。
