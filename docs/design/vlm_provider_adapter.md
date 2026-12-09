# VLM Provider Adapter 设计与接入说明

- 状态：**离线实现 + 离线测试完成；真实厂商 API 调用全部 NOT VERIFIED**
- 分支：`dev/esp32-mainline`
- 本轮约束：没有真实 API Key，未联网调用任何厂商，未记录任何真实响应/费用/成功率。
- 相关代码：`findy/vlm/`、`config/vlm.yaml`、`tests/test_vlm_adapters.py`

## 1. 范围与硬约束

本适配层只做一件事：把**已经裁剪/脱敏的物品 ROI 图**发给视觉大模型，要求模型返回统一 JSON，
然后做结构校验。它不替代本地检测/身份链路：

- 已有 OWLv2/DINOv2 本地检测：保留，不修改。
- 已有 `findy/imaging.py` 质量门控、`findy/pipeline.py` 身份 v2/v3：保留，不修改。
- VLM 输出中的 `candidate_matches` 只是建议；**物品实例身份必须由本地身份模块结合多帧观测、
  候选和用户确认决定**，模型不能独立宣布“这就是某件物品”。
- 没有 API Key 时：`generate()` 直接抛 `MissingApiKeyError`，在发请求前失败，不会返回伪造结果。
- 没有真实调用时：benchmark 标记 `NOT_VERIFIED` 并跳过，不产生费用、不编造响应。

## 2. 契约

### 2.1 请求 / 结果

`findy/vlm/providers.py` 定义：

| 类型 | 关键字段 | 说明 |
| --- | --- | --- |
| `VlmRequest` | `image_bytes`, `image_mime`, `prompt`, `estimated_cost_cny` | `image_bytes` 应是 ROI 裁剪图；`estimated_cost_cny` 可选，用于更严格的预算预检 |
| `VlmResult` | `ok`, `schema_valid`, `payload`, `validation_errors`, `error`, `status_code`, `attempts`, `latency_ms`, `usage`, `cost_cny` | `ok` 表示 HTTP/请求层成功；`schema_valid` 单独表示内容合规；不合规时 `payload=None` |

`ok=True` 且 `schema_valid=False` 是合法组合：HTTP 成功但模型输出不可用。此时绝不补默认检测结果。

### 2.2 Provider 基类与适配器

`VlmProvider.generate()` 统一实现：

1. 前置校验（model/base_url/API Key）→ 缺 key 抛 `MissingApiKeyError`；
2. 预算检查 → 超限抛 `BudgetExceededError`；
3. 构造请求体 `build_payload()`；
4. HTTP POST（统一超时/重试/429/5xx 退避）；
5. 解析响应 `extract_text()`；
6. 提取 JSON + schema 校验；
7. 计算并登记成本（价格缺失则为 `null`）。

四个适配器只在**请求体内容顺序**和**响应文本提取**上有差异，HTTP/重试/预算/校验逻辑完全共享：

| Provider | 类 | 默认 base URL | 认证 | 内容顺序 | 响应解析 |
| --- | --- | --- | --- | --- | --- |
| 阿里云百炼 Qwen | `QwenVlm` | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `Authorization: Bearer` | image → text | OpenAI `choices[0].message.content`（字符串/片段数组） |
| 火山方舟 Doubao | `DoubaoVlm` | `https://ark.cn-beijing.volces.com/api/v3` | Bearer | text → image | 同上 |
| 百度千帆 ERNIE | `ErnieVlm` | `https://qianfan.baidubce.com/v2` | Bearer | text → image | 优先 OpenAI 形状；兼容旧版 `result` 字符串 |
| 智谱 GLM | `GlmVlm` | `https://open.bigmodel.cn/api/paas/v4` | Bearer | image → text | OpenAI `message.content`（字符串/片段数组） |

所有 provider 最终请求 `POST {base_url}/chat/completions`；模型 ID、价格、预算均由
`config/vlm.yaml` 或环境变量提供，代码中**不写死模型 ID、不写死价格**。

> 注意：上述 base URL 与请求形状来自厂商公开文档的 OpenAI 兼容入口，但本项目**尚未用真实
> Key 验证**。厂商可能调整路径、字段、鉴权或模型可用性，真实接入前必须按控制台文档复核。

### 2.3 安全

- API Key 只从环境变量读取；配置文件只保存变量名 `api_key_env`。
- `ProviderConfig.redacted_dict()`、`repr(provider)`、异常、重试日志均不包含 key 值。
- 错误响应体在写入结果前会替换 key 和 `Bearer ...` 片段。
- 不记录完整请求头；benchmark 报告不写 key。

## 3. 统一 prompt 与 schema

`VLM_PROMPT` 要求模型只输出一个 JSON object：

```json
{
  "detections": [
    {
      "bbox": [0.1, 0.2, 0.5, 0.6],
      "category": "杯子",
      "attributes": {"颜色": "白色", "材质": "陶瓷"},
      "description": "画面左侧的白色杯子"
    }
  ],
  "candidate_matches": [
    {"candidate_id": "obj-1", "score": 0.82, "reason": "颜色与形状接近"}
  ],
  "event_hypothesis": "杯子被放在桌面上",
  "uncertainty": "low",
  "evidence_level": "direct_visual"
}
```

校验规则（`validate_vlm_payload`）：

- 必填：`detections`、`candidate_matches`、`event_hypothesis`、`uncertainty`、`evidence_level`；
- `detections` 必须是数组；每项必须含 `bbox`（4 个有限数字）、`category`（非空字符串）、
  `attributes`（对象）、`description`（字符串）；
- `candidate_matches` 必须是数组；每项 `candidate_id` 非空、`score` 为 0–1 数字、`reason` 可选字符串；
- `uncertainty` 允许字符串或 0–1 数字；`event_hypothesis`/`evidence_level` 必须是字符串。

JSON 提取支持裸 JSON 和 ```` ```json ... ``` ```` 代码块，也容忍前后少量说明文字。
提取或校验失败时 `schema_valid=False`，`payload=None`，错误写入 `validation_errors`，**不填默认值**。

`bbox` 坐标系：相对“本次上传的图像”（有 ROI 时即裁剪图）的归一化 `[x1, y1, x2, y2]`，
范围 0–1。适配层只校验类型/结构，不强行改写坐标；下游使用前应按实际图像尺寸转换。

prompt 明确写入身份边界：模型只能给可见属性和候选建议，不能独立判定物品实例身份。

## 4. 错误、重试、超时、预算

### 4.1 重试

- `max_retries=N` 表示首次失败后最多再试 N 次，`attempts` 记录总尝试次数（最大 N+1）。
- HTTP 429、500–599、超时、网络错误：指数退避 `0.5s, 1.0s, 2.0s, ...`，单次上限 8 秒；
- HTTP 4xx（除 429）：**不重试**，立即返回失败；
- 超时：单次请求 `timeout_seconds` 同时作用于连接/读取（httpx 客户端级与请求级均设置）。

### 4.2 预算

- `daily_budget_cny` / `monthly_budget_cny` 为 `null` 表示不限制；
- 调用前检查“已用 + `estimated_cost_cny`（默认 0）”，达到或超过限额即拒绝；
  这是保守策略：没有预估成本时，可能在本轮调用后才略微超出限额，下一次调用会被拒绝；
- 成本回调 `cost_fn(usage) -> 元`；内置按 `input_price_per_mtok` / `output_price_per_mtok`
  计算：`(prompt_tokens * 输入价 + completion_tokens * 输出价) / 1e6`；
- 价格任一缺失 → `cost_cny=null`，不猜价格；
- 预算计数是按 provider 实例的内存计数，按本地日期/月滚动；**不持久化**，跨进程/重启会清零。
  生产接入若需硬预算，应在外部账本/网关再做一层持久化限额。
- provider 实例不是线程安全的；benchmark 单线程串行调用。并发服务应为每个 worker/请求使用独立实例，
  或在外层加锁与共享账本。

## 5. Benchmark 使用

默认图片目录（只读）：

`data/acceptance_workbench/real_20261029_122456/images`

命令（PowerShell，仓库根目录）：

```powershell
# 只校验配置、图片、ROI；不创建 HTTP client、不发网络请求
.\.venv314\Scripts\python.exe -m findy.vlm.benchmark --dry-run

# 只测 qwen，前 5 张，使用 ROI
.\.venv314\Scripts\python.exe -m findy.vlm.benchmark --provider qwen --limit 5 --roi .\roi.json

# 多 provider
.\.venv314\Scripts\python.exe -m findy.vlm.benchmark --provider qwen,glm --limit 3 --roi .\roi.json

# 离线测试
.\.venv314\Scripts\python.exe -m pytest tests/test_vlm_adapters.py -q
```

`--limit` 默认 5（`0` 表示全部）；`--out` 缺省写入 `data/vlm_benchmark/`（该目录被
`.gitignore` 忽略）。

`--roi` 支持三种 JSON 形状（像素坐标）：
```json
[120, 80, 520, 420]
```

```json
{"bbox": [120, 80, 520, 420]}
```

```json
{
  "2026/10/29/20261029T042541Z_e5a16551.jpg": [120, 80, 520, 420],
  "20261029T050838Z_52d46b68.jpg": [100, 60, 480, 400],
  "*": [120, 80, 520, 420]
}
```

ROI 超出图像范围会报错并跳过该图，不会静默裁剪/放大。

### 5.1 隐私默认值：拒绝完整桌面图

- 不传 `--roi` 时，真实运行默认**不上传**任何整图，provider 状态为 `REFUSED_FULL_FRAME`；
- 只有显式传 `--allow-full-frame` 才允许上传完整桌面图；该选项意味着画面中的桌面、纸张、
  屏幕、他人等都可能被上传，必须由用户单独授权并自行承担厂商数据保留风险；
- `--dry-run` 同样不会上传；它只读取图像尺寸并校验 ROI 边界。

### 5.2 输出

报告 JSON 包含：

- `requests`：调用 `generate` 的次数；`success_count` / `success_rate`（`ok=True` / `requests`）；
- `schema_valid_count` / `json_compliance_rate`（`schema_valid=True` / `requests`）；
- `latency_ms.p50` / `latency_ms.p95`（provider 级与总体）；- `usage`（`prompt_tokens` / `completion_tokens` / `total_tokens`，缺失时 `null` 并标 `usage_complete=false`）；
- `estimated_cost_cny`：价格任一项缺失或 usage 不完整时为 `null`，并标 `cost_complete=false`；
- `errors`：按 provider/图片记录 HTTP 状态、attempts、schema 错误；
- `not_verified`：未真实调用的 provider 及原因。

无 key 的 provider 状态为 `MISSING_API_KEY`，写入 `not_verified`，请求数为 0，费用为 `null`。
dry-run 所有 provider 均为 `NOT_VERIFIED`，并在 stderr 明确打印 `NOT_VERIFIED:` 行。

## 6. 隐私与合规设计

1. **图像上传独立授权**：VLM 调用与本地抓拍/云同步是不同授权项；`enabled=false` 是默认值。
2. **默认 ROI**：只上传物品局部图，降低桌面文件、屏幕、人脸等无关信息暴露；完整图需
   `--allow-full-frame` 显式确认。
3. **不上传用户日志**：适配层只发送当前图像和固定 prompt，不发送历史观测、数据库、设备日志。
4. **不落盘原始响应**：benchmark 报告只保留指标、schema 错误和状态码，不保存模型原文；
   `VlmResult.raw_text` 仅存在于内存，调用方可自行决定是否保留。
5. **Key 最小暴露**：只从环境变量读取，不使用命令行参数，不写入报告/日志/异常。
6. **传输**：默认 base URL 均为 HTTPS；生产环境应固定证书校验（httpx 默认开启）。
7. **数据保留**：厂商侧的数据保留、训练使用、跨境传输需按各厂商条款单独评估；对隐私敏感
   场景优先“本地检测/本地身份 + 云端仅低敏感辅助”或完全本地推理。
8. **身份边界**：VLM 不写身份结论；身份仍由本地多帧/候选/用户确认链路决定，避免模型幻觉
   直接污染物品记忆。

## 7. 真实调用前置条件

在标记任何 provider 为 VERIFIED 之前，必须完成：

1. 在控制台开通对应视觉模型，确认模型 ID、区域、计费方式；
2. 把 key 放进环境变量（不要写进仓库）：

   ```powershell
   $env:DASHSCOPE_API_KEY = "..."
   $env:ARK_API_KEY = "..."
   $env:QIANFAN_API_KEY = "..."
   $env:ZHIPU_API_KEY = "..."
   # 或统一覆盖：$env:FINDY_VLM_QWEN_API_KEY = "..."
   ```

3. 在 `config/vlm.yaml` 填 `model_id`，按控制台填入价格（元/百万 token）与预算；
4. 先 `--dry-run` 确认配置/图片/ROI；
5. 用 1 张已人工确认的 ROI 图、`--limit 1` 做首次真实调用，核对厂商账单和响应；
6. 检查返回 JSON 是否通过 schema，记录真实延迟/usage/费用；
7. 小样本通过后再扩大，且每次真实结果都保留可复核的原始请求时间、模型 ID、区域和报告文件。

## 8. 当前 NOT VERIFIED 清单

| 项目 | 状态 | 说明 |
| --- | --- | --- |
| Qwen3-VL-Plus 真实调用 | NOT VERIFIED | 无 key，未联网 |
| Doubao-Seed-2.1-Lite/Pro 真实调用 | NOT VERIFIED | 无 key，未联网 |
| ERNIE-4.5-Turbo-VL / ERNIE-5.0 Thinking 视觉真实调用 | NOT VERIFIED | 无 key，未联网 |
| GLM-4.6V / GLM-4.6V-Flash 真实调用 | NOT VERIFIED | 无 key，未联网 |
| 各厂商实际响应字段/内容片段形状 | NOT VERIFIED | 代码兼容 OpenAI 形状与千帆旧 `result`，但未真实回放 |
| 各模型对统一 JSON schema 的遵循率 | NOT VERIFIED | 无样本，未统计 |
| 真实延迟 P50/P95、成功率、JSON 合规率 | NOT VERIFIED | benchmark 尚无真实数据 |
| 各厂商真实价格/计费口径 | NOT VERIFIED | 配置留空，需以控制台为准 |
| 各模型真实可用性/限流/区域限制 | NOT VERIFIED | 需控制台与实调确认 |
| 完整桌面图上传合规结论 | NOT VERIFIED | 默认拒绝；需单独隐私评估 |
| 多图 pair 任务（两张图是否同一物品 / 两次观察是否发生位置变化） | **离线实现完成，真实调用 NOT VERIFIED** | `VlmRequest.image_bytes_b` + `findy/vlm/pair_benchmark.py`（pair JSON、GT 可选、dry-run 不发请求）；无 Key/授权，未做真实调用 |

**本文件不提供任何真实费用、成功率、延迟或模型效果结论。**

## 9. 文件与测试

新增文件：

- `findy/vlm/__init__.py`
- `findy/vlm/providers.py`
- `findy/vlm/config.py`
- `findy/vlm/benchmark.py`
- `config/vlm.yaml`
- `tests/test_vlm_adapters.py`
- `docs/design/vlm_provider_adapter.md`（本文件）

离线测试覆盖：4 个 provider 的请求体关键字段与响应解析、无 key 提前失败、JSON 提取/schema
成功与失败、429/500 重试与退避、4xx 不重试、超时、预算拒绝、成本回调、key 不出现在日志/
异常/repr、benchmark dry-run 不发请求、无 key provider 标记 NOT_VERIFIED、默认拒绝整图。

```powershell
.\.venv314\Scripts\python.exe -m pytest tests/test_vlm_adapters.py -q
.\.venv314\Scripts\python.exe -m findy.vlm.benchmark --dry-run
```

参考入口（真实接入前请以控制台文档为准）：

- 阿里云百炼：<https://help.aliyun.com/zh/model-studio/>
- 火山方舟：<https://www.volcengine.com/docs/82379>
- 百度千帆：<https://cloud.baidu.com/doc/qianfan-api/>
- 智谱 GLM-4.6V：<https://docs.bigmodel.cn/cn/guide/models/vlm/glm-4.6v>
