# Current Production Baseline

2026-12-17 北京时间 20:32:11，生产 `litellm` 完成转发质量 v1 滚动发布。运行时代码为 `6660552da956ad211895d83f553705deb3aa4afc`，位于 `litellm_forwarding_quality`。镜像为 `registry.allcam.org/litellm/litellm:v1.112.3-custom.6660552da95@sha256:ea09f68ed06080ccf9863a2ec1869240463c1f247c67bb4d607af27a868d1432`，基于上一版生产镜像覆盖 16 个 Python 文件。

Helm revision `67` 沿用 `litellm-helm 1.91.1`。新增 `LITELLM_FORWARDING_WORKERS=4`，四个副本各一个工作进程。生产 ConfigMap 内容与发布前一致，本次无数据库迁移。四个新 Pod 均 Ready 且验收时零重启，16 个运行文件的 SHA-256 逐 Pod 匹配。

四个副本的管理端查询均返回 v1 和最近七个已结束窗口，未认证返回 HTTP 401，日汇总返回 HTTP 200。北京时间 20:33 检查时旧路由统计已返回 13 个部署，共享 Redis 连续两个 30 秒区间收到四个工作进程心跳。此前缺数窗口不能用于告警，最早可完整覆盖的窗口为 20:40 至 20:50，需在 20:52 后根据实际 `complete` 标记判定。详见[接口契约与联调记录](docs/diagnostics/forwarding-quality.zh-CN.md)。

回退时保留当前配置和数据，仅恢复下方记录的上一版镜像，移除本次新增的采集环境变量，并用相同 chart 执行 `helm upgrade --atomic --wait`。不要恢复历史数据库。

## 上一版生产基线

2026-12-08 已部署官方稳定版 LiteLLM `v1.112.3`。官方 tag 为 `33a09e37dae57e9d8e4ef9e709a4cfb31c41d333`，定制运行时代码为 `67ba7969f83b42d4a5e64cdbbe01fb48154b749a`

镜像为 `registry.allcam.org/litellm/litellm:v1.112.3-custom.67ba7969f83`，固定 digest 为 `sha256:12e4e99d43f9540478b81513998c001404ffa318c9254177b86183745d8b3c5d`

生产 Helm release 为 `litellm`，revision `66`，沿用 `litellm-helm 1.91.1`。4 个副本均 Ready，验收时零重启，17 个定制 Python 文件哈希逐 Pod 匹配。配置、凭据、模型部署和路由策略沿用发布前实际值

保留路由统计、模型状态、Responses 协作与部署绑定、流式失败计费、上下文声明、断连预算释放和指定上游的 Anthropic thinking 参数兼容。Gemini 使用官方实现，没有增加提供方补丁

数据库有 265 项成功迁移，无失败迁移和无效索引，校验和与完整恢复的隔离库一致。348 个 key、82 个模型和 4 个团队的身份指纹未变。迁移由独立 Job 执行，应用保持 `DISABLE_SCHEMA_UPDATE=true`

Neon 的 `xhigh` 本地校验和 `thinkingLevel=xhigh` 映射已支持。实际请求仍受上游网关 500 阻断，直连上游时不传思考参数、传 `high` 或 `xhigh` 均返回相同错误，尚未取得 Neon 成功生成的证据

Chat、Messages、Responses、三种流式结束帧、工具往返、正向费用、统计接口和浏览器 Logs 页面均已验证。详情、限制和回退方法见 [生产发布记录](docs/upgrades/v1.112.3/PRODUCTION_RELEASE.zh-CN.md)
