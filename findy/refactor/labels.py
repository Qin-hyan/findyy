"""本地检测类别的中文展示与白名单。

模型输出是英文闭集（key/usb_drive/mouse/headphones/card），
对用户展示统一用中文；数据库里 category 保留英文用于匹配，
display_name 用中文。
"""

from __future__ import annotations

LOCAL_CLASS_DISPLAY: dict[str, str] = {
    "key": "钥匙",
    "usb_drive": "U盘",
    "mouse": "鼠标",
    "headphones": "耳机",
    "card": "证件",
}

# 反向别名：中文输入也能归一化到英文类别
DISPLAY_TO_CLASS: dict[str, str] = {v: k for k, v in LOCAL_CLASS_DISPLAY.items()}
DISPLAY_TO_CLASS.update(
    {
        "车钥匙": "key",
        "宿舍钥匙": "key",
        "柜子钥匙": "key",
        "钥匙串": "key",
        "U 盘": "usb_drive",
        "优盘": "usb_drive",
        "无线鼠标": "mouse",
        "头戴式耳机": "headphones",
        "入耳式耳机": "headphones",
        "卡片": "card",
        "证件卡": "card",
    }
)


def is_supported(category: str | None) -> bool:
    """只信任本地模型 5 类；其它类别（旧云端遗留）一律不建物品。"""
    return str(category or "").strip() in LOCAL_CLASS_DISPLAY


def display_name_for(category: str) -> str:
    text = str(category or "").strip()
    return LOCAL_CLASS_DISPLAY.get(text, text)


def normalize_category(raw: str | None) -> str:
    """把中文/别名归一化到英文类别；无法识别时原样返回。"""
    text = str(raw or "").strip()
    if text in LOCAL_CLASS_DISPLAY:
        return text
    return DISPLAY_TO_CLASS.get(text, text)