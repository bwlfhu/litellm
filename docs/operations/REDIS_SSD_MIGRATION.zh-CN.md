# Redis SSD 迁移记录

2026-11-28 将 LiteLLM Redis 从机械盘 RAID1 迁至系统 SSD，保留原数据、原 PVC 和停用的原 StatefulSet。PDEP 数据库仅做评估，PMS 和 PM-Agent 未迁移

## 当前部署

| 项目 | 迁移前 | 迁移后 |
| --- | --- | --- |
| StatefulSet | `litellm/litellm-redis` | `litellm/litellm-redis-ssd` |
| 副本数 | 1 | 原实例为 0，新实例为 1 |
| PVC | `litellm-redis-data` | `litellm-redis-ssd` |
| PV | `pvc-35467cba-b8dc-477d-92c2-ddf46a30af3e` | `litellm-redis-ssd-20261128` |
| 数据目录 | `/home/k3s/local-path/litellm/litellm-redis-data` | `/var/lib/k3s-ssd/litellm/redis` |
| 文件系统 | 机械盘 RAID1，XFS | 系统 SSD，ext4 |
| Service | `litellm/redis` | 保留地址，selector 改为 `app.kubernetes.io/name=litellm-redis-ssd` |

Redis 版本保持 7.4.9，新实例固定使用原运行镜像 `docker.io/library/redis@sha256:6ab0b6e7381779332f97b8ca76193e45b0756f38d4c0dcda72dbb3c32061ab99`。AOF 保持启用，刷盘策略为 `everysec`，原有 RDB 自动保存规则保留

新 PV 声明容量为 10 GiB，回收策略为 `Retain`。本地卷未设置文件系统配额，容量声明不是强制写入上限。迁移前数据目录约 31 MiB

## 数据核对与切换

首先生成 RDB 备份，复制后核对 SHA-256。SSD 隔离实例先恢复 RDB，通过 `redis-check-rdb` 检查，再启用 AOF 并重启，确认能够从 AOF 恢复

SSD 实例随后成为原 Redis 的副本，完成全量同步并持续追平。首次逐键比较的 3,568 个有效键，类型、内容和绝对过期时间全部相同

UTC 06:48:19.843 暂停原 Redis 写入，设置 180 秒自动超时。主从复制偏移均为 224067850，最终核对 3,452 个有效键，包括 3 个无过期时间的键，类型、内容和绝对过期时间一致。所有 16 个逻辑数据库均参与检查，到核对截止时刻已经自然过期的键不参与比较

停写期间再次生成并保存 RDB 快照，然后提升 SSD 副本为主实例。确认 `redis` Service 只选中新 Pod 后，关闭旧实例的普通连接和订阅连接，促使客户端重新连接，再将旧 StatefulSet 缩为 0

UTC 06:48:59.065 完成服务切换流程，距离停写开始约 39 秒。该时间包含核对和操作间隔，并非所有请求的统一延迟。未修改或重启四个代理，四个代理的普通连接和各两个订阅连接均已在新 Redis 上确认

## 验证结果

通过原 Service 完成临时键的 SET、GET、TTL、WAITAOF 和 DELETE 检查，写入、读取、过期设置和本地 AOF 刷盘通过。四个代理 readiness 和公网 readiness 均成功

最近 24 小时、每页 25 条、按会话分组的 Logs 查询，切换后三次分别约 2.402、2.154 和 2.231 秒，均返回 200。该结果不能作为长期 P95，也不能将查询变化全部归因于 Redis

迁移后 30 秒采样，Redis 容器 I/O 阻塞时间占比约 0.0048%，此前机械盘上的采样约为 3.993%。SSD 平均写延迟约 0.193 毫秒，平均队列约 0.0053。不同采样窗口的业务负载可能不同

## 备份与恢复

受限运维目录为 `/data/server-maintenance/litellm-redis-ssd-20261128`，包含资源定义、逐键比较摘要、复制偏移、持久化检查、原卷文件清单及备份。资源定义可能包含敏感配置，不提交到 Git

原卷归档包含 4 个文件，共 39,986,711 字节，归档内每个文件的 SHA-256、大小、属主和权限均与原卷清单一致。迁移前 RDB、停写 RDB、原卷归档和迁移后 RDB 均复制至 NAS 的 `maintenance/litellm-redis-ssd-20261128` 目录，并逐文件比较 SHA-256

停写 RDB 的 SHA-256 为 `4190909c4c98a6a1ad529e0c5860d73824dc683dcc48871da92331d1671499e8`。原卷归档为 `f191109602c0069b3bcce564ecac0eed1d063be77c7e8eec6af2896aeb48ecd9`。最终迁移后 RDB 为 `845db08cb3648500b8c1dc7c1e2e091466d126031e74a75a79729700b63e9b2e`

现有 `/usr/local/sbin/k3s-business-backup` 已加入 Redis 原生 RDB 导出，在容器临时文件中完成导出和 `redis-check-rdb` 检查后，传入已有 Restic 暂存目录 `files/litellm-redis/dump.rdb`。临时文件在退出时清理，已有数据库备份入口和保留规则未改。脚本语法检查和新增导出函数的实际执行通过，本次未重新执行完整的多应用备份任务。后续由原每日 UTC 21:00 定时任务运行

原机械盘数据停留在切换时点，不再包含 SSD 上的新写入。恢复时应使用最新一致性备份，或在停止写入后复制最新 SSD 数据，不能直接恢复旧实例并切回旧卷。SSD 为单盘，保留跨磁盘和 NAS 备份

## 关联评估

PDEP 数据库是否迁往 `/data` 的只读评估见 [PDEP_STORAGE_ASSESSMENT.zh-CN.md](PDEP_STORAGE_ASSESSMENT.zh-CN.md)
