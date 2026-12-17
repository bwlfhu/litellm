# 转发质量统计交接

## 查询契约

`GET /observability/forwarding-quality?start=2026-12-17T08%3A00%3A00%2B08%3A00&end=2026-12-17T08%3A10%3A00%2B08%3A00`

使用已有管理认证，仅允许管理和只读管理角色。未授权请求会被拒绝。未启用采集或 Redis 无法读取时，返回 HTTP 503。请求参数要带时区，按 10 分钟对齐，一次最多取 24 小时。窗口左闭右开，以终态而不是开始时间或收到响应头的时间入窗。响应时间统一用 UTC。日汇总和账务数据不参与计算。

`requests` 统计外部请求最终结果，`attempts` 独立统计上游发送。同一请求内部兜底成功，`requests` 记一次成功，`attempts` 保留此前的失败。`request_groups` 和 `attempt_groups` 按模型、通道、部署拆分。未选出部署的路由失败不带通道或部署。通道使用部署的 `model_info.access_groups` 第一项，未配置则为空。`name` 是脱敏展示名，`id` 是相应维度配置值的 SHA-256 前 24 个十六进制字符。维度和值不变时标识跨进程稳定。需要反查时由网关维护方离线对模型组、通道和部署 ID 做同样计算，PDEP 不需要访问原表。接口不发送真实名称、凭证、请求 ID、URL 或请求与响应内容。

`valid` 等于 `success + failure`，`total` 等于 `valid + excluded + unknown`。`error_rate_pct` 按 `failure / valid × 100` 保留两位小数，`valid` 为零时返回 `null`。`breakdown` 按类别、阶段、原因和已知的上游 HTTP 状态拆分非成功结果。版本为 `forwarding.v1`。

## 分类字典

| 类别 | 阶段和原因 |
| --- | --- |
| 成功 | `upstream.completed`。流式调用需结束，不能凭 200 判定 |
| 排除 | `auth.authentication`、`auth.permission`、`auth.budget`、`auth.caller_limit`、`input.invalid_input`、`input.context_length`、`input.content_policy`、`client.cancelled`、`cache.cache_hit` |
| 失败 | `gateway.capacity`、`gateway.gateway_error`、`gateway.conversion`、`router.cooldown`、`router.router_limit`、`router.no_deployment`、`upstream.credentials`、`upstream.balance`、`upstream.upstream_limit`、`upstream.upstream_http`、`transport.network`、`transport.timeout`、`stream.interrupted` |
| 未知 | `unknown.unattributed` 或 `upstream.unattributed`。来源或上下文不足 |

采集当前覆盖 Python 代理上的 Chat Completions、Responses 创建和 Messages 创建。管理、健康检查、独立的测试接口、SDK 直连、其他推理入口和原生网关绕过 Python 的流量不在范围内。用普通推理入口发送的探针和测试请求没有可信流量标记时，不能与普通调用区分。未打点的供应商传输、不能确认来源的上游 4xx，以及只能确认发生重试而读不到原始状态的原生 Messages 恢复尝试，按未知处理。不能只根据上游 400 判断是调用方参数还是网关转换。已记录 HTTP 发送的尝试表示 LiteLLM 向上游传输层发起请求，不表示上游一定收到网络包。

## 完整性与保留

配置共享协调 Redis，并在每个代理进程设置相同的 `LITELLM_FORWARDING_WORKERS`。值为共享这组统计的总工作进程数，例如四个 Pod 各运行一个进程则设为 `4`。只有启用该配置的 Python 代理会采集，副本应使用相同配置、时钟和 Redis 命名空间。不要让两套环境共用这个命名空间。Redis 应启用生产可用的持久化策略，不能用随时会逐出的缓存作为唯一存储。

每个终态有服务端生成的去重 ID。Redis 在同一个原子操作中去重和累加。工作进程完成每个 30 秒区间且队列排空后写心跳，缺少预期心跳或发生记录写入异常时，窗口不会标成完整。进程崩溃可能丢失尚未写入的队列，不能回填这些丢失的详情。不可从日累计或消费明细倒推补齐。每个窗口自结束起保留七天，Redis 丢失或过期均可能表现为 `missing`。

`as_of` 为本次查询时间。`complete_after` 是窗口结束后两分钟。`open` 表示窗口未结束，`settling` 表示还在等待迟到数据，`missing` 表示没有数据和心跳，`partial` 表示有数据但采集有缺口，`unknown` 表示覆盖达到要求但存在无法归因的结果，`complete` 表示采集覆盖达到要求且无未知。迟到写入按原终态时间修改原窗口，PDEP 可重复拉取并覆盖旧值。没有有效调用时，即使 `complete=true`，错误率也仍为空。建议只在 `complete=true` 且 `requests.valid >= 50` 时用于告警或恢复判断。

## 隔离联调

在目标版本的独立工作树，使用本地脚本供应商和一个专用 Redis。脚本从 `dev_config.yaml` 生成配置，路由和协调 Redis 均指向 `127.0.0.1:16487`。在三个终端使用同一个临时管理 Key。以下命令不访问生产。

```sh
export LITELLM_MASTER_KEY="sk-$(openssl rand -hex 20)"
export LITELLM_LOCAL_MODEL_COST_MAP=True DISABLE_SCHEMA_UPDATE=true LITELLM_MODE=DEV
export LITELLM_FORWARDING_WORKERS=4
redis-server --bind 127.0.0.1 --port 16487
```

```sh
python docs/diagnostics/forwarding_quality_qa.py config /tmp/forwarding-qa.yaml
python -m uvicorn forwarding_quality_qa:app --app-dir docs/diagnostics --host 127.0.0.1 --port 16488
```

```sh
python litellm/proxy/proxy_cli.py --config /tmp/forwarding-qa.yaml --host 127.0.0.1 --port 16489 --num_workers 2 --detailed_debug --reload --use_v2_migration_resolver 2>&1 | tee litellm.log
```

再启动一组代理，命令只将端口换为 `16490`、日志换为 `litellm-replica.log`。确认每组各两个 `Started server process` 和健康响应。改动前后各使用新的 Redis 实例或命名空间，以免重跑累计测试流量。配置生成和上游脚本不依赖代理改动，可以先在基线运行。

```sh
python docs/diagnostics/forwarding_quality_qa.py probe http://127.0.0.1:16489 http://127.0.0.1:16490
python docs/diagnostics/forwarding_quality_qa.py store
python -m pytest -q tests/unit/proxy/observability/test_forwarding_quality.py tests/unit/litellm_core_utils/test_forwarding.py
```

2026 年 12 月 17 日，在 `v1.112.3-custom` 隔离副本，基线复现三种入口有真实 HTTP 出站但旧统计返回 `200 []`，新路径返回 404。补丁后，16489 写入，16490 读取，两组各两个工作进程，使用同一个 Redis。这次用 `LITELLM_FORWARDING_WORKERS=2` 验证跨代理读写，窗口仍开放，未用它证明四进程完整性。验证覆盖三种入口的非流式和流式成功、200 后断流、最终 502、502 后兜底成功、上游凭证 401、外部 Key 401 和统计拒绝未授权访问。旧路由统计恢复了七个有出站活动的部署。Redis 专项验证重复上报只计一次、迟到补写恢复到原窗口、未知可见以及 `missing` 和 `partial` 可区分。

15 个定向用例通过。把排除量临时加回分母后，晨间拒绝、全部拒绝、同码异责和断流样本均失败，恢复后通过。测试在升级版隔离副本执行，本地默认分支现有的原生模块缺少 `NativeTokenRedactor`，不能直接加载代理。

脱敏响应摘录，来自北京时间 2026 年 12 月 17 日 19:20 至 19:30 的窗口。PDEP 不应将此开放窗口用于告警。

```json
{
  "start": "2026-12-17T11:20:00Z",
  "end": "2026-12-17T11:30:00Z",
  "as_of": "2026-12-17T11:28:31.024761Z",
  "complete_after": "2026-12-17T11:32:00Z",
  "version": "forwarding.v1",
  "coverage": "open",
  "complete": false,
  "requests": {"total": 11, "success": 7, "failure": 3, "excluded": 1, "unknown": 0, "valid": 10, "error_rate_pct": 30.0},
  "attempts": {"total": 11, "success": 7, "failure": 4, "excluded": 0, "unknown": 0, "valid": 11, "error_rate_pct": 36.36}
}
```

## 两项独立排查

旧路由统计要求日志对象持有选路快照。隔离环境复现的丢失路径是代理先创建日志对象，路由随后在调用参数中带上快照，`utils.function_setup` 只在还没有日志对象时将其拷入日志参数。原生 Messages 也并不全经同一套 Python HTTP 回调。启用新采集后，覆盖入口的旧接口读到来自实际发送和原生响应的统计。未启用时仍走旧路径，其他入口仍按旧口径。生产历史空结果还可能涉及 Web 采集失败或 Redis 配置，不能仅由本次复现判定每次生产空结果的来源。

预算跨日拒绝没有改动任何策略。定制版的 `reset_budget_job` 在运行任务时查找已经到期的 Key，提交数据库后再更新或失效相关缓存。默认轮询的配置下限和上限分别是 597 和 605 秒，不承诺在 08:00:00 执行。该机制足以解释可能的重置延迟，但不能说明现场是哪一环。下一次边界取相同时间范围的调度触发、数据库提交、Redis 计数变化、工作进程缓存失效传播和最后一次拒绝时间。提交前仍拒绝优先查任务、锁和数据库，提交后继续拒绝再查缓存失效和重新填充。不要用删除 08:00 窗口或估算客户端重试次数替代排查。

本记录不代表生产上线。真实供应商、预算数据库重置、完整窗口持续采集和账务落库回归仍需在发布环境验收。
