# Findy 视觉识别技术路线核查（只读，2026-11-18）

> 范围：核对“产品设计目标（国内 VLM 参与视觉理解）”与当前代码实现。
> 本次**未修改任何代码**、未创建平行任务；只读代码/配置/文档并运行离线测试。
> 证据：`findy/detector.py`、`findy/embedder.py`、`findy/pipeline.py`、`findy/matcher.py`、
> `findy/vlm/`、`findy/cloud_sync.py`、`config/vlm.yaml`、`docs/benchmarks/vlm_benchmark_report.md`。

## 1. 当前职责

### OWLv2（`findy/detector.py`）
- 只负责**目标检测**：输入整帧，输出 `class_zh / class_en / confidence / bbox_px`。
- 中文词表 `config/objects.yaml` 映射为英文 prompt；当前约 23 个可检测类别。
- 本地 CPU 推理；默认模型路径在配置中，不依赖云。
- 不做实例身份判断，不做长期记忆。

### DINOv2（`findy/embedder.py`）
- 只负责**实例视觉特征**：对每个检测框裁剪图（`crop_with_margin`）取 CLS token，L2 归一化。
- 不检测、不分类；向量写入本地检测记录/track prototype。
- 身份关联（`findy/matcher.py`）把 DINOv2 外观相似度与颜色、区域先验、时间新鲜度、IoU 组合，
  输出 matched / ambiguous / new；低置信度挂起，需用户确认。
- 仍是**本地身份引擎**，没有 VLM 结果注入。

### 国内 VLM API Adapter（`findy/vlm/`）
已实现（离线）：
- 4 家 Provider：阿里云百炼 Qwen、火山方舟 Doubao、百度千帆 ERNIE、智谱 GLM；
- OpenAI 兼容请求、Bearer、超时/重试、预算上限、JSON 提取与统一 schema 校验；
- 统一 schema：`detections`（框/类别/属性/描述）、`candidate_matches`、
  `event_hypothesis`、`uncertainty`、`evidence_level`；
- 多图 pair：`same_object`、`position_changed`（仅可见证据建议，不独立定身份）；
- ROI：`--roi` 像素框裁剪，默认**拒绝整桌面图**（`REFUSED_FULL_FRAME`，需显式 `--allow-full-frame`）；
- Benchmark / pair_benchmark CLI：dry-run 不发请求；缺 Key/模型时标 `NOT_VERIFIED`。

## 2. 真实调用与结构化输出

- **真实 API 调用：0 次 / NOT VERIFIED。**
- 环境变量 `DASHSCOPE_API_KEY / ARK_API_KEY / QIANFAN_API_KEY / ZHIPU_API_KEY` 均未设置；
  `FINDY_VLM_ENABLED` 未设置；`config/vlm.yaml` 里 4 个 provider 全部 `enabled: false`、`model_id: ""`。
- 因此**没有真实图片输入**、没有真实厂商响应、没有真实 JSON 合规率/延迟/费用数据。
- 离线测试 32 项（`tests/test_vlm_adapters.py`、`tests/test_vlm_pair.py`）通过，仅证明代码契约，不证明厂商可用。

## 3. ROI 裁剪与上传链路

- **本地 ROI 裁剪已实现**：pipeline 用 `crop_with_margin` 为每个检测生成 crop，供 DINOv2/颜色/记忆存储；
  不是为 VLM 上传。
- **VLM Benchmark 的 ROI 裁剪已实现**：`--roi` 支持像素 bbox；超出图像会报错；默认无 ROI 拒绝整图。
- **生产链路的 ROI→VLM 上传未实现**：`findy/pipeline.py` 不 import `findy/vlm`，抓拍流程不会调用任何 VLM；
  没有上传队列、授权 UI、失败重试、费用记录接入主链路。
- **整图上传未被默认允许**；但也没有生产级“逐物品 ROI 上传”的同意/审计。

## 4. 云端结果能否进入身份记忆引擎

- **不能。**
- `findy/cloud_sync.py` 只有**出站**：本地观测元数据 → 云端 `/api/v1/observations`；
  用户日志文本 → `/api/v1/logs`（默认关闭）。
- 没有云端 → 本地的结果拉取/回调/消费；云端 VLM 或对象结果没有进入 `matcher` / `pipeline`。
- 身份结论仍完全由本地 DINOv2 + 颜色 + 区域 + 时间 + 用户确认决定；VLM 的
  `candidate_matches`/`same_object` 即使未来返回，也只应作为**候选证据**，不能直接定身份。

## 5. 与产品设计目标的差距

1. **VLM 未进入主链路**：产品设计希望国内 VLM 参与类别/属性/外观理解；当前只在 benchmark CLI 中可用。
2. **没有真实对照数据**：4 家模型没有一次真实调用，无法比较质量/延迟/费用/JSON 合规率。
3. **没有生产 ROI 上传**：本地 crop 只服务 DINOv2/记忆；没有“框 → ROI → 授权 → 上传 → 结果合并”的链路。
4. **没有云端结果回流**：云端结果无法进入身份引擎；也没有候选证据的置信度融合/校准。
5. **检测/VLM/身份三层没有 contract 测试**：VLM schema 与 matcher 的候选 ID/分数映射未接通。
6. **隐私授权不完整**：benchmark 有拒绝整图；生产链路还没有逐次上传同意、ROI 最小化审计和费用上限 UI。
7. **没有 GT**：即使现在接 VLM，也无法判断“类别/属性/同一实物”是否真的更准。

## 6. 对照表

| 产品设计目标 | 当前实现 | 未完成工作 |
|---|---|---|
| 目标检测输出物品位置框 | **已实现**：本地 OWLv2，23 类开放词表，输出 bbox/类别/置信度；CPU 慢 | 真实场景 Recall/mAP 基线；小目标/遮挡优化；检测词表与现场类别校准 |
| VLM 识别类别、属性、外观特征 | **仅离线 Adapter**：4 家 Provider、统一 schema、ROI、预算/重试；主链路未调用 | 真实 Key/模型 ID；真实图片/ROI 调用；JSON 合规率、延迟、费用；类别/属性与本地检测融合 |
| 实例身份关联（同一件实物） | **本地已实现**：DINOv2 + 颜色/区域/时间/IoU；matched/ambiguous/new；用户确认合并 | 重复建档根治；VLM candidate/same_object 证据融合；同款多件拆合；GT 校准 |
| ROI 裁剪与上传 | 本地 crop 已实现；Benchmark `--roi` 已实现；默认拒绝整图 | 生产级 ROI 上传队列、授权 UI、失败重试、审计、费用上限 |
| 云端模型结果进入身份记忆 | **未实现**：只有本地→云端出站；无回流 | 云端结果拉取/回调、候选 ID 映射、置信度校准、冲突处理、用户确认 |
| 国内 VLM 对照测试 | **未做真实调用**：32 项离线测试；0 次 API 调用；无 Key/图/授权 | 4 家真实小样本 benchmark；成本/延迟/合规/质量报告；推荐结论 |
| 隐私边界 | 本地默认；VLM benchmark 默认 ROI、拒绝整图；日志/元数据云同步默认关闭 | 生产逐次授权、ROI 最小化、数据删除/撤销、云端结果留存策略 |
| 本周五本地闭环优先 | 本地 ESP32→检测→身份→网页已通短链路；30 分钟长稳 FAIL | 先修长稳/重复建档；VLM 不阻塞本周五演示 |

## 7. 结论与路线图影响

- 当前是 **“本地 OWLv2 检测 + 本地 DINOv2 身份 + 离线 VLM Adapter”**，不是“云端 VLM 主链路”。
- 产品设计目标没有丢，但**尚未接入主链路、没有真实调用、没有 ROI 上传、没有云端回流**。
- 本周五：**VLM 不进入关键路径**；优先 ESP32 长稳 + 重复建档修复，保持本地闭环。
- 后续若要做 VLM：
  1. 先小样本 dry-run + 真实 ROI benchmark（需 Key/模型 ID/图像授权）；
  2. 只把 VLM 作为**候选证据**接入 matcher，不直接定身份；
  3. 先 shadow 模式（不影响用户结论），有 GT 后再评估是否启用。

## 8. 本次核查命令（只读）

```powershell
git grep -n "vlm\|Vlm\|candidate_matches" -- findy/pipeline.py findy/matcher.py findy/query.py
.\.venv314\Scripts\python.exe -m pytest tests -k vlm -q   # 32 passed
```

> 测试通过不等于厂商 API 可用；真实调用仍为 NOT VERIFIED。
