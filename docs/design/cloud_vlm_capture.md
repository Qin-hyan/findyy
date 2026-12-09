# 网页抓拍 → 云端 VLM 识别（手动）

## 流程

```text
点击“立即抓拍”
→ 本地 /api/capture（ESP32 真实抓拍 + 本地检测/身份）
→ 本地抓拍成功、写入记忆
→ 自动 POST /api/captures/{id}/cloud-analyze
→ 读取已遮罩的本地抓拍图（最长边 1600，JPEG 90）
→ 调用已启用的 VLM Provider（当前 DeepSeek deepseek-flash）
→ 网页下方显示“云端 VLM 识别”卡片
```

## 当前行为

- **只对“立即抓拍”按钮生效**；自动采集、回放、手机上传不会自动调用云端（避免成本和隐私问题）。
- 云端失败不影响本地抓拍/身份；页面显示云端错误。
- 上传的是本地已隐私遮罩的图；没有上传相册/文件。
- 结果是**即时展示**，当前未写入数据库；刷新页面后不会保留（本地抓拍结果仍保留）。
- 延迟实测：本地约 6–8s + DeepSeek 单帧约 20s；点击后总共约 25–30s。
- 无人工 GT，云端候选不能当精度结论；类别/属性可能有误。

## 配置

在 `/vlm-config` 填 DeepSeek（或其它 Provider）的 Key、Model ID，勾选启用并保存。
没有已启用 Provider 时，接口返回 `stage=config`，不影响抓拍。

## 证据

- 实测：`deepseek` / `deepseek-flash`，单帧 10 个检测、schema 合法、延迟 21.8s（遮罩后的图）。
- 网页实测：点击抓拍 → 本地 10 个 + 云端 13 个候选，云端面板正常显示。
- 覆盖率试点：`docs/audit/deepseek_coverage_pilot.md`。
