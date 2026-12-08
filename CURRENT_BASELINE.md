# Current Production Baseline

2026-12-08 已部署官方稳定版 LiteLLM `v1.112.3`。官方 tag 为 `33a09e37dae57e9d8e4ef9e709a4cfb31c41d333`，定制运行时代码为 `67ba7969f83b42d4a5e64cdbbe01fb48154b749a`

镜像为 `registry.allcam.org/litellm/litellm:v1.112.3-custom.67ba7969f83`，固定 digest 为 `sha256:12e4e99d43f9540478b81513998c001404ffa318c9254177b86183745d8b3c5d`

生产 Helm release 为 `litellm`，revision `66`，沿用 `litellm-helm 1.91.1`。4 个副本均 Ready，验收时零重启，17 个定制 Python 文件哈希逐 Pod 匹配。配置、凭据、模型部署和路由策略沿用发布前实际值

保留路由统计、模型状态、Responses 协作与部署绑定、流式失败计费、上下文声明、断连预算释放和指定上游的 Anthropic thinking 参数兼容。Gemini 使用官方实现，没有增加提供方补丁

数据库有 265 项成功迁移，无失败迁移和无效索引，校验和与完整恢复的隔离库一致。348 个 key、82 个模型和 4 个团队的身份指纹未变。迁移由独立 Job 执行，应用保持 `DISABLE_SCHEMA_UPDATE=true`

Neon 的 `xhigh` 本地校验和 `thinkingLevel=xhigh` 映射已支持。实际请求仍受上游网关 500 阻断，直连上游时不传思考参数、传 `high` 或 `xhigh` 均返回相同错误，尚未取得 Neon 成功生成的证据

Chat、Messages、Responses、三种流式结束帧、工具往返、正向费用、统计接口和浏览器 Logs 页面均已验证。详情、限制和回退方法见 [生产发布记录](docs/upgrades/v1.112.3/PRODUCTION_RELEASE.zh-CN.md)
