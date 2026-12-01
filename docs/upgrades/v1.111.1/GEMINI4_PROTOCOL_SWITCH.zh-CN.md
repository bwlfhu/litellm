# Gemini 4 协议切换记录

2026-12-01 将生产的 `gemini-4-argon`、`gemini-4-hydrogen`、`gemini-4-neon`、`gemini-4-carbon` 四个部署从 OpenAI 兼容协议切换为 Google AI Studio，对应 `custom_llm_provider=gemini`。沿用官方 Gemini 实现，没有修改应用代码或发布新镜像

原凭据在网关的 Gemini 原生 `/v1beta` 端点有效，因此 API Base 从原 OpenAI `/v1` 路径调整为 `/v1beta`。四个模型均先通过运行中 LiteLLM 的连接预检，再通过模型管理 PATCH API 更新。Carbon 首次直接探测返回上游 500，随后连接预检、普通请求和流式复测均成功

模型组、部署 ID、上游模型 ID、凭据、访问组和暂停状态均保留。Argon 原有自定义价格明确保存在 `litellm_params`，其余三个没有新增自定义价格。提供方元数据同步为 `gemini`，健康检查 mode 设为 `chat`

四个生产 Pod 均已加载这四个部署的新 provider 和 API Base。修改直接写入数据库配置并由各 Pod 加载，没有滚动重启

逐模型通过普通 Chat、流式 Chat 和 Gemini 原生 generateContent 请求，共 12 项全部返回 200 和 `OK`。四条 Chat 流均有结束原因、usage 和 `[DONE]`。Argon 额外通过指定函数调用、参数校验和 tool_result 续聊，共两次请求均返回 200

下面是此次实际执行的请求形式，鉴权通过仓库外受限 curl 配置传入

```bash
curl --silent --show-error --config "$CURL_AUTH_CONFIG" \
  -H 'Content-Type: application/json' \
  --data '{"model":"gemini-4-argon","messages":[{"role":"user","content":"Reply only OK"}],"max_tokens":256}' \
  "$LITELLM_API_BASE/v1/chat/completions"

curl --silent --show-error --config "$CURL_AUTH_CONFIG" \
  -H 'Content-Type: application/json' \
  --data '{"contents":[{"role":"user","parts":[{"text":"Reply only OK"}]}],"generationConfig":{"maxOutputTokens":256}}' \
  "$LITELLM_API_BASE/v1beta/models/gemini-4-argon:generateContent"
```

Chat 返回 200，assistant content 为 `OK`。原生端点返回 200，`candidates[0].content.parts` 包含 `{"text":"OK"}`。对另外三个模型使用同样的请求，只替换模型组名称

按响应 ID 精确核对，12 项普通、流式及原生请求都已有成功 SpendLogs，provider 均为 `gemini`，费用均大于零。原日志优化继续生效，没有写入重复的 `usage_object` 和 `additional_usage_values` metadata

变更前后私密模型快照、PATCH 请求、curl 响应和逐 Pod 核对结果保存在部署主机仓库外的受限目录 `litellm-gemini4-migration-20261201`，不随代码提交
