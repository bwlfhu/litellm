# LiteLLM v1.111.1 生产发布记录

2026-12-01 完成生产升级，采用当时最新官方稳定版 `v1.111.1`，tag 提交 `5da7b2353e560e137bfff716fa7247692fed7883`。`v1.112` 的预发布版本未作为生产基线

运行时代码提交为 `c5862da527ae85ef16a5807f546638b0bad13c4a`，镜像为 `registry.allcam.org/litellm/litellm:v1.111.1-custom.c5862da527a`，digest 为 `sha256:917101f05237b3b3dc76225b25685dbc4735f13d362ae80a21ee6cccdd498045`

Helm release revision 为 `65`，沿用线上 `litellm-helm 1.91.1`，没有同时升级 chart。发布前从 release 恢复原 chart，并以实际 Deployment 和 ConfigMap 修正过期 values，比较渲染结果后执行升级。滚动策略保持 `maxSurge=1`、`maxUnavailable=0`

根 Dockerfile 完整构建了依赖、Rust、Prisma 和 UI，再将最终提交的 17 个定制 Python 文件加入镜像。LiteLLM、proxy extras、enterprise 分别为 `1.111.1`、`0.4.118.post1`、`0.1.86.post1`，Python 为 `3.13.18`，MCP 为 `2.3.0`

核对支持了此前的判断。第三方代理上的遗留部署应使用 Anthropic 协议，原部署级 DeepSeek 覆盖不再携带。官方 DeepSeek 模块保持与官方 tag 一致，隔离环境对官方 DeepSeek 的真实 Messages 请求返回 200

保留的差异包括 routing-stats 和 model-status API、Responses 明文协作 allowlist 与加密内容部署绑定、Anthropic SSE 错误帧的失败状态及 usage 计费、无法映射后端时的上下文声明、未计费断连释放预算，以及独立的 Anthropic disabled-thinking 参数兼容

日志 metadata 裁剪和会话游标分页已由官方实现覆盖，无需继续携带旧补丁。配置继续排除 `usage_object` 和 `additional_usage_values`，发布验收的成功记录未写入这两个重复字段

两个遗留部署保持原 model group、部署 ID、价格和暂停状态，改为 `custom_llm_provider=anthropic`、`model=deepseek-flash`、`drop_params=true`。其中一个部署沿用同组正常 Anthropic 部署的凭据，其原凭据在 Anthropic 端点返回 401。遗留自定义价格明确保存到 `litellm_params`，同时修正提供方元数据和旧 base_model

生产观察还发现另外两个已使用 Anthropic 的部署保留了 DeepSeek 提供方元数据，也已通过模型管理 API 修正。这些调整没有新增价格、改变凭据或调整路由。暂停的 pro 部署只在隔离环境临时启用验收，生产继续暂停

生产迁移前建立了两份完整备份。第一份已完整恢复到隔离库，恢复后 331 个 key、4 个 team、75 个模型和 740,212 条日志在迁移前后保持一致。第二份发布前备份 SHA-256 为 `7e3b5d9dfd2b769fccdfb3d596caf7a110d7f5b3517bb2983c2e2e780502f5c2`，已复制到隔离 PostgreSQL 并通过 `pg_restore --list`

生产从 220 项迁移增加到 252 项，32 项迁移和官方必要并发索引由独立 Job `v1111-schema-upgrade-20261201` 成功执行。252 项迁移 checksum 与完整恢复库一致，无失败迁移或无效索引。迁移前后 332 个 key、4 个 team、75 个模型及 key/model 身份指纹一致，日志从 645,263 条增长到 645,885 条。应用继续设置 `DISABLE_SCHEMA_UPDATE=true`

旧空表 `LiteLLM_DeepSeekResponsesSession` 为回退保留。官方启动检查会报告该表超出 schema，并建议 DROP TABLE。本次没有执行该建议，该提示不影响 readiness。候选镜像和旧生产镜像均已在迁移后的完整隔离库上正常启动

`make check BASE_REF=v1.111.1` 完整通过，包括严格 Ruff、类型纪律、测试质量、OpenAPI、basedpyright、dashboard lint 和 API 类型同步。定向测试组分别有 1,417、382、497、230、357 项通过，测试集重叠，不能累加。预算退款 mutation 验证使两个回归测试失败，源码已恢复

生产 4 个 Pod 均为新 digest、版本 `1.111.1`、Ready 且零重启。逐 Pod 比对 17 个运行文件的 SHA-256 与提交一致，直接在各 Pod 请求 Chat 均返回 200 和 `OK`

真实请求通过 curl 执行，鉴权保存在受限 curl 配置中。下面是本次执行的请求形式，模型为实际保留的 model group

```bash
curl --silent --show-error --config "$CURL_AUTH_CONFIG" \
  -H 'Content-Type: application/json' \
  -H 'anthropic-version: 2023-06-01' \
  --data '{"model":"deepseek-flash-legacy-20261127","max_tokens":32,"messages":[{"role":"user","content":"Reply only OK"}]}' \
  "$LITELLM_API_BASE/v1/messages"

curl --silent --show-error --config "$CURL_AUTH_CONFIG" \
  "$LITELLM_API_BASE/observability/routing-stats"

curl --silent --show-error --config "$CURL_AUTH_CONFIG" \
  "$LITELLM_API_BASE/spend/logs/v2?start_date=2026-11-30&end_date=2026-12-02&page_size=20"
```

Messages 返回 200 和 `OK`，routing-stats 返回 200 并包含实际路由条目，日志列表返回 200。此次生产日志列表采样耗时约 0.15 秒，会话查询约 0.03 秒，不能据此推算所有筛选条件的性能

Responses、Messages SSE 和 Responses SSE 均返回 200，流式结果包含 `message_stop` 或 `response.completed`。Messages 工具调用及 tool_result 续聊成功，Responses 协作调用返回 `namespace=collaboration`、`name=send_message`、`encrypted_function_args=[]`。真实业务的 Chat、Messages、Responses 成功日志均有正向费用

浏览器实际访问 `/ui/`，使用管理员凭据登录后打开 `/ui/?page=logs`。Logs 页面正常展示请求、费用和会话，未捕获页面脚本错误。外部 Ingress 的 `/health/liveliness` 返回 200

切换期间的账务影响单独保留了原始记录，本次没有按估算金额补记。现已确认 119 条成功日志因旧提供方元数据被记为零费用，涉及两个 key 和一个 team。原始日志没有缓存 token 明细，按当前价格只能估算漏记范围为 $0.323916516 至 $9.5844126，无法精确回算。修正配置后，连续 100 条实际成功记录均产生正向费用

上一生产镜像为 `registry.allcam.org/litellm/litellm@sha256:a19d1d1c9ca43cfd064750e8068d892347240be90d584de441bbc6f96269cb39`。需要回退时，以 revision 65 的有效配置仅替换该镜像，保留数据库新增写入及正确的协议配置。revision 64 的 values 已过期，不应直接执行无条件 Helm rollback

发布后约 70 分钟，4 个 Pod 仍为 Ready 且零重启。主要路由在元数据修正后连续 267 条实际成功请求均产生正向费用，同组正常 pro 部署的真实 Messages 请求也返回 200 并有正向费用

业务日志仍有间歇性 `429_NO_HEALTHY_DEPLOYMENTS`，即时状态接口未显示 cooldown。旁路诊断捕获到完整工具请求，缩小提示内容后，在管理员和相同团队的临时 key 下均返回 200。原始完整请求的单次回放达到客户端 90 秒超时，因此尚不能断言该类业务失败的原因。升级前同组也存在上游不可用、连接异常和并发额度错误，但不能据此认定升级后的 429 与它们同源。供应商的 count_tokens 端点还存在 404，这些问题未在本次更改路由策略或补充协议代码处理

诊断采集已关闭，临时验证 key 已删除。此次新建的隔离 Deployment、Service、配置 Secret、恢复数据库和临时工作树均已清理，预先存在的隔离资源保留。本地主工作区及远端均使用 `mainline`，无关本地分支已移除，旧冲突和未提交内容在清理前归档

数据库 dump、私密配置、原始 curl 响应、浏览器截图、完整检查日志和旧工作树归档保存在部署主机仓库外的受限目录 `litellm-v1111-evidence`。本记录仅包含脱敏结论，发布时的短期验收不能替代后续运行观察
