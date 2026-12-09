# 用户物品档案（主动登记）设计与实现

- 日期：2026-11-17
- 代码：`findy/api.py`（`POST /api/objects`、`GET /api/objects/{id}/cover`）、`findy/schema.sql`、`findy/db.py`、`web/items.html`、`web/static/app.js`
- 测试：`tests/test_object_create.py`（2 项）+ 浏览器 41/41

## 1. 用户任务

- 用户可主动建立物品档案：名称、类别、描述/备注、至少一张照片；
- 档案本地持久化；照片是受保护用户内容，**永不参与位置学习 FIFO**；
- 档案与系统观测共用稳定 `object_id`（本地 `tracks.id`），因此后续同一物品被识别时可关联到该档案；
- 系统观测事件与用户日志分开保存（`track_events`/`detections` vs `user_logs`）。

## 2. 数据模型

`tracks` 新增：

| 列 | 说明 |
|---|---|
| `user_created` | 1 = 用户主动登记 |
| `description` | 用户描述/备注（≤1000 字） |
| `cover_image_path` | 建档照片本地路径；受保护，不进入 `position_samples` |

建档时同时写入 `prototype`（图像 embedding）与 `color_hist`，作为后续身份匹配的初始视觉特征；`prototype_n=1`。
类别必须来自已加载目录（`config/objects.yaml`），避免自由文本造成类别漂移。

## 3. API

### `POST /api/objects`（multipart）

字段：`name`（必填，≤60 字）、`class_zh`（必填，目录内类别）、`description`（可选，≤1000 字）、`image`（必填，JPEG/PNG，≤10MB）。

返回：`{ok, object:{track_id,label,class_zh,description,cover_url,user_created}}`。

校验失败：400（空名称/未知类别/缺图/坏图/超大）；视觉模型不可用：503。
失败不会写入半成品档案。

### `GET /api/objects/{id}/cover`

返回建档照片（JPEG/PNG）；不存在 404。路径不暴露给前端。

列表/详情额外返回 `description`、`cover_url`、`user_created`；详情无 detection 时用 cover 作为展示图。

## 4. 隐私与安全

- 照片只存本地 `data/object_covers/`，不自动上传云端/第三方；
- 上传接口不做公开分享，不生成公开 URL；
- 图片类型/大小校验；文件名由服务端生成，不使用用户文件名；
- FIFO 清理只作用于 `position_samples` 与 `data/memory_fifo/`，不触碰 `object_covers/`。

## 5. 已知限制 / NOT VERIFIED

- 用户建档照片只有一张时，视觉身份特征较弱；后续观测匹配仍依赖本地 DINOv2 原型与颜色特征，真实精度 NOT VERIFIED（无 GT/真机）。
- 暂无“编辑档案名称/描述/更换照片”UI/API（日志可编辑；档案编辑为下一轮）。
- 暂无删除物品档案接口（避免误删观测证据；需设计软删除与关联策略）。
- 建档照片不参与位置学习样本统计。
