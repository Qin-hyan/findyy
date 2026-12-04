# 视觉模型第二线路：GLM-4.6V-Flash 评估与接入

> 日期：2026-12-05
> 结论：**可行**。已按"可切换的第二线路 + 自动回落"实现，默认不启用（需要 API Key）。

---

## 1. 为什么评估它

视觉识别是 Findy 的持续成本项（每次变化事件都要过一次 VLM）。智谱的
`glm-4.6v-flash` 是**免费**视觉模型，如果质量够用，可以把单次成本压到 0。

## 2. 事实核对（来自公开资料，非厂商承诺）

| 项 | 值 | 来源 |
|---|---|---|
| 接口 | `POST https://open.bigmodel.cn/api/paas/v4/chat/completions` | [智谱开放平台（社区封装文档）](https://pypi.org/project/glm-4.6v-flash-mcp/0.1.0/) |
| 模型 ID | `glm-4.6v-flash` | 同上 |
| 鉴权 | `Authorization: Bearer <ZHIPU_API_KEY>` | 同上 |
| 图片入参 | `image_url.url` 支持 URL 或 `data:image/jpeg;base64,...`；单图 ≤5MB、≤6000×6000、仅 jpg/png | [GLM-skills 官方脚本说明](https://github.com/zai-org/GLM-skills/blob/main/skills/glmv-caption/scripts/glmv_caption.py) |
| 多图 | GLM-4.6V 系列单请求 ≤50 张 → **双图 before/after 完全够用** | 同上 |
| 上下文 | 128K | [社区项目说明](https://github.com/yblt/glm-vision) |
| 免费 | 是；但**有速率限制，超限返回 429** | 同上 |

**兼容性结论**：它是 OpenAI 兼容的 `chat/completions`，而本仓库
`findy/vlm/providers.py::GlmVlm` 已经实现了该适配器（只是 `model_id` 为空）。
接入成本极低——**不需要新写 provider，只需配置 + 回落逻辑**。

## 3. 已实现的改动

| 文件 | 改动 |
|---|---|
| `findy/vlm/chain.py` | 新增：按 `role`（primary/fallback）+ `priority` 排序；失败按"可重试"判定自动换线路；返回 `attempts` / `fallback_from` 便于审计 |
| `findy/edge/pair_vision.py` | 双图链路改用 chain（免费线路优先，失败回落） |
| `findy/refactor/vision.py` | 单图链路同样改用 chain，保持原有返回结构不变 |
| `findy/api.py` | `POST /api/vlm/providers/{name}` 支持写入 `role` / `priority` |
| `config/vlm.yaml` | `glm` 填好 `model_id: glm-4.6v-flash`、`role: primary`、`priority: 10`、价格 0；`deepseek` 标为 `role: fallback` |

线路顺序示例（`config/vlm.yaml` 默认）：

```
glm (free, primary) → deepseek (paid, fallback)
```

429/5xx/超时 → 自动落到 deepseek；schema 不合规 → 也换线路试一次；
配置错误（缺 Key）→ 不重试（换线路没意义）。

## 4. 隐私代价（必须知情）

免费模型通常允许厂商**用请求内容改进服务**。Findy 上传的是**已打码的关键帧**
（`privacy_guard` 在生成关键帧前处理过），不是原始未打码图；但如果对
"桌面照片离开本机"敏感，应只启用付费线路，或把 `glm` 的 `role` 改成 `fallback`
（只在主线路失败时才用）。已在 `config/vlm.yaml` 注释中写明。

## 5. 未验证（需要 Key 才能做）

| 项 | 状态 |
|---|---|
| 真实调用是否 200 | `NOT VERIFIED`（本机没有 ZHIPU_API_KEY） |
| 双图 schema 是否稳定（`validate_vlm_payload`） | `NOT VERIFIED` |
| 限流阈值与并发表现 | `NOT VERIFIED` |
| 识别质量 vs deepseek-v4.1 | `NOT VERIFIED` |

**验证方法**（拿到 Key 后）：

```powershell
$env:ZHIPU_API_KEY = "你的key"
python -m findy.vlm.benchmark --dry-run      # 只校验配置与请求构造
python -m findy.vlm.pair_benchmark           # 双图通路小样本（会真实调用）
```

## 6. 为什么不直接替换主线路

1. **质量未知**：没有对比数据；免费模型在严格 JSON schema 上可能更差；
2. **限流未知**：高峰期 429 会直接影响"变化事件"的实时性；
3. 现有 deepseek 线路已在用，先做"第二线路 + 自动回落"，有对比数据后再决定是否提为主线路。

## 7. 成本效果（估算，非实测）

| 场景 | 单次成本 | 说明 |
|---|---|---|
| 全用 deepseek | 按 token 计费 | 现状 |
| glm 优先、失败回落 | **多数请求 0 元** | 只有 429/失败时才产生 deepseek 费用 |
| 事件率 1.42%（实测） | 事件驱动上传，非逐帧 | 成本随事件数线性增长 |

> 真实金额取决于厂商当日价格与 token 数。`config/vlm.yaml` 里 glm 价格填 0、
> deepseek 价格留空（null），因此费用估算显示 null，**不会用硬编码价格伪造费用**。