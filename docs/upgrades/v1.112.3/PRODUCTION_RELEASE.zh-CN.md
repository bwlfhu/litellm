# LiteLLM v1.112.3 生产发布记录

2026-12-08 从官方稳定版 v1.111.1 升级到 v1.112.3。执行时 GitHub releases API 返回的最新稳定版为 v1.112.3，发布于 2026-12-07，tag 提交为 `33a09e37dae57e9d8e4ef9e709a4cfb31c41d333`

开始前已 pull，默认分支经 `python3 litellm/scripts/default_branch.py --branch` 核实为 mainline。升级分支 `litellm_upgrade_v11123` 从 origin/mainline 的 `f7e00fc718b9a240dc7be1307092bf3f0fd0d032` 创建，使用独立工作树，原主工作区保留原分支和内容

合入先保存生产分支相对 v1.111.1 的完整补丁，再以 v1.112.3 的完整 tree 为基线三方应用，同时保留官方 tag 的合并关系。唯一内容冲突在 OpenAI Responses transformation，保留新版异常接口与本地 collaboration 初始化。合入提交为 `e398472031449f88609e30adccf82ea6f609eb88`，随后修复两项 Responses 类型问题，运行时代码为 `67ba7969f83b42d4a5e64cdbbe01fb48154b749a`。后续提交仅补充测试和发布记录

保留的 17 个 Python 文件覆盖 routing-stats、model-status、Responses 明文协作 allowlist、加密内容部署绑定及工具历史、Anthropic SSE 失败状态与 usage、声明上下文、未计费断连预算释放及指定上游的 disabled-thinking 参数兼容。Gemini 使用官方实现，没有增加提供方补丁。此前已移除的部署级 DeepSeek 协议覆盖没有重新引入

镜像基于官方 amd64 digest `sha256:12eab6ae389d36476e07e0a3d99b44eb7c1c3f864807ddabd134a533f8d0027e`，保留官方依赖、Rust 扩展、Prisma 和 UI，再覆盖 17 个定制文件。官方 OCI manifest 和所有 blob 均验证 SHA-256。Kaniko 固定为 `sha256:c3109d5926a997b100c4343944e06c6b30a6804b2f9abe0994d3de6ef92b028e`。仓库外部入口推送返回 502，改用同一仓库的集群内 Service 完成推送

生产镜像为 `registry.allcam.org/litellm/litellm:v1.112.3-custom.67ba7969f83@sha256:12e4e99d43f9540478b81513998c001404ffa318c9254177b86183745d8b3c5d`。Helm revision 为 66，沿用 litellm-helm 1.91.1。从 release 恢复原 chart，以实际 ConfigMap 核对有效 values，渲染后确认配置、凭据引用、环境变量、资源、四副本及 maxSurge=1、maxUnavailable=0 均保持一致。配置原文与发布前一致。没有运行可能覆盖现网设置的旧 deploy.sh，没有修改相邻运维仓库的未提交内容

原故障发生于 2026-12-08 07:37:35 UTC，请求 ID 为 `8413074c-ab74-4e23-b1c6-238ff649bad7`，User-Agent 为 antigravity/cli/1.5.26。旧版在供应商调用前拒绝 reasoning_effort=xhigh，HTTP 400、零 token、零费用。drop_params=true 当时已经开启，不能绕过该路径的验证。路由未配置 fallback，与报错中的 No fallback was attempted 一致

Google 官方 thinking 文档支持 Neon 的 xhigh。LiteLLM [PR #52060](https://github.com/BerriAI/litellm/pull/52060) 增加按模型能力映射 xhigh，[PR #52640](https://github.com/BerriAI/litellm/pull/52640) 增加 Neon 的能力声明。旧生产 tag 没有映射，新稳定版包含两者。核对日期为 2026-12-08，参考 [Google thinking 文档](https://aistudio.google.com/docs/thinking) 和 [OpenAI 兼容接口文档](https://aistudio.google.com/docs/openai)。官方客户端也依赖代理具有对应 provider 实现和模型能力表

第一份生产备份完整恢复到独立数据库 litellm_v11123_20261208。隔离 Redis 为 v11123-redis，router_settings 与 general_settings.coordination_redis 均指向它并携带密码。迁移前有 348 个 key、82 个模型、4 个团队和 517214 条日志，迁移后 key、模型及团队的身份指纹一致。13 项新增迁移只修改 schema，迁移数由 252 增至 265，无失败迁移或无效索引

新旧镜像均在迁移后的完整隔离库上启动并通过真实请求。旧镜像报告新增 schema 与旧 Prisma 不一致并建议删除表或字段，没有执行这些建议。候选镜像仍报告此前保留的旧空表 LiteLLM_DeepSeekResponsesSession 超出 schema，没有删除它

隔离前后均以两个 worker 启动，进程清单确认各有两个服务 worker。实际容器命令为安装版模块入口，与源码 proxy_cli.py 入口等价。配置由生产快照复制，数据库指向恢复库，model_list 为空并从恢复库加载。主密钥用于解密恢复模型，凭据保存在 Secret 和私密证据中

```bash
python -m litellm.proxy.proxy_cli \
  --config /etc/litellm/config.yaml \
  --num_workers 2 --detailed_debug --reload --use_v2_migration_resolver
```

候选曾因在双 worker 容器内额外导入完整 LiteLLM 做诊断而达到 4 GiB 限制，被 OOMKilled。重建后将诊断移到独立容器，在相同限制下完成全部代理验收。没有提高生产资源限制，生产未发生该失败

发布前第二份完整备份为 886888805 字节，SHA-256 为 `e2d1dfcbf9f7faaa1c3126aa0638629faba0146a90f5bf45440904a93fbd6924`。独立 PostgreSQL 工具 Job 直接读取主机备份，pg_restore --list 成功。第一份备份已完整恢复，其 SHA-256 为 `5d57d127607638d361c2224b5d287bf4e36495aa243142fcb4327adb42f82187`

生产独立 Job v11123-schema-upgrade-20261208 成功执行 13 项迁移及请求日志索引检查。265 项迁移 checksum 与隔离库逐项一致，无失败迁移或无效索引。生产迁移前后 key、模型和团队数量及身份指纹一致，日志持续新增。应用保持 DISABLE_SCHEMA_UPDATE=true

完整 make check BASE_REF=v1.112.3 通过，包含严格 Ruff、类型纪律、测试质量、OpenAPI、basedpyright、dashboard lint 和 API 类型同步。使用官方 wheel 的当前 Rust 扩展，UV_NO_INSTALL_PROJECT=true 避免本机重编译。定制回归 1243 项通过，最终 Responses 测试 446 项通过，两组重叠不能累加。Gemini reasoning_effort 32 项通过，补充 Neon 普通、gemini/ 及 vertex_ai/ 三种名称。临时禁用 xhigh 映射后六项 Hydrogen/Neon 用例全部失败，随后恢复源码并复测

新旧代理的真实 Chat、Messages、Responses、三种 SSE 结束帧、函数调用及 tool_result 均返回 200，隔离费用正常入库。Responses 协作和部署绑定由定向回归覆盖，本次没有单独取得 collaboration 的真实供应商调用证据

Neon 前后对比使用管理员鉴权固定原生 Gemini deployment ID，避免同组 custom_openai deployment 混入。请求在隔离新旧 Pod 及生产各 Pod 的 localhost:4000 执行，内容如下。环境变量 PROXY_MASTER_KEY 从已有 Secret 注入，LITELLM_API_BASE 为对应代理地址

```python
import os
import httpx

client = httpx.Client(
    base_url=os.environ["LITELLM_API_BASE"],
    headers={"Authorization": "Bearer " + os.environ["PROXY_MASTER_KEY"]},
    timeout=180,
)
response = client.post(
    "/v1/chat/completions",
    json={
        "model": "81aea560-83b4-4f15-8977-1662546af3e3",
        "messages": [{"role": "user", "content": "Reply with only OK."}],
        "reasoning_effort": "xhigh",
        "max_tokens": 4096,
    },
)
print(response.status_code, response.json())
```

旧版返回 400 UnsupportedParamsError，新版返回 500 GeminiException Upstream gateway error。本地转换已产生 thinkingLevel=xhigh。绕过 LiteLLM 直连上游原生 generateContent，不传 thinkingConfig、传 high 或 xhigh 均为相同 500。同组 custom_openai deployment 返回连接错误。升级前当天已存在 Neon 失败，本次没有修改路由、地址或凭据

额外安装并固定当日 PyPI 最新 google-genai==3.8.0，通过生产原生端点发送 ThinkingConfig(thinking_level="xhigh")。SDK 接受参数，最终仍为同一上游 500。镜像自带旧 SDK 1.37.0 不接受 thinking_level，因此使用独立虚拟环境复测，没有修改生产依赖。未取得 Neon 成功生成、推理 token、SSE 或工具往返的证据，参数兼容修复不代表上游恢复

四个生产 Pod 均为新 digest、版本 1.112.3、Ready 且零重启。逐 Pod 的 17 个运行文件哈希全部匹配，Chat、routing-stats 和 model-status 均返回 200。生产 Chat、Messages、Responses、三种 SSE 结束帧及工具往返再次通过。额外使用当前模型目录中的 gpt-6.2-sol 验证 Chat 成功，兼容性对比使用现有 gpt-6.1-sol 和 claude-opus-5-5

浏览器访问 /ui/，使用管理员凭据登录，再访问 /ui/?page=logs，最终跳转至 /ui/logs/。请求、费用及会话正常展示，没有捕获页面脚本错误。日志 API 返回 200。本次没有生成或提交截图

发布后仍有供应商失败及零 token 的流式结束记录。一次观测的 1019 条日志有 43 条失败，有 token 用量的成功记录中零费用为 0。这是有限窗口的结果，未重写或补记历史账务，不能代表长期稳定性

回退应保留当前配置和全部数据库新增写入，仅将镜像换回 `registry.allcam.org/litellm/litellm:v1.111.1-custom.c5862da527a@sha256:917101f05237b3b3dc76225b25685dbc4735f13d362ae80a21ee6cccdd498045`。先导出当前 release values，仅修改 image.tag，再以相同 chart 执行 helm upgrade --atomic --wait。不要无条件 helm rollback，不要用旧备份覆盖生产，不要执行旧镜像建议的删除 schema SQL

备份、私密配置、模型加密记录、原始响应、完整日志、构建文件及检查日志保存在仓库外 `/home/allcam/litellm-backups/upgrade-v11123-20261208`。目录为 0700，顶层证据文件为 0600。完整实际脚本 live_qa.py、general_qa.py、production_verify.py 和 google-client-qa.py 均在该目录。预先存在的验证资源及运维工作区内容保留
