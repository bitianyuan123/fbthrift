# 1009-002 固定资源容量证据复算

输入为 `tmp_log/20261027/1009-002`（620 行、316013 字节）；仅读取已保存终端和固定 Git 源码，不连接测试机、不执行 RPC。输出为 `evidence/20261027-x-results.json`。调用先前 T/S/R/Q 校验函数复核 RPC、CPU、计数器和同请求阶段；W 只用于明确标注的跨版比较，V 用于核对旧 record 身份与样本库存。

从仓库根目录执行：

```bash
python3 -B docs/fbthrift-analysis/validation/20261027-x-results/analyze.py --check
python3 -B docs/fbthrift-analysis/validation/20261027-x-results/test_analysis.py
```

28 项测试验证分页、双端 SHA、固定资源、三点交错顺序、CPU 差额、时延分区、采样、旧 record 库存和不完整解码边界；包含篡改资源/标签/部分占比/原始尺寸后的拒绝检查。`manifest.json`记录输入、依赖脚本、证据和测试的 SHA-256；文档入口和主报告不在清单内。

## 本轮覆盖

- 31 标准功能 + 6 容量条件字节验证 + 18 control + 2 C64 app = 57 对；无新 record。
- control 业务分两页打印 15+3 条，CPU 分两页打印 5+1 个条件，末尾游标均为空。app、前 4 线程和 CPU 页面完整；线程打印主动省略 36 条，不能称完整线程清单。
- server 为 clean `a8cb96776672e606f0564ccabae908036647f847`；同双端 SHA 用于 control/app。client checkout 未独立打印。
- C16/64/256、K4、64B `serialize_cpu`、闭环异步；client1IO、server1IO+3CPU，绑定 CPU/NUMA 不变。URMA SEND/SG8、shared10µs、active/min8µs、turn1/25µs。
- 三点统一 TX/RX1040、maxParts1040、maxWrites512、slot8192；实测每连接14MiB HugeTLB注册arena，K4每端56MiB，不等于进程全部内存。

| C | TCP/URMA QPS 中位 | TCP/URMA RTT 均值 µs | TCP/URMA client CPU/RPC µs |
|---:|---:|---:|---:|
|16|117264.60 / 126089.73|129.192 / 110.566|2.85547 / 4.28309|
|64|166229.60 / 181547.20|353.676 / 308.820|2.08406 / 3.12963|
|256|211854.47 / 206692.73|1095.335 / 1105.819|1.86351 / 2.99426|

C64 URMA CPU/RPC高50.17%，三次配对差+48.78%到+52.54%，重复范围分离。C256吞吐中位低2.44%，但范围轻微重叠、一个配对+0.04%，应表述为吞吐优势消失，不能称每次必然回退；CPU/RPC高60.68%，范围分离。C64→C256 URMA仍增吞吐13.85%、平均RTT增258.08%，没有证明设备极限或完全平台。

C64 app同请求六段（TCP/URMA，µs）为：2.9685/3.3396、1.1053/1.3931、104.0174/93.3569、0.6866/0.6901、36.6679/46.0254、4.5582/18.1348；总和150.0039/162.9399，样本2808/3094。提交后段是 AsyncTransport handoff 到回调的墙钟时间，不是纯设备或网络时延。不能用这些独立服务端样本减客户端RTT，也不能加P99。

全 URMA 条件 pool miss、credit stall、copied TX/RX、协议/写入错误为0，major fault为0。C64 URMA空轮询率client91.93%/server87.88%；C256升为95.85%/92.62%，client timer settime/read约151.23万次（生命周期计数）。C64进程RSS峰值中位client285.60MiB/server385.38MiB；堆内存和provider资源另占显著空间，不能用56MiB注册arena替代RSS。它们不证明CPU每RPC因果来源。

## 旧 record 只读补印的边界

四端 `perf script` 均返回0，0.54–1.86秒内读出29294个样本头，数量与V库存一致，原件stat未变。但四端分析状态均为partial：invalid samples分别1603/372/2050/888，URMA深度127截断2005/1171；工具未发现支持`dsoff`，地址区间解析为0。旧应用ELF和当前路径身份不匹配，server旧build-ID缓存候选亦不匹配。具名帧身份、未知地址和部分caller仍保留；完整event分母为false、完整占比为null。不能将这些部分caller权重解释为当前版本CPU成本，也不能与原始flat self混合。

性能验收仍为 `not_established`。新CPU差距、写等待、容量伸缩和内存成本需要定向因果验证；W→X还同时改变制品和每连接注册arena4→14MiB，跨版小幅变化不能单独归于空RX原子操作省略。
