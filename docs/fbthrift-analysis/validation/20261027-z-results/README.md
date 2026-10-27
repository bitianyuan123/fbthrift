# 1156-004：旧制品EVB诊断与后续功能门禁复算

输入`tmp_log/20261027/1156-004`：450行、194646字节。仅使用终端原件、X/Y证据、固定Git源码及既有校验函数；
不连接目标机，不执行负载，不改原件。产物为`evidence/20261027-z-results.json`。

从仓库根目录运行：

```bash
python3 -B docs/fbthrift-analysis/validation/20261027-z-results/analyze.py --check
python3 -B docs/fbthrift-analysis/validation/20261027-z-results/test_analysis.py
```

32项测试核对阶段/分页、制品连续性、EVB条件、固定资源、六段同请求分母、采样和profile总数；
负例拒绝错method、children伪装self、样本总数错误、将partial caller升级为完整以及伪造完整事件百分比。
`manifest.json`固定源日志、旧证据、辅助脚本和本轮产物指纹。

## 1. 已采、已印与缺项

| 对象 | 本日志可确认的状态 |
|---|---|
| C64 EVB app | TCP/URMA各1对，共2对完成；app、线程和CPU补印均闭合 |
| C64 EVB record | TCP/URMA各1对、四端完成；两页游标1→null、解码valid |
| 旧C256 URMA client caller | 4191/4191样本头解码完成、原始文件stat未变；调用栈归因仍partial |
| 后续build/deploy与标准功能 | jobs8入口成功，22＋7＋2＝31对功能overview全passed；新SHA/build manifest未印 |
| 第二次jobs128入口 | 复用已存在的functional目录，创建阶段EEXIST；不否定第一轮31对成功 |
| 新制品4字节验证＋12control | 本日志没有执行或结果证据；不能据此判断其他终端是否已经启动 |
| 线程与系统范围 | app只印每端前4线程，省略34条；本轮命令没有新增OS/BPF/UB硬件计数 |

四对诊断仍使用Y轮a8cb制品：server SHA `68037ade…`、client SHA `40dfffbb…`；两端boot ID也未变。
诊断时server源码checkout已是clean `faa439be`，但构建部署发生在这些诊断之后。
因此这些性能和RSS不能计入新描述符池的收益。31功能只有完成摘要，没有打印重建后SHA，
也不能将旧诊断SHA冒充新的功能制品身份。

## 2. C64 EVB性能：单次诊断仍保留相同差距

64B请求/响应、work0、K4、client1IO、server1IO＋3配置CPU线程；CPU/NUMA、1040槽和maxWrites512保持Y轮合同。
URMA为SEND/gather8/shared timer/turn1、8µs spin、10µs固定timer，每连接实际HugeTLB arena14MiB。

| 层 / 传输 | QPS | 平均RTT µs | P99桶上界 µs | client CPU µs/RPC | user / system µs/RPC |
|---|---:|---:|---:|---:|---:|
| app / TCP | 323432.53 | 183.324 | 290.815 | 2.259628 | 1.680702 / 0.578925 |
| app / URMA | 246176.00 | 218.448 | 319.487 | 2.785266 | 2.256259 / 0.529006 |
| record / TCP | 336942.73 | 175.722 | 278.527 | 2.334817 | 1.625634 / 0.709183 |
| record / URMA | 248614.93 | 215.281 | 311.295 | 2.800443 | 2.175648 / 0.624795 |

app的URMA相对TCP：吞吐−23.886%、RTT+19.159%、CPU/RPC+23.262%；record相应为−26.214%、+22.512%、+19.943%。
本轮各条件只有一次，不替代Y轮三次交错control，也不据单次范围证明统计显著性。

当前EVB差额主要在用户态：app的URMA额外CPU0.525638µs/RPC，由user增加0.575557µs、system减少0.049919µs构成。
不能沿用旧C256 CPU方法“系统态更高”的比例解释新EVB场景。
对Y轮EVB control中位数，app吞吐TCP/URMA变化−3.196%/−2.489%，record为+0.848%/−1.523%。
这是不同时间、带仪表的观察；不能称为单独仪表开销，也不是代码修改收益。

## 3. 阶段、线程和系统

本机同请求server六段，TCP/URMA样本5529/4187、drop0：

| 阶段 | TCP µs | URMA µs |
|---|---:|---:|
| readEnd→processBegin | 1.000454 | 1.100517 |
| processBegin→replyReady | 0.460404 | 0.510389 |
| replyReady→processEnd | 0.048220 | 0.053047 |
| processEnd→writeBegin | 0.544292 | 0.591368 |
| writeBegin→writeSubmitted | 39.937778 | 61.713442 |
| writeSubmitted→writeEnd | 4.322641 | 15.507183 |
| 合计 | 46.313789 | 79.475945 |

EVB下回复交接区间只有约48/53ns，主要局部等待移到提交前与完成回调前。
提交前包括IO本轮处理和flush安排；提交后TCP内核接受和URMA CQE/lease寿命语义不同。
不能将局部差额命名为纯设备/网络延迟，也不能从跨机RTT减去这些服务端区间。
JSON同时保存X轮C64 CPU app到Z轮EVB app的阶段对照，明确它是不同时间、执行路径整体变化。

executor wait为15.160/13.970µs，但各自只有**1个样本**，不能当成业务每RPC的worker排队。
EventBase busy均值76.698/10.112µs，idle6.916/3.599µs，样本202/1291；这是另一总体，不与六段相加。
客户端hash请求样本4797/3659，drop0；样本RTT184.274/219.286µs接近全量均值，但未印每连接样本ID。

app进程生命周期平均CPU：client TCP/URMA0.7334/0.5558核、server0.9256/0.6670核；
client近似业务窗平均CPU0.7308/0.6857核。TCP/URMA进程生命周期不同，不能拿两端生命周期CPU除业务RPC得同窗成本。
server没有同业务窗CPU/RPC；client proc上下界TCP仅lower，URMA完整bounded，getrusage近似业务窗仍独立保留。
client业务窗major fault均0、minor各2；server生命周期major fault均0。

最忙client线程runqueue等待TCP/URMA0.358/3.612ms，server IO0.120/0.636ms，均是各自记录窗口累计量。
client业务窗自愿切换129556/742141；高切换计数本身不是调度等待时间。
app峰值采样RSS client28.05/304.38MiB、server95.05/370.31MiB，包含app仪表分配及旧描述符矩阵，不能与无仪表control直接归因比较。

URMA app生命周期Core poll计数client/server6655184/4190675，empty比例88.849%/85.639%；
timer settime/read各884734/585082。WR/post约1.488/1.887，Part/write9.127/14.150，gather Part/WR6.295/7.516。
该统计窗口含预热/排空，不能直接归一到业务窗RPC。copy、pool miss、credit stall、协议/写错误和uncertain均0，只排除这些计数覆盖的问题。

## 4. 新record与旧caller证据

新record四端17961样本：TCP server/client4874/4327，URMA4575/4185；解码1.457–1.563秒。
四端self/children表完整、reported lost0、应用DSO匿名self0。全self分母保留，Top8/Top4不是全量明细。

| self指标 | TCP server | URMA server | TCP client | URMA client |
|---|---:|---:|---:|---:|
| kernel DSO | 25.08% | 12.57% | 28.19% | 15.50% |
| urmalab字面 | 0 | 8.26% | 0 | 10.44% |
| SDK DSO合计 | 0 | 3.03% | 0 | 4.12% |
| timerfd字面 | 0 | 1.57% | 0 | 2.81% |
| malloc字面 | 3.17% | 1.75% | 4.25% | 2.96% |
| RequestContext字面 | 7.22% | 7.81% | 2.19% | 1.69% |
| 匿名地址 | 14.20% | 18.30% | 17.72% | 24.37% |

两传输的ThrottledLifoSem/CPUThreadPool字面self均0，不代表这些代码绝无执行。
匿名地址主要来自libc/vDSO，URMA也含少量provider库匿名地址。SDK DSO self不是完整SDK路径成本。
这些是各端record事件权重，不是CPU利用率；不能乘app或Y control的CPU/RPC，重叠字面组及children不可加和。

补印的是**旧Y轮C256 CPU方法**client原件，perf成功读取4191样本头，解码0.747秒；476样本空栈（11.36%的样本头），
无坏行/栈深截断，965个native叶子身份未完全验证，因此整体仍partial且完整事件百分比为null。
匹配build-ID的具名调用关系可用于定位：242样本`timerfd_settime←SharedPollTimer::continueOrArm`，
222样本`malloc←operator new`，8样本`malloc←IOBuf::cloneOneImpl`，21样本`clock_gettime←steady_clock::now`。
这些边为inclusive且只选部分，不能相加或用于推导完整CPU份额；kernel符号源未验证，未知libc地址没有凭猜测重新命名。

本轮补齐旧制品EVB的定点画像；描述符候选的性能复验仍无结果证据。下一步不需要再打印这些完整分页，
需要保留第一轮functional目录、补齐新制品身份，并以同一资源合同完成候选4字节验证与12control。
