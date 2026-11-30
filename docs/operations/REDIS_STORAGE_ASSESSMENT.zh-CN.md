# Redis 存储盘点与 SSD 迁移方案

2026-11-30 盘点生产实例的存储位置、持久化、数据量和客户端。本次只读检查生产配置，没有创建副本、暂停业务或执行切换。数值是检查时的快照

## 建议范围与顺序

先将仍在 `/home` 的四个持久化 Redis 按 PMS、PDEP、Sub2API、PM-Agent 的顺序迁到 SSD。Harbor 当前在 `/data`，可以在第二批统一迁往 SSD。LiteLLM 已迁移完成

| 实例 | 当前物理位置 | 数据目录实际占用 | Redis 内存 | 数据特点 | 建议 |
| --- | --- | --- | --- | --- | --- |
| PMS | `/home` RAID1 | 约 235 MiB | 约 132.7 MiB | 约 51,360 个键，存在 Bull 队列 | 第一优先迁移 |
| PDEP | `/home` RAID1 | 约 50.8 MiB | 约 3.8 MiB | 约 5,078 个键，大部分有过期时间 | 迁移，保留原过期时间 |
| Sub2API | `/home` RAID1 | 约 9.5 MiB | 约 1.2 MiB | 83 个键，存在订阅连接和密码认证 | 迁移，核对认证及订阅恢复 |
| PM-Agent | `/home` RAID1 | 约 0.47 MiB | 约 1.35 MiB | 本次所有逻辑数据库均为空，未见业务客户端 | 统一存储位置，性能收益较小 |
| Harbor | `/data` 机械盘 | 约 2.7 MiB | 约 7.3 MiB | 多逻辑数据库，连接 core、jobservice、registry、Trivy | 第二批迁移 |
| LiteLLM | SSD | 约 5.4 MiB | 约 3.7 MiB | 已启用 AOF，延迟 fsync 计数为 0 | 保持现状 |

四个 `/home` 实例的数据目录合计约 296 MiB，SSD 根分区可用约 270 GiB，容量充足。PDEP 目录中包含约 32 MiB 历史修复备份，不能把整个目录占用都当成当前 AOF；这些文件不在本轮删除

Redis 数据主要在内存，但 AOF、RDB 和刷盘操作仍会使用持久化卷。将目录迁到 SSD 的主要收益是降低持久化等待、减少 RAID 共享队列，释放容量的收益很小

## 持久化与 I/O 证据

PMS、PDEP、PM-Agent、Sub2API 都启用 AOF，策略为 `everysec`，同时保留 RDB 保存规则。它们的历史 `aof_delayed_fsync` 计数分别约为 1347、793、1、277。这些是实例运行以来的累计值，不能当作当前每秒故障数

单独的 30 秒检查中，PMS、Sub2API、PDEP 的 I/O 阻塞时间占比分别约为 0.75%、0.71%、0.05%，PM-Agent 和 Harbor 当时没有观测到 I/O 阻塞。其他时段 PMS Redis 曾产生更高写入量，迁移收益需要结合日常任务和 AOF 重写窗口判断

PMS 对 1,000 个键的 SCAN 样本中有 989 个 `bull:` 前缀的 hash，连接包含阻塞队列消费者。队列的历史任务、正在处理的任务、延迟任务、锁和重试信息必须保留，不能按可丢弃缓存重建

Sub2API 当前运行 Redis 8.8.0，另外三个 `/home` 实例运行 Redis 7.4.9。迁移保持各自当前镜像和版本，不同时升级，不将 Redis 8 数据导入 Redis 7

## 无需普通磁盘迁移的实例

AMS Redis 禁用了 RDB 和 AOF，没有持久化卷，当前为空。它不会因 Redis 持久化占用 `/home` I/O，不建议为此次优化新增落盘

Agent Craft Redis 也禁用了 RDB 和 AOF，没有持久化卷，但检查发现 17 个 Streams、16 个消费组，样本中有 145 条消息、没有 pending 消息，多个 worker 正在执行 `XREADGROUP`。应单独确认消息是否能从业务数据库重建，再决定是否新增 SSD 卷和 AOF。启用持久化会改变重启后的消息恢复行为，需要检查消费组、pending 消息、重试和幂等，不能把它当成纯缓存迁移

LiteLLM 升级验证环境的 Redis 没有持久化卷，RDB 写入容器可写层，属于验证环境。本轮不将它作为生产卷迁移目标

当前集群镜像和主机服务检查没有发现 Valkey、KeyDB、Dragonfly 或 Memcached 实例

## 目标目录与部署方式

| 实例 | 原目录 | 建议新目录 | 保留原声明容量 |
| --- | --- | --- | --- |
| PMS | `/home/k3s/local-path/pms/data-redis-0` | `/var/lib/k3s-ssd/pms/redis` | 10 GiB |
| PDEP | `/home/k3s/local-path/pdep/pdep-redis-data` | `/var/lib/k3s-ssd/pdep/redis` | 5 GiB |
| Sub2API | `/home/k3s/local-path/sub2api/sub2api-redis-data` | `/var/lib/k3s-ssd/sub2api/redis` | 10 GiB |
| PM-Agent | `/home/k3s/local-path/pvc-0c373430-bfa9-4bbd-b41f-e7d4e66f3b0d_pm-agent_pm-agent-redis-data` | `/var/lib/k3s-ssd/pm-agent/redis` | 1 GiB |
| Harbor | `/data/k3s/large-pv/harbor/data-harbor-redis-0` | `/var/lib/k3s-ssd/harbor/redis` | 5 GiB |

四个 `/home` 实例合计声明 26 GiB，包含 Harbor 为 31 GiB。本地卷声明容量不等于实际预占空间，也不是强制配额。新卷统一使用 `Retain` 和节点约束，建立目录时核对属主、权限和容器安全配置

前四个实例建议建立使用新 PVC 的独立 SSD 副本，以单独标签隔离，保持原 Service 地址。PMS 当前使用 StatefulSet `volumeClaimTemplates`，不能直接修改模板切换现有 PVC。使用独立实例能够保留原实例和卷，并在数据核对完成后调整原 Service 的 selector

PM-Agent 当前以 Deployment 运行 Redis，更新策略允许滚动重叠。迁移应明确保证同一数据目录只有一个 Redis 写入者，避免把一般 Deployment 滚动更新当成安全的数据库切换

Harbor Redis 由 Helm 管理，使用内部 Redis 和 `volumeClaimTemplates`。现有 values 提供 `persistence.persistentVolumeClaim.redis.existingClaim`，后续要在相同 chart 版本下渲染、检查并持久保存该配置。由 claim template 改为显式卷引用可能需要受控重建 StatefulSet，不能直接修改在线模板，也不能只修改 Pod 后让 Helm 升级覆盖

## 每个实例的迁移步骤

先重新采集当前镜像、Service、客户端、全部逻辑数据库、持久化规则和磁盘占用，保存受限资源备份。应用发布可能并发进行，切换前检查资源是否变化，发现变化就重新核对，不能覆盖其他会话的发布

生成在线一致性 RDB 并核对校验值，使用同版本隔离 Redis 恢复，确认文件检查和实际加载均成功。队列数据、TTL 和全部逻辑数据库均纳入验证，不输出键值或凭据

建立 SSD 卷和独立副本，完成初始恢复并建立复制，待复制链路正常、全量同步结束、复制偏移追平后继续。副本启用原有持久化方式，验证 AOF 生成、刷盘和隔离重启恢复。密码、ACL、数据库数、内存和淘汰策略保持一致，副本认证通过容器或 Secret 注入

切换前暂停新的生产写入及相关后台任务，允许正在执行的工作完成或按应用支持的方式安全交还队列。PMS 应同时核对 API 和同步 worker 的生产与消费，必要时处理其他实际客户端。不能只暂停消费者，也不能强制删除 Redis 锁或任务。Agent Craft 如另行增加持久化，还需核对消费组和 PEL

短暂停写后确认副本复制偏移追平，在相同截止时刻逐键比较类型、内容和绝对过期时间。自然过期键单独核算。核对所有逻辑数据库，并为队列补充 waiting、active、delayed、failed、completed 等状态计数、任务标识和消费位置检查。最终保存停写时点快照和原卷证据

提升 SSD 副本，修改原 Service selector，使其仅选择新实例，随后关闭原连接并停止旧实例，确认没有双主同时接收写入。恢复生产者和消费者，验证普通连接、订阅、队列处理、锁过期、计数及持久化，避免重复执行任务。源卷和旧资源保留，不能直接删除

Redis 数据量小，纯复制通常不是主要停机来源，但实际暂停时间取决于队列排空和客户端恢复，执行前不能承诺固定秒数。每迁完一个实例即完成数据和业务验收，再进入下一个

## 备份、恢复和验收

现有每日 NAS 脚本中只发现 LiteLLM Redis 的专门导出，未发现上述四个 `/home` 实例和 Harbor Redis 的专门导出。不能把数据库备份当成 Redis 队列备份

迁移前后分别保存经 Redis 工具检查的一致性备份，将需要持久保存的实例接入每日 NAS 备份，抽取隔离恢复验证。保留原有持久化策略，Harbor 当前仅使用 RDB，不在存储切换时同时改成 AOF。SSD 为单盘，不能沿用原 RAID1 的冗余假设

业务恢复后，旧目录只代表切换时点，不包含 SSD 上的新写入。恢复时应先停写并使用最新一致性备份或同步最新数据，不能直接切回原 PVC

验收包括全部数据库内容和 TTL、队列状态、客户端与订阅恢复、真实任务生产与消费、AOF/RDB 状态、是否新增延迟 fsync、容器 I/O 阻塞及 RAID 队列。至少观察一个日常高峰、RDB 保存、AOF 重写和 NAS 备份周期

同时更新应用的部署来源。仅修改现场资源而保留旧 PVC 模板，下一次发布仍可能把数据位置切回 `/home`
