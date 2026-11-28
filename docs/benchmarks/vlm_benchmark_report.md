# 国内 VLM API Provider Adapter 与 Benchmark 报告（本轮）

- 日期：2026-11-16（Asia/Shanghai，非高峰窗口）
- 代码：`findy/vlm/{providers,config,benchmark}.py`、`config/vlm.yaml`
- 测试：`tests/test_vlm_adapters.py` → **29 passed**；全量 `pytest tests` → **223 passed**
- 真实 API 调用：**0 次 / NOT VERIFIED**（没有厂商 API Key，也没有第三方图像上传授权）
- 证据：`python -m findy.vlm.benchmark --dry-run` 输出 `.tmp_store/vlm_dryrun.json`（requests=0、cost=null、4 家全部 DISABLED）

## 1. 已实现（PASS，代码/离线测试）

| 能力 | 状态 |
|---|---|
| 统一 `VlmRequest` / `VlmResult`、统一 JSON schema（detections/candidate_matches/event_hypothesis/uncertainty/evidence_level） | PASS（离线测试） |
| 四家 Provider 适配器：qwen（DashScope OpenAI 兼容）、doubao（Ark）、ernie（千帆 v2）、glm（BigModel） | PASS（请求体/响应解析测试，MockTransport，未联网） |
| JSON 提取与 schema 校验；不合规 `schema_valid=False` 且不填默认值 | PASS |
| 超时/重试（429/5xx 重试、4xx 不重试）、预算上限拒绝、attempts 记录 | PASS |
| API Key 只从环境变量读取；日志/异常/报告不输出 key | PASS（测试断言 key 不出现在文本） |
| 图像隐私：默认拒绝整图，必须显式 `--allow-full-frame`；支持 ROI JSON；文档声明上传授权独立于元数据 consent | PASS（dry-run 拒绝逻辑） |
| benchmark dry-run：不发请求、逐 provider 标记 DISABLED/MISSING_API_KEY、费用 null | PASS |
| 模型不能独立决定物品实例身份（prompt 明确约束，candidate_matches 只能引用调用方候选） | PASS（prompt 契约） |

> 说明：以上“PASS”仅指代码与离线测试；**不代表任何一家真实厂商 API 可用性/响应形状已被验证**。

## 2. 统一实验任务覆盖情况（诚实矩阵）

| # | 任务 | 实现状态 |
|---|---|---|
| 1 | 常见物品识别 | Prompt/schema 支持；真实调用 NOT VERIFIED |
| 2 | 细粒度属性描述 | Prompt/schema 支持；NOT VERIFIED |
| 3 | 小物品及遮挡场景 | 需要 ROI 裁剪工具链 + 真实调用；NOT VERIFIED |
| 4 | 相似物品区分 | Prompt/schema 支持（candidate_matches）；NOT VERIFIED |
| 5 | 两张图片是否同一件物品 | **多图 pair Adapter + `pair_benchmark.py` 已实现（offline）**；真实调用 NOT VERIFIED |
| 6 | 两次观察之间是否发生位置变化 | **多图 pair Adapter + `pair_benchmark.py` 已实现（offline）**；真实调用 NOT VERIFIED；事件时间差仍由后端计算 |
| 7 | 位置区域描述 | Prompt/schema 支持；NOT VERIFIED |
| 8 | 无效画面与物品缺失区分 | Prompt 支持空 detections + uncertainty；NOT VERIFIED |
| 9 | JSON Schema 合规率 | 离线校验 PASS；真实模型合规率 NOT VERIFIED |

**多图 pair 说明**：`VlmRequest` 支持 `image_bytes_b`；`findy/vlm/pair_benchmark.py` 读取 pair JSON（`a`/`b` 图片、可选 `gt_same_object`/`gt_position_changed`），
dry-run 不发请求；真实调用需 Key 与授权，当前未执行。示例：`python -m findy.vlm.pair_benchmark --pairs config/vlm_pairs.example.json --dry-run`。

**结论**：本轮不能交付“各候选模型真实 Benchmark 对比”。任何质量/速度/费用排名都会是编造，因此不提供。

## 3. 价格参考（用户提供，未核实；不是报价承诺）

| 模型 | 输入（元/百万 token） | 输出（元/百万 token） | 备注 |
|---|---:|---:|---|
| Qwen3-VL-Plus | ≈1 | ≈10 | 北京地域、输入 ≤32K 档；新用户免费额度有条件 |
| Doubao-Seed-2.1-Lite | ≈0.80 | ≈2.70 | 常规在线；低延迟模式不同 |
| Doubao-Seed-2.1-Pro | ≈6 | ≈30 | 常规在线 |
| ERNIE-4.5-Turbo-VL | ≈3 | ≈9 | 以千帆控制台为准 |
| ERNIE-5.0 Thinking 视觉 | ≈6–10 | ≈24–40 | 以千帆控制台为准 |
| GLM-4.6V | 以控制台为准 | 以控制台为准 | 未核实 |
| GLM-4.6V-Flash | 官方标注免费 | — | 配额/限流/稳定性未核实 |

**这些价格没有写入代码或配置默认值**；`config/vlm.yaml` 的价格字段全部为 `null`，费用估算输出 `null`，避免伪造费用。

## 4. 费用模型（待真实 usage 填充）

```
cost_cny = prompt_tokens/1e6 * input_price_per_mtok
         + completion_tokens/1e6 * output_price_per_mtok
cost_per_1000_observations = Σ(每次请求 cost_cny) / 请求数 * 1000
```

当前状态：**无法计算**——没有真实 API 调用，没有真实 prompt/completion tokens。
不允许用假设的 token 数生成“每 1000 次观察费用”数字；报告与 benchmark 输出中该值为 `null`。

## 5. 推荐（仅价格假设，不能替代真实测试）

由于缺少真实 benchmark，**不能给出基于质量/速度/成本的综合排名**。在“仅看标价 + 免费额度”的假设下，可列为待验证的候选顺序：

1. **GLM-4.6V-Flash**（免费，若配额/限流可接受）——低成本/离线批处理优先验证；
2. **Doubao-Seed-2.1-Lite**（输入 0.80/输出 2.70）——常规在线识别；
3. **Qwen3-VL-Plus**（输入 1/输出 10）——质量与成本折中候选；
4. **ERNIE-4.5-Turbo-VL / GLM-4.6V**——更高成本，留给困难样本复核；
5. **Doubao-Seed-2.1-Pro / ERNIE-5.0 Thinking**——仅在高价值低置信复核场景评估。

**以上只是基于公开标价的待验证假设，不是真实测试结论。** 没有 API Key/充值/图像上传授权前，任何“性价比最高”结论都不成立。

## 6. 真实调用前置条件（阻塞项）

1. 各厂商控制台开通模型并确认**实际可调用模型 ID、地域、价格**；
2. 设置环境变量（示例）：`DASHSCOPE_API_KEY` / `ARK_API_KEY` / `QIANFAN_API_KEY` / `ZHIPU_API_KEY`；
3. 在 `config/vlm.yaml` 填 model_id、价格、预算，`enabled: true`；
4. 用户显式授权第三方图像上传（独立于云同步 consent），并准备允许上传的 ROI 图像集（合成/公开/已授权，不用私人桌面原图）；
5. 运行：`python -m findy.vlm.benchmark --provider qwen --limit 5 --roi roi.json --out ...`；
6. 若模型输出 schema 不合规，如实记录，不回填检测结果。

## 7. 复现命令

```powershell
cd D:\Findyy
.\.venv314\Scripts\python.exe -m pytest tests/test_vlm_adapters.py -q   # 29 passed
.\.venv314\Scripts\python.exe -m findy.vlm.benchmark --dry-run          # 不发请求，全部 NOT_VERIFIED
.\.venv314\Scripts\python.exe -m findy.vlm.benchmark --help
```
