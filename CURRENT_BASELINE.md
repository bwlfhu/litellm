# Current Production Baseline

2026 年 12 月 23 日北京时间 00:53:27，生产 `litellm` 完成 Helm revision `71` 的滚动发布。分支 `litellm_upgrade_v11142`，官方版本 `v1.114.2`，运行时代码 `56dc8f2663c46b8fae2541c5e873d8d5a24a77c6`。四个副本均 Ready，验收时零重启，每个副本的 26 个定制运行文件校验通过。

数据库已完成 278 项迁移，无失败迁移或无效索引。保留转发质量 v1 和 v2，移除将显式关闭思考改成自适应的特例。保留账本写入，禁用应用启动迁移和延迟破坏性迁移。回退基准是 revision `70` 的镜像和配置，保留新数据库。详见 [v1.114.2 发布记录](docs/upgrades/v1.114.2/PRODUCTION_RELEASE.zh-CN.md)。

## 转发质量 v2 发布

2026 年 12 月 18 日北京时间 17:12:17，生产 `litellm` 完成 Helm revision `69` 滚动发布。分支 `litellm_forwarding_quality`，运行时代码 `b6d721effe2cec3c66ca167df2c42356a55d6da9`。镜像为 `registry.allcam.org/litellm/litellm:v1.112.3-custom.b6d721effe2@sha256:179f009dbc62d7b3dee67e334b35a1de728c4271ac5c0f4acba31514baa3f927`。四个副本均 Ready，验收时零重启，八个运行文件逐副本校验通过。发布只改镜像和四项发布标记，配置未变，无数据库迁移。

v2 将外部终态和通道诊断分为两个只读接口，见[统计契约与联调记录](docs/diagnostics/forwarding-quality.zh-CN.md)。四个副本均验证未授权拒绝、重复读取、三类数量闭合、v1 兼容和历史回读。12 月 17 日 20:40、20:50 和 21:00 开始的窗口均完整，最终失败数与请求总数分别为 193/1468、171/1053、100/985。第三个窗口原来的一次未归因终态已计入失败。

12 月 18 日 15:30 至 16:40 的七个窗口数量均闭合。其中 15:40 和 16:10 开始的窗口分别只有 17 和 18 个半分钟区间达到四个工作进程心跳要求，`complete=false`。其他五个均完整。17:00 至 17:10 的窗口采集到 1286 个外部终态和 1324 次尝试。日汇总返回 HTTP 200，旧路由统计返回 17 个部署。

如需回退，保留配置和 Redis 数据，用相同 chart 将镜像恢复到 revision `68` 的摘要。旧版无法识别 v2 分队列心跳，回退后的过渡窗口不能作为恢复依据。

## 转发质量 v1 完整性修订

2026-12-17 北京时间 22:28:12，生产 `litellm` 完成 Helm revision `68` 滚动发布。运行时代码为 `9bee3c56527`，镜像为 `registry.allcam.org/litellm/litellm:v1.112.3-custom.9bee3c56527@sha256:2c75bb3e8e1ab59f7042e2fa7e2a11dae510e3b3db15d288450bef1a3fd51df5`。基于 revision `67` 的镜像更新两个统计文件，四副本均 Ready，启动后零重启，逐副本文件哈希匹配。配置与发布前一致，无数据库迁移。

`complete` 只判断外部请求终态，`attempts_complete` 独立判断通道尝试。四个生产副本对 20:40 和 20:50 开始的两个十分钟窗口均返回 `complete=true`、`attempts_complete=false`，未知尝试分别为 32 和 29。21:00 开始的窗口仍有一次未知终态，`complete=false`。重复拉取结果一致。详见[统计契约](docs/diagnostics/forwarding-quality.zh-CN.md)。

如需回退，保留现有配置和 `LITELLM_FORWARDING_WORKERS=4`，使用相同 chart 将镜像恢复到 revision `67` 的摘要。

## 转发质量 v1 首次发布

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
