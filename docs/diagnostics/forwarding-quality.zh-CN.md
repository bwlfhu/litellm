# 转发质量统计交接

## 查询契约

`GET /observability/forwarding-quality?start_time=2026-12-17T00:00:00Z&end_time=2026-12-17T00:10:00Z&interval=10m`

使用已有管理 Bearer 鉴权，仅允许管理和只读管理角色。未启用采集或 Redis 无法读取时返回 HTTP 503。时间使用 RFC 3339 UTC，按十分钟对齐，一次最多取 24 小时，`interval` 只允许 `10m`。未对齐、起止颠倒、缺少时区或间隔不支持时返回 HTTP 422。窗口左闭右开，以终态时间入窗，不以开始时间或收到响应头的时间入窗。

顶层 `version` 固定为 `v1`，`as_of` 为本次查询时间，`windows` 按起始时间升序返回。每轮将当前 UTC 时间向下取整到十分钟作为 `end_time`，减去 70 分钟作为 `start_time`。按窗口起止时间覆盖先前的快照，不要累加两次查询的结果。不要用日累计回填缺失窗口。

`successful_requests`、`failed_requests`、`excluded_requests`、`unknown_requests` 互斥，合计为已采集的外部终态总量。有效样本数为前两项之和，错误率由 PDEP 用失败数除以有效样本数计算，分母为零时留空。`excluded_by_reason` 的值之和等于排除数。`failures` 按阶段、通道、模型和原因互斥分组，`count` 之和等于最终失败数。

`attempts` 按通道、模型和部署独立统计实际发送。`by_reason` 仅拆分失败尝试，合计等于该行 `failure`。各行 `unknown` 合计等于窗口的 `unknown_attempts`，不混入失败或排除数。内部兜底成功时，主指标记一次成功，首次失败仍在尝试数组中。路由失败且未选出部署时，`channel` 为空字符串，不增加尝试。

模型和通道只展示当前路由配置中符合短名称格式的值，通道取 `model_info.access_groups` 第一项。未配置通道时返回空字符串。其他值使用稳定脱敏名，格式为维度前缀加配置值 SHA-256 的前十位十六进制字符。部署始终用脱敏名，维护人员可离线计算并匹配。接口不返回 Key、调用方身份、请求 ID、URL、请求或响应内容。

## 分类字典

| 类别或阶段 | 原因 |
| --- | --- |
| 排除 | `caller_auth`、`caller_permission`、`caller_budget`、`caller_rate_limit`、`invalid_request`、`context_length`、`content_policy`、`caller_cancelled`、`cache_hit` |
| `routing` | `router_rate_limit`、`no_available_deployment`，后者包括全部部署冷却 |
| `gateway` | `gateway_capacity`、`gateway_error`、`gateway_conversion` |
| `upstream` | `upstream_auth`、`upstream_budget`、`upstream_rate_limit`、`upstream_502` 等上游状态码 |
| `transport` | `connection`、`timeout`、`stream_interrupted` |

采集当前覆盖 Python 代理上的 Chat Completions、Responses 创建和 Messages 创建。管理、健康检查、独立的测试接口、SDK 直连、其他推理入口和原生网关绕过 Python 的流量不在范围内。用普通推理入口发送的探针和测试请求没有可信流量标记时，不能与普通调用区分。未打点的供应商传输、不能确认来源的上游 4xx，以及只能确认发生重试而读不到原始状态的原生 Messages 恢复尝试，按未知处理。不能只根据上游 400 判断是调用方参数还是网关转换。已记录 HTTP 发送的尝试表示 LiteLLM 向上游传输层发起请求，不表示上游一定收到网络包。

## 完整性与保留

配置共享协调 Redis，并在每个代理进程设置相同的 `LITELLM_FORWARDING_WORKERS`。值为共享这组统计的总工作进程数，例如四个 Pod 各运行一个进程则设为 `4`。只有启用该配置的 Python 代理会采集，副本应使用相同配置、时钟和 Redis 命名空间。不要让两套环境共用这个命名空间。Redis 应启用生产可用的持久化策略，不能用随时会逐出的缓存作为唯一存储。

每个终态有服务端生成的去重 ID。Redis 在同一个原子操作中去重和累加。工作进程完成每个 30 秒区间且队列排空后写心跳。每个窗口自结束起保留七天。进程崩溃可能丢失尚未写入的队列，不能从日累计或消费明细倒推补齐。

`complete` 只表示外部终态完整，`attempts_complete` 只表示通道尝试完整。窗口结束不足两分钟、缺心跳、无采集记录或存在旧版无法区分来源的写入缺口时，两者均为 `false`。通过共同检查后，未知数和新写入缺口只影响所属指标。完整但无流量的窗口返回全零和空明细。

例如外部终态全部归因、心跳和写入均正常，但有 32 次未知尝试时，返回 `complete=true`、`unknown_requests=0`、`attempts_complete=false`、`unknown_attempts=32`。PDEP 在 `complete=true`、`unknown_requests=0` 且有效样本不少于 50 次时判断主指标告警或恢复，不受 `attempts_complete` 限制。通道诊断单独提示覆盖不足。重新拉取时按窗口覆盖旧快照，迟到写入和历史窗口都按这套规则重新计算。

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

在 `v1.112.3` 环境执行转发质量、流式、原路由统计和 CI 覆盖检查，共 100 项通过。把排除量临时加回分母后，晨间拒绝、全部拒绝、同码异责和断流样本均失败，恢复后通过。v1 联调还验证了重复读取、最近七个已结束窗口、缺少时区和非法间隔。

以下是构造的晨间脱敏样例，不是历史补算。有效请求 57，错误率为 5.26%。

```json
{
  "version": "v1",
  "as_of": "2026-12-17T00:12:00Z",
  "windows": [{
    "start_time": "2026-12-17T00:00:00Z",
    "end_time": "2026-12-17T00:10:00Z",
    "complete": true,
    "attempts_complete": true,
    "successful_requests": 54,
    "failed_requests": 3,
    "excluded_requests": 67,
    "unknown_requests": 0,
    "unknown_attempts": 0,
    "excluded_by_reason": {"caller_budget": 66, "invalid_request": 1},
    "failures": [
      {"stage": "routing", "channel": "", "model": "test-model", "reason": "router_rate_limit", "count": 3}
    ],
    "attempts": [
      {"channel": "EDGE", "model": "test-model", "deployment": "deployment-2fc16abc38", "success": 54, "failure": 1, "excluded": 0, "unknown": 0, "by_reason": {"upstream_502": 1}}
    ]
  }]
}
```

## 两项独立排查

旧路由统计要求日志对象持有选路快照。隔离环境复现的丢失路径是代理先创建日志对象，路由随后在调用参数中带上快照，`utils.function_setup` 只在还没有日志对象时将其拷入日志参数。原生 Messages 也并不全经同一套 Python HTTP 回调。启用新采集后，覆盖入口的旧接口读到来自实际发送和原生响应的统计。未启用时仍走旧路径，其他入口仍按旧口径。生产历史空结果还可能涉及 Web 采集失败或 Redis 配置，不能仅由本次复现判定每次生产空结果的来源。

预算跨日拒绝没有改动任何策略。定制版的 `reset_budget_job` 在运行任务时查找已经到期的 Key，提交数据库后再更新或失效相关缓存。默认轮询的配置下限和上限分别是 597 和 605 秒，不承诺在 08:00:00 执行。该机制足以解释可能的重置延迟，但不能说明现场是哪一环。下一次边界取相同时间范围的调度触发、数据库提交、Redis 计数变化、工作进程缓存失效传播和最后一次拒绝时间。提交前仍拒绝优先查任务、锁和数据库，提交后继续拒绝再查缓存失效和重新填充。不要用删除 08:00 窗口或估算客户端重试次数替代排查。

本次只调整转发质量采集和查询，未更改预算重置、转发、重试或账务策略。发布信息见 [生产基线](../../CURRENT_BASELINE.md)。
