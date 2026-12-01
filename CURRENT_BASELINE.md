# Current Production Baseline

2026-12-01 已部署官方稳定版 LiteLLM `v1.111.1`，运行时代码提交为 `c5862da527ae85ef16a5807f546638b0bad13c4a`

镜像为 `registry.allcam.org/litellm/litellm:v1.111.1-custom.c5862da527a`，固定 digest 为 `sha256:917101f05237b3b3dc76225b25685dbc4735f13d362ae80a21ee6cccdd498045`

生产 Helm release 为 `litellm`，revision `65`，沿用 `litellm-helm 1.91.1`。4 个副本均 Ready，发布验收时零重启，各 Pod 的 17 个定制 Python 文件哈希与运行时提交一致

以官方 release tree 为基线，移除了部署级 DeepSeek 协议覆盖。官方 DeepSeek 模块保持与该 tag 一致。保留路由统计、模型状态、Responses 协作与部署绑定、流式失败计费、上下文声明、断连预算释放和指定上游的 Anthropic thinking 参数兼容

日志优化使用官方 metadata 裁剪和会话分页实现，继续排除 `usage_object`、`additional_usage_values`。数据库有 252 项成功迁移，无失败迁移和无效索引。迁移由独立 Job 执行，应用保持 `DISABLE_SCHEMA_UPDATE=true`

发布验收包括逐 Pod 真实 Chat 请求、Messages、Responses、流式结束帧、工具往返、协作函数、正向费用、统计接口和浏览器 Logs 页面。部署后的观察不能代表长期稳定性

详细配置调整、验证证据、已知限制和回退方法见 [生产发布记录](docs/upgrades/v1.111.1/PRODUCTION_RELEASE.zh-CN.md)

2026-12-01 四个 Gemini 4 部署已切换为 Google AI Studio 原生协议，模型组、部署 ID 和凭据保留，验证和费用入库结果见 [Gemini 4 协议切换记录](docs/upgrades/v1.111.1/GEMINI4_PROTOCOL_SWITCH.zh-CN.md)
