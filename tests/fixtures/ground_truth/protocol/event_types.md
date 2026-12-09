# Findy Ground Truth 事件类型字典（Event Types）

> 状态：**BLOCKED / AWAITING USER DATA**。本文只定义事件类型，**不包含任何真实标注**。
> 与 [`annotation_schema.json`](annotation_schema.json) 的 `event_type` 枚举一一对应；字段与指标口径见
> [`docs/testing/ground_truth_dataset_protocol.md`](../../../../docs/testing/ground_truth_dataset_protocol.md)。

## 0. 使用规则

1. 一条事件 = 一次**可判定**的物品状态变化；时间取首次可判定的那一帧，而不是动作结束帧。
2. 事件分两组：
   - **change**：`object_appeared`、`object_left`、`object_moved`、`object_occluded`、`object_reappeared`
     → 进入 Change Recall / Precision 的 TP/FN 统计。
   - **non-change**：`no_change`、`irrelevant_motion`、`lighting_change`
     → 用于测误报：系统在这些窗口报出物品变化即记 FP。
3. 同一 `object_id`、同一 `event_type`、间隔小于 `T_match`（默认 2 s）的连续判定合并为一条。
4. 不同物品的事件即使时间重叠也各自记录；一次动作导致“A 移动 + B 被遮挡”就记两条（不同 `object_id`）。
5. 拿不准时写低 `confidence` 并在 `annotator_notes` 说明原因；**禁止猜测**，禁止用模型输出直接当 GT。
6. 事件必须回答四个问题：哪个物品、什么变化、何时、可见性如何；缺一项就不允许写入 `events[]`。

## 1. 类型汇总

| event_type | 中文 | 分组 | 是否必须有 object_id |
|---|---|---|---|
| `object_appeared` | 新物品进入 | change | 是 |
| `object_left` | 物品离开 | change | 是 |
| `object_moved` | 物品移动 | change | 是 |
| `object_occluded` | 物品被遮挡 | change | 是 |
| `object_reappeared` | 物品重新出现 | change | 是 |
| `no_change` | 状态未变化 | non-change | 是（按物品打点） |
| `irrelevant_motion` | 无关运动 | non-change | 否（必须为 null） |
| `lighting_change` | 光照变化 | non-change | 否（必须为 null） |

## 2. `object_appeared` — 新物品进入

- **定义**：物品在 session 内**首次**出现，`objects[]` 中没有该 `object_id` 的历史记录。
- **触发**：画面从“无此物”变为“可见/部分可见”，且此后可被持续观察。
- **示例**：用户把钥匙放到桌面左前区；从抽屉里取出一支笔放到桌面。
- **易混淆**：
  - 与 `object_reappeared` 的区别：该物品本 session 是否出现过。出现过 → 只能记 `reappeared`。
  - 与 `irrelevant_motion` 的区别：是否产生了可跟踪的新物品；只是手经过 → 不是 appeared。
  - 基线中一直存在、只是第一次被标注 → 不算 appeared（应作为 `objects[]` 初始可见项）。

## 3. `object_left` — 物品离开

- **定义**：物品离开画面或被带离桌面，且在当前 session 内**不再出现**（后续若返回另记 `object_reappeared`）。
- **触发**：`visible/partially_visible → out_of_frame`，或物品被拿走离开视野。
- **示例**：手机被装进口袋带出画面；杯子被端走。
- **易混淆**：
  - 与 `object_occluded` 的区别：离开是“不在画面/不在场景”，遮挡是“仍在原地、被别的东西挡住”。
  - 若物品只是被完全挡住（0% 可见）但仍在桌面 → `object_occluded` + `occlusion_level=3`，**不是** left。
  - 若物体被移到画面外后又回来 → 先 `object_left`，回来时 `object_reappeared`（`previous_visibility_state=out_of_frame`）。

## 4. `object_moved` — 物品移动

- **定义**：同一 `object_id` 在画面内位置发生**实质变化**（不是抖动或相机晃动）。
- **实质变化判定**：bbox 中心位移 > 物体自身长边的 50%，或跨越桌面分区（`position_description` 的分区名变化）。
  小于该阈值的位移视为噪声，不记事件；连续多次小位移最终跨区时，以跨区那一帧记一条。
- **示例**：键盘从桌面左侧推到右侧；水杯从显示器前挪到桌角。
- **易混淆**：
  - 与 `object_occluded` 的区别：位置变但可见性基本不变 → moved；位置没变但被挡住 → occluded。
    一次动作两者都有时，记 moved + 若遮挡持续成立另记 occluded（同对象，用 `related_event_id` 关联）。
  - 与 `irrelevant_motion` 的区别：移动的必须是 `objects[]` 里的物品；影子/手/宠物移动不算 moved。
  - 相机被碰导致整幅画面平移 → 不是 moved，属于采集事故，该 session 记 `rejected`。

## 5. `object_occluded` — 物品被遮挡

- **定义**：物品仍在画面内（或仍在桌面），但因其他物体/手/纸张遮挡导致可见比例下降。
- **触发**：`visible → partially_visible/occluded`，或遮挡等级从 1 升到 2/3。
- **必填**：`occlusion_level` 按协议第 6.1 节取可见面积等级；`previous_visibility_state` 必须填写。
- **示例**：把书盖在键盘上；手在画面前停留挡住水杯；把耳机塞进线缆堆里。
- **易混淆**：
  - 与 `object_left` 的区别：看物品是否仍在场景内、遮挡物是否可解释；遮挡解除后应回到原位。
  - 与 `lighting_change` 的区别：过曝/反光导致看不清不是遮挡，记 `lighting_change`，不得抬高 `occlusion_level`。
  - 多个遮挡物叠加时按**最终仍可见面积**取等级，并在 `annotator_notes` 写明是哪些遮挡物。

## 6. `object_reappeared` — 物品重新出现

- **定义**：此前不可见（被遮挡或离开画面）的物品重新可见，且 `objects[]` 中有该 `object_id` 的历史记录。
- **触发**：`partially_visible/occluded → visible`（遮挡解除），或 `out_of_frame → visible`（返回）。
- **必填**：`previous_visibility_state` 必须区分 `occluded` 还是 `out_of_frame`。
- **示例**：移开盖在键盘上的书；手机被放回桌面原位置。
- **易混淆**：
  - 与 `object_appeared` 的区别：本 session 是否已有该 `object_id`。没有历史 → appeared。
  - 与 `object_moved` 的区别：reappeared 强调“从不可见变可见”；重新出现时同时换了位置，可同时记 moved +
    reappeared（两条，用 `related_event_id` 关联）。
  - 遮挡解除但只恢复成 `partially_visible` → 仍记 reappeared（visibility_state=partially_visible），不要硬等完全可见。

## 7. `no_change` — 状态未变化

- **定义**：在脚本化静止窗口内，物品状态（位置、可见性、存在性）没有变化，按打点记录。
- **采样**：静止窗口内每 10 s 打一个点（可参数化）；每条记录一个 `object_id` 或在 `objects[]` 中选代表物品。
- **示例**：T0 空镜 5 s 后的打点；放入物品 A 后静置 5 s 内的打点。
- **用途**：系统在这些窗口内报出任何物品变化 → 记 FP，用于 Change Precision 与误报率分析。
- **易混淆**：
  - 与 `irrelevant_motion` 的区别：no_change 是“确实什么都没变”；irrelevant_motion 是“有人/手在动，但物品没变”。
  - no_change 不是“系统没报事件”的证明；GT 由标注者看画面填写，与系统输出无关。

## 8. `irrelevant_motion` — 无关运动

- **定义**：画面中有运动，但没有引起任何 `objects[]` 物品的状态变化，也不是光照变化。
- **示例**：手从画面前经过却没碰物品；人物在背景走动；宠物穿过画面；衣角晃动。
- **字段**：`object_id`、`object_category`、`bbox`、`position_description` 必须为 `null`，`occlusion_level=0`。
- **用途**：测系统是否把“运动”误判成“物品变化”；落在这个窗口里的物品变化事件记 FP。
- **易混淆**：
  - 与 `object_moved` 的区别：运动主体不是登记物品，或物品位置未实质变化。
  - 与 `lighting_change` 的区别：由人或物体移动引起的阴影变化 → irrelevant_motion；由灯/窗帘/曝光引起的 → lighting_change。

## 9. `lighting_change` — 光照变化

- **定义**：开关灯、拉窗帘、强光反射、局部过曝/欠曝等引起的画面亮度/颜色变化，没有物品状态变化。
- **示例**：按下台灯开关；打开窗帘导致桌面右侧过曝；手机屏幕反光扫过桌面。
- **字段**：同 `irrelevant_motion`，物品相关字段为 `null`，`occlusion_level=0`。
- **可见性**：因过曝导致细节不可辨时，`visibility_state` 允许 `unknown` 并在 `annotator_notes` 说明；
  **不得**把它记成 `object_occluded`。
- **用途**：测光照变化误报；这是复杂桌面（强光反射/过曝）的核心压力场景。

## 10. 易混淆对照速查

| 场景 | 正确事件 | 关键判据 |
|---|---|---|
| 物品被书完全盖住 | `object_occluded` + level 3 | 仍在桌面、遮挡物可解释 |
| 物品被拿走带出画面 | `object_left` | 不再在画面/场景内 |
| 盖住物品的书被移开 | `object_reappeared`（prev=occluded） | 遮挡解除、同 object_id |
| 手机被拿走后放回桌面 | `object_left` → `object_reappeared`（prev=out_of_frame） | 有离开、有返回 |
| 键盘被推到桌角 | `object_moved` | 位置实质变化、可见性不变 |
| 手在物品前停留挡住它 | `object_occluded` | 遮挡物是手、物品原位 |
| 手经过但没碰物品 | `irrelevant_motion` | 物品状态不变 |
| 台灯被打开导致过曝 | `lighting_change` | 全局亮度/曝光变化 |
| 静止窗口内一切不变 | `no_change` | 无运动、无物品变化 |
| 同款耳机出现第二只 | `object_appeared` + 新 `object_id` | 不能复用第一只的 ID |

## 11. 标注注意事项

- `object_id` 必须按**物理身份**分配：同类同款但不同实物要用不同 ID；同一实物移动/被遮挡后保持同一 ID。
- `bbox` 取事件首次可判定帧的**最后可见位置**；`object_left` 用离开前最后一帧的位置。
- `confidence` 是标注者信心，不是模型分数；低于 `C_min`（默认 0.6）的事件仍保留，但评估时单独过滤计数。
- 不确定“遮挡还是离开”时：看遮挡物是否可解释、物品是否还在场景内；仍不确定则写低 `confidence` 并在
  `annotator_notes` 记录两种可能，由仲裁者裁决。
- 任何事件都不得引用不存在的 `object_id`；`objects[]` 与 `events[]` 必须能通过协议第 4 节的引用校验。