# M 首项 SDK bind 失败：终端证据复算

原文是用户粘贴附件的逐字节副本：`../../evidence/20261026-m-sdk-bind-terminal.txt`。复算结果是 `../../evidence/20261026-m-sdk-bind.json`，保留全部 10 条 JSON event 和原文行号。

本次计划 18 对进程，只启动首个 64B SEND_LAT。server 先被确认存在自有监听 socket；随后两端均退出 255，stderr 均为 `Failed to bind jetty: 0!`，无性能表。回收检查时两端已退出，没有发送 TERM 或 KILL。其余 17 对未启动。`execution_seconds=0.2645094500039704` 是 runner 的执行区间，不能作为 SDK 操作、建链或整个脚本的耗时。

`reference-excerpts.json` 固定了 Redis 原始历史日志和 UMDK 参考源码的行段、原文件 SHA256、片段 SHA256。Redis `20261012/2038-011/study.log` 的同一 perftest SHA 在显式参数组失败，在简化默认参数组成功；两份成功表之前都有 priority、shared-JFR、动态 Jetty-ID 提示。历史成功使用 localhost，不能冒充当前双机结果。二进制 SHA 相同也不能证明动态库、驱动、设备状态相同。历史参数同时发生多项变化，没有单独证明 `order_type` 或队列参数是根因。

UMDK `adcf6e5c624a633aeff9df423c3458c822a55e28` 的打印参数是循环下标 `i`，不是 `urma_bind_jetty()` 返回值或 errno。目标二进制与该参考源码的对应关系未知；现有终端文本没有实际 bind 返回值。旧 Redis 第二 context 的 RX EID 异常发生在 bind 成功后，不能用它诊断当前首项建链失败。

在 fbthrift 仓库根目录执行，无需设备、网络或第三方 Python 包：

```bash
python3 -B docs/fbthrift-analysis/validation/20261026-m-sdk-bind/analyze.py \
  --output docs/fbthrift-analysis/evidence/20261026-m-sdk-bind.json
python3 -B -m unittest discover \
  -s docs/fbthrift-analysis/validation/20261026-m-sdk-bind -p 'test_*.py' -v
```

当前工作区同时存在 sibling `redis` 和 `umdk` 仓库时，可加 `--verify-external-sources` 核对原文件完整哈希。默认复算使用已归档片段，因此单独获取 fbthrift 仓库也能运行。测试验证原文完整性、停止边界、警告反例，以及缺事件、截断、重复、错误成功计数、性能表和身份变化不会被当作完整失败证据。
