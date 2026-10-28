# 2026-10-28 公共注册内存模型审阅

工作基点：fbthrift `4af34e0a17`；原生Redis `498ecd0d6d007db11ddb3aea9428552598a78622`。
本次只新增设计、图及文档导航；无运行时代码、API/ABI/wire修改，无新测试负载。

## 1. 源码事实

| 位置 | 核对结果 |
|---|---|
| Core.cpp writeInput | 拒绝RX和非本Core TX lease，不能直接传任意注册业务对象 |
| NativeProvider.cpp postBatch | 校验唯一arena地址范围；所有本地SGE使用同一segment |
| Core READ与Endpoint | 目的为RX槽；源偏移和远端描述基于既有窗口，不是通用对象目标 |
| NativeProcessPool | 可复用共享context/注册基础，但当前绑定固定传输池布局 |
| Redis networking.c | 引用回复生成头/value/尾iov；正数短写后原回复引用可被释放 |
| Redis db.c/defrag.c | 多引用修改前复制和避免移动提供适配接点；普通引用计数不是跨线程设备pin |
| Redis RESP解析/object.c | 有限大bulk querybuf接管、独占RAW值payload转移；不是任意输入自动零拷贝 |

## 2. 独立审阅后的修正

| 问题 | 文档中的处理 |
|---|---|
| 区域关闭后重新进入分配 | 图分开Open可分配和Closing只等待，不重开准入 |
| 当前WR为0但远端仍有访问权 | 回收条件包含相关远端使用/授权结束；软件generation不替代硬件撤销 |
| 结果回调先失败导致目标析构 | 准入结果、on_result、on_safe_release分开；TransferHold独立保活存储 |
| 异步SET改变原命令语义 | 在合法执行阶段提交，保持pipeline/事务顺序，提交时判断NX/XX |
| 虚拟范围误称物理内存 | 虚拟覆盖、实际锁定/驻留页、重复注册句柄成本分别计量 |

## 3. 验证边界

新图由本地Mermaid渲染并查看，包含准入、失败保留、引用回收和区域关闭分支。
阅读版检查本地链接、锚点、图和浏览器错误；设计伪代码不是已编译接口。
AA基线快照、最终交付清单和原性能验收记录未修改。

最终阅读版：1713处库内链接、280处工作区引用、53张图；无坏链接、缺图、锚点或浏览器错误。

第70章SHA-256：`30e0e11c92610ddd2b2614869a9466fd14adb201a8e277990936eef775f4ee16`。
