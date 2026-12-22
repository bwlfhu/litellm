# LiteLLM v1.114.2 生产发布记录

2026 年 12 月 22 日 UTC 16:50:35 至 16:53:27，本机 K3s 的 `litellm` 从 Helm revision `70` 升至 `71`。北京时间为 12 月 23 日 00:50:35 至 00:53:27。实际发布前的 revision `70` 比此前记录的 `69` 多了 Pod 的 TCP 拥塞控制设置，本次保留该设置。

## 代码与配置

分支 `litellm_upgrade_v11142` 合入官方 `v1.114.2`，对应 `262abf4f94f480c68fa062ce63c3765d0ed68903`。运行时代码为 `56dc8f2663c46b8fae2541c5e873d8d5a24a77c6`。上游 amd64 镜像摘要为 `sha256:485aeebdc9bf05f88d8c1d813cc2d67c5f61865647d7f65e3bc6dbcc0ce13636`。

生产镜像为 `registry.allcam.org/litellm/litellm:v1.114.2-custom.56dc8f2663c@sha256:4482265d92134fabe855da9c20c19618426fab06874d210c5764c80a1091362a`。26 个定制 Python 文件保留路由统计、转发质量、Responses 协作与部署绑定、上下文声明及断连预算处理。移除特定上游把 `thinking.type=disabled` 改成 `adaptive` 并追加 effort 的补丁。

沿用 `litellm-helm 1.91.1`、四副本、原数据库、Redis、模型和路由配置。固定 `general_settings.use_spend_logs_ledger=true` 和 `LITELLM_DISABLE_DESTRUCTIVE_MIGRATIONS=true`。保持 `DISABLE_SCHEMA_UPDATE=true`、`migrationJob.enabled=false` 和 `LITELLM_FORWARDING_WORKERS=4`。服务端预演通过，发布后 Helm 实际值与候选文件相同。

## 数据迁移

两份 PostgreSQL 全量备份均校验 SHA-256、列出归档目录并在隔离库完整恢复。第二份包含首次备份期间变更的 10 条部署参数。最终镜像在该副本上连续执行两次 `python -m litellm.runtime.migrations.run`，迁移记录与校验和一致，549397 条消费记录的总金额及 token 数不变。旧版在另一份已迁移副本上完成普通和流式 Messages 请求。

生产独立 Job 使用 `USE_V2_MIGRATION_RESOLVER=true` 和 `USE_PRISMA_DB_PUSH=false`。`v11142-schema-upgrade-20261222` 完成 13 项迁移后，在并发创建 `LiteLLM_SpendLogDelivery_retry_due_idx` 时等待四个已持续六天以上的只读快照。取消旧查询后，四个会话停在 `BgWorkerShutdown`。取消本次并发建索引语句后，首个 Job 标记失败。未重启数据库，未改写迁移记录。

在隔离库试验后，生产限制锁等待 200 毫秒、单条语句 1500 毫秒，关闭该会话的并行维护。用 `REINDEX` 修复未完成的索引，再按隔离库定义分别建立 `batch_idx` 和 `fresh_due_idx`。普通建索引期间会短暂阻塞该表写入，本次三条索引语句分别耗时约 1092、677 和 1433 毫秒。锁不可用时退出重试。两库该表索引定义逐项相同。

`v11142-schema-verify-20261222` 使用相同镜像和入口复查成功，所有索引就绪。生产迁移从 265 项增至 278 项，失败迁移和无效索引均为零。365 个密钥、81 个模型及部署配置、4 个团队的指纹与最新恢复副本一致。消费日志持续新增。

## 验收与限制

`make check BASE_REF=v1.114.2` 通过，相关单测和 CI 覆盖检查共 3323 项通过。隔离代理旧版和新版各有两个服务进程。三个受影响模型组每版分别验证 15 次直连和 15 次代理请求，包含流式、工具往返和第三轮，60 次全部成功且未返回思考块。最新恢复副本另有六次普通和流式验证通过。

新旧版均能完成三个回合的完整历史重发。所测 Responses 上游使用 `previous_response_id` 续接时，两版第二轮均为 400。隔离环境的 Opus 普通及流式请求两版均遇到 429，普通请求报告通道冷却。上述场景未取得成功证据，不算通过。

滚动策略为 `maxUnavailable=0`、`maxSurge=1`，21 次采样最少四个副本可用。逐 Pod 校验镜像摘要、版本、26 个运行文件、健康、模型、路由统计、转发质量 v1 和 v2 的权限、历史窗口和重复读取。四个新副本均 Ready 且零重启。浏览器登录后台后 Logs 可见，日志接口返回 200，无页面异常。

生产 Chat、Messages、Responses 各发普通与流式请求，六次均返回 200。Messages 使用受影响的兼容通道。按调用 ID 核对消费表，每个请求只有一条成功记录，金额与 token 数均为正。

## 观察与回退

发布时尚未完成 24 小时观察。跟踪 5xx、延迟、重启、转发质量窗口和账本积压。四个旧只读会话仍需单独安排数据库维护，后续并发建索引前再次检查老快照。不要因清理这些会话直接重启生产库。

出现版本回归时，先比对线上配置与 revision `70`，保留发布后的有效业务变更。用相同 chart 和核对过的配置将镜像切回 `registry.allcam.org/litellm/litellm:v1.112.3-custom.b6d721effe2@sha256:179f009dbc62d7b3dee67e334b35a1de728c4271ac5c0f4acba31514baa3f927`。保持应用迁移关闭，复核四副本、三类请求、计费和转发统计。保留新 schema 和新增消费记录，不用旧备份覆盖生产库。
