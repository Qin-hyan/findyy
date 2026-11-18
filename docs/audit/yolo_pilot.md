# YOLO 桌面物品离线试点（2026-11-18）

> 状态：**PILOT_ONLY**。不接入 Findy 主链路、不写数据库、不做身份关联；只用于与 OWLv2 的人工对照。
> 工具：`tools/yolo_pilot.py`（独立 `.venv-yolo`，不污染 `.venv314`）。
> 原始照片/标注图只在本机 `.tmp_store`，未提交。

## 模型与许可

- 使用 **YOLO26s**（Ultralytics 8.4.215，COCO 80 类预训练）。
- **许可：AGPL-3.0**；闭源产品/SaaS/嵌入式商用需 Ultralytics Enterprise License，
  或改用 Apache-2.0 的替代（如 YOLOX、RT-DETR）。**试点可以，不能直接并入产品。**
- 与 OWLv2（Apache 系）不同：YOLO 是**闭集**，只认训练过的类别；新类别需重新训练/微调。

## 首张测试照片（用户提供）

- 2730×1536，真实桌面。
- YOLO26s CPU：**3.37 秒 / 12 个框**（同一台机器，OWLv2 通常 6–30 秒）。
- 结果：
  - 高置信：laptop 0.93、keyboard 0.93、mouse 0.88；
  - 中低置信：book 0.64/0.51/0.41/0.28、teddy bear 0.44、bottle 0.35/0.30/0.28、keyboard 0.33。
- 明显漏检：耳机（COCO 无 headphones 类）、台灯、镜子、线材、纸张、蓝色包装等。
- 误检/重复：笔记本键盘被当成第二个 keyboard；部分 book/bottle 框可能不对。

## 结论（暂定）

- YOLO 在 COCO 常见物品上框得准、速度快；
- 但“桌面所有物品”仍做不到；Findy 自定义类别（湿巾/发夹/鼠标垫/胶水等）不会自动出现；
- 周五前**不替换** OWLv2；先用人工 GT 对比 YOLO vs OWLv2，再决定是否训练/换模型。

## 复跑

```powershell
.\.venv-yolo\Scripts\python.exe tools\yolo_pilot.py `
  --images .tmp_store\yolo_photos --out .tmp_store\yolo_out --model yolo26s.pt
```
