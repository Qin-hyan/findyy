# Drifting 3D Image Wall：参考分析与实现记录

## 1. 参考网站实际观察

参考：`https://motion-modules.com/kreativ-bilder-galerie/drift-wall/drift-wall.html`

该 Demo 由 **5 个纵向列**组成，所有列放在同一块倾斜的 3D 平面上：

- 平面整体做 `rotateX`、`rotateY`、`rotateZ`，使用 `perspective: 2400px`；
- 相邻列方向相反，速度有确定性差异（Findy 当前按用户要求改为全部向上，仅保留速度差异）；
- 每列内部是纵向 track，整列持续平移，循环填充；
- 鼠标在 wall 上移动时，平面 tilt 以阻尼方式跟随，产生视差；
- 悬停某列时，该列立即停住，其他列继续；单张图 `translateZ` 抬起；
- 图片默认降亮度/着色，激活时恢复；
- wall 通过 radial + linear mask 做边缘淡出。

参考 Demo 的文档参数：

```text
columns: 5
tileWidth: 250, tileHeight: 162, gap: 21
tilt: 31, turn: -33, roll: 14
perspective: 2400, depth: 0
parallax: 1.5
speed: 45, variance: 0.55
pauseOnHover: false（悬停列暂停由 runtime 实现）
```

## 2. 本次实现方案

没有引入 Three.js/GSAP，使用 **CSS 3D + requestAnimationFrame**：

- `drift-wall` 负责 `perspective: 2400px` 与边缘 mask；
- `drift-plane` 负责整体 3D transform；
- 每个 `drift-col` 是独立纵向 track；
- 每个 track 复制 3 份图片，`offset` 对 track 高度取模，形成无缝循环；
- 每列速度：

```text
base = speed * (1 + variance * pseudoRandom(col))
direction = +1（当前全部向上）
```

- 悬停列目标速度为 0，且当帧立即置 0；
- 平面 parallax 用指数阻尼，不做直接跟随；
- 点击/右键/长按由 tile 自身处理；右键菜单与改名弹窗保持独立。

## 3. Findy 参数

桌面 1440：

```text
columns: 4（>=1180px；平板 3；手机 2；<=360 可 1）
tileWidth: min(380, stageWidth / columns * 1.42)
tileHeight: tileWidth * 0.66
gap: max(12, stageWidth * 0.012)
copies: 3
tilt: 27deg, turn: -28deg, roll: 8deg
perspective: 2400px, depth: 0
parallax: 1.5（最大约 12°，指数阻尼）
speed: 42 px/s, variance: 0.55
scale: 1.18
```

与参考的差异：

- 参考 5 列/250×162；Findy 桌面优先 **4 列**，宽度随视口自适应；
- 参考默认把未激活图片压暗/着色；按 Findy 要求**默认保留原色**，未加载 tint/grayscale；
- 参考有 lightbox；Findy 保留自己的详情弹层与右键改名；
- 参考固定 stage 高度；Findy 使用全视口、无页面滚动。

## 4. 功能保留

- 底部磨砂搜索：鼠标进入视口下半 55% 浮现；搜索实时过滤并重建 3D 墙；
- 右键/长按：只提供“编辑物品名称”；PATCH 现有接口持久化；
- 所有 33 件真实物品图片，每列 3 份循环，共 99 个 tile；
- 单击仍可打开物品详情；
- `prefers-reduced-motion` 下停止 drift，但保留静态 3D 构图。

## 5. 未能完全复现的细节

- 参考的图片默认 dim/tint 未采用，因为用户要求默认保持真实照片颜色；
- 参考的 5 列固定 tile 尺寸未照搬，因为 Findy 要求 4 列自适应；
- 没有 lightbox，保留 Findy 现有详情；
- 未使用参考站点的自定义控制面板；参数固化为 Findy 的默认值。
