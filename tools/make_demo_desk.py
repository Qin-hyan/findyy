"""生成一张"合成的桌面"示意图，供 README 演示数据使用。

不使用任何真实照片：全部用几何图形绘制，避免把用户桌面照片带进公开仓库。
"""

from __future__ import annotations

import math
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "demo" / "desk.png"

W, H = 1600, 1000


def rounded(draw, box, radius, fill, outline=None, width=2):
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


def main() -> int:
    random.seed(7)
    image = Image.new("RGB", (W, H), (214, 190, 150))
    draw = ImageDraw.Draw(image)

    # 木纹
    for y in range(0, H, 26):
        shade = (206, 182, 142) if (y // 26) % 2 == 0 else (214, 190, 150)
        draw.rectangle([0, y, W, y + 25], fill=shade)
    for _ in range(120):
        x = random.randint(0, W)
        y = random.randint(0, H)
        draw.line([x, y, x + random.randint(20, 120), y], fill=(198, 172, 132), width=1)

    # 右侧台面阴影
    draw.polygon([(900, 0), (W, 0), (W, H), (760, H)], fill=(210, 186, 146))
    draw.rectangle([0, 760, W, H], fill=(196, 168, 126))

    # 笔记本电脑（中央偏右）
    rounded(draw, (760, 250, 1310, 690), 18, (38, 40, 46))
    draw.rectangle([782, 272, 1288, 640], fill=(24, 26, 30))
    # 屏幕内容
    draw.rectangle([810, 300, 1260, 612], fill=(232, 236, 240))
    for i in range(6):
        y = 330 + i * 42
        draw.rectangle([840, y, 1180 - i * 30, y + 18], fill=(198, 206, 214))
    draw.rectangle([760, 690, 1310, 720], fill=(58, 60, 68))

    # 键盘（右上）
    rounded(draw, (980, 90, 1420, 240), 12, (238, 238, 234), outline=(200, 200, 195))
    for row in range(4):
        for col in range(14):
            x = 996 + col * 30
            y = 104 + row * 30
            draw.rounded_rectangle([x, y, x + 24, y + 22], radius=4, fill=(250, 250, 248),
                                   outline=(214, 214, 208))

    # 鼠标（键盘左侧）
    rounded(draw, (880, 110, 950, 200), 32, (246, 246, 244), outline=(206, 206, 200))
    draw.line([915, 120, 915, 150], fill=(190, 190, 186), width=3)

    # 耳机盒（右上角）
    rounded(draw, (1450, 70, 1550, 170), 26, (250, 250, 250), outline=(210, 210, 205))
    draw.arc([1466, 96, 1534, 150], start=200, end=340, fill=(200, 200, 196), width=4)

    # 纸盒（左侧）
    rounded(draw, (300, 330, 470, 480), 6, (198, 160, 110), outline=(150, 118, 76))
    draw.rectangle([300, 330, 470, 360], fill=(214, 178, 128))
    draw.line([300, 405, 470, 405], fill=(150, 118, 76), width=3)
    draw.line([385, 330, 385, 480], fill=(150, 118, 76), width=3)

    # 毛绒玩具（左下）
    draw.ellipse([430, 560, 610, 720], fill=(236, 196, 118))
    draw.ellipse([452, 520, 520, 590], fill=(232, 190, 112))
    draw.ellipse([520, 520, 588, 590], fill=(232, 190, 112))
    draw.ellipse([482, 620, 508, 646], fill=(70, 54, 38))
    draw.ellipse([536, 620, 562, 646], fill=(70, 54, 38))

    # 数据线（卷曲）
    pts = []
    for i in range(60):
        t = i / 59
        pts.append((200 + 120 * t + 26 * math.sin(t * 10), 700 + 30 * math.cos(t * 12)))
    draw.line(pts, fill=(52, 52, 56), width=8)

    # 饮料瓶（左上）
    rounded(draw, (110, 330, 190, 520), 22, (176, 214, 208), outline=(140, 180, 174))
    draw.rectangle([130, 300, 170, 340], fill=(150, 190, 184))
    draw.rectangle([110, 400, 190, 460], fill=(236, 236, 232))

    # 纸张（左上）
    draw.polygon([(120, 120), (330, 96), (352, 250), (142, 274)], fill=(246, 244, 238),
                 outline=(210, 206, 196))

    # 轻微模糊 + 暗角，像摄像头画面
    image = image.filter(ImageFilter.GaussianBlur(0.6))
    vignette = Image.new("L", (W, H), 0)
    vd = ImageDraw.Draw(vignette)
    vd.ellipse([-220, -220, W + 220, H + 220], fill=255)
    vignette = vignette.filter(ImageFilter.GaussianBlur(160))
    dark = Image.new("RGB", (W, H), (30, 24, 16))
    image = Image.composite(image, dark, vignette)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    image.save(OUT, quality=92)
    print("saved", OUT, image.size)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())