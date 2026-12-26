# LiteLLM 生产基线

本机 K3s 的命名空间、Helm release 和 Deployment 均为 `litellm`。生产使用 **LiteLLM v1.114.2**，于 2026 年 12 月 26 日 17:37:50 北京时间完成预算预占修复的滚动发布。

| 项目 | 当前值 |
| --- | --- |
| 维护分支 | `mainline` |
| 运行代码 | `8883fac317f5756110d34ac1fe404622d9a2b8a7` |
| 官方 tag | `v1.114.2`，提交 `262abf4f94f480c68fa062ce63c3765d0ed68903` |
| 生产镜像 | `registry.allcam.org/litellm/litellm:v1.114.2-custom.8883fac317f@sha256:16626c78d2023fb2d1fdf8f42b53cfd82785335d70bfe716e4f75b97c7347f6f` |
| Helm | `litellm-helm 1.91.1`，revision `72` |
| 滚动策略 | 4 个副本，`maxUnavailable=0`，`maxSurge=1` |
| 数据库 | PostgreSQL，278 项迁移成功。独立执行迁移，`migrationJob.enabled=false`，`DISABLE_SCHEMA_UPDATE=true`，`LITELLM_DISABLE_DESTRUCTIVE_MIGRATIONS=true` |
| 计费与统计 | `general_settings.use_spend_logs_ledger=true`，共享协调 Redis，`LITELLM_FORWARDING_WORKERS=4` |

运行版本以 Deployment 中的镜像摘要和运行代码为准。维护分支可以包含发布后的文档提交。核对现场时执行以下只读命令。

```sh
helm --kubeconfig /etc/rancher/k3s/k3s.yaml list -n litellm
kubectl -n litellm get deployment litellm -o wide
kubectl -n litellm get pods -l app.kubernetes.io/instance=litellm
```

## 当前定制

代理保留路由统计、模型异常状态、转发质量 v2 和 v1 兼容接口。Responses 保留协作内容处理、加密内容的部署绑定及工具历史。Messages 保留流式失败状态与用量处理。上下文声明和未计费断连的预算释放继续生效。

Responses 的输入预占按模型组已知的最大输入窗口封顶。图片、音频和工具结果中的媒体单独估算，加密状态按编码长度估算。预算检查包含在途请求的预占，结算仍以实际用量为准。

显式 `thinking.type=disabled` 不再被定制逻辑改为 `adaptive` 或自动追加推理强度。启用的 Gemini 4 部署使用官方 `gemini` 提供方和 `/v1beta`，不需要本地协议补丁。

查看[生产验收、已知限制和回退](docs/upgrades/v1.114.2/PRODUCTION_RELEASE.zh-CN.md)、[升级操作](docs/upgrades/README.md)、[转发质量接口](docs/diagnostics/forwarding-quality.zh-CN.md)和[旁路诊断](docs/diagnostics/passive-tap.zh-CN.md)。
