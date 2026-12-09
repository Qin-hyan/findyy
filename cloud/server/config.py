"""云端服务配置。

所有配置通过环境变量注入，默认值面向"本机开发"且默认只监听
``127.0.0.1``（不对外暴露）。数据库路径默认在 ``cloud/data/cloud.sqlite``，
该文件被仓库根 ``.gitignore`` 的 ``*.sqlite`` 规则排除，不应提交。
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

#: 默认数据库位置：<repo>/cloud/data/cloud.sqlite（运行期自动创建目录）
DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "cloud.sqlite"

#: 默认监听地址：仅本机回环，禁止直接对公网开放
DEFAULT_HOST = "127.0.0.1"

#: 默认端口：刻意避开主服务 8765 与工作台 8766
DEFAULT_PORT = 8780


@dataclass(frozen=True)
class CloudSettings:
    """云端服务运行配置。

    Attributes:
        db_path: SQLite 文件路径。
        host: uvicorn 监听地址，默认 ``127.0.0.1``。
        port: uvicorn 监听端口，默认 ``8780``。
        provisioning_key: 设备注册所需预共享密钥；``None`` 表示关闭校验
            （仅限本机开发，生产必须设置）。
        token_pepper: 令牌哈希的附加盐值；为空表示只用 SHA-256(token)。
            更换该值会使所有已签发令牌失效。
        consent_policy_version: 授权记录写入的隐私政策版本号。
    """

    db_path: Path = DEFAULT_DB_PATH
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    provisioning_key: str | None = None
    token_pepper: str = ""
    consent_policy_version: str = "2026-11-16"

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "CloudSettings":
        """从环境变量构造配置。

        支持的环境变量：

        - ``CLOUD_DB_PATH``：SQLite 文件路径
        - ``CLOUD_HOST``：监听地址（默认 127.0.0.1）
        - ``CLOUD_PORT``：监听端口（默认 8780）
        - ``CLOUD_PROVISIONING_KEY``：设备注册预共享密钥
        - ``CLOUD_TOKEN_PEPPER``：令牌哈希盐值
        """
        env = os.environ if environ is None else environ
        raw_db = env.get("CLOUD_DB_PATH", "").strip()
        raw_port = env.get("CLOUD_PORT", "").strip()
        raw_key = env.get("CLOUD_PROVISIONING_KEY", "").strip()

        port = DEFAULT_PORT
        if raw_port:
            try:
                port = int(raw_port)
            except ValueError as exc:  # pragma: no cover - 配置错误直接失败
                raise ValueError(f"CLOUD_PORT 必须是整数，收到 {raw_port!r}") from exc

        return cls(
            db_path=Path(raw_db).expanduser().resolve() if raw_db else DEFAULT_DB_PATH,
            host=env.get("CLOUD_HOST", "").strip() or DEFAULT_HOST,
            port=port,
            provisioning_key=raw_key or None,
            token_pepper=env.get("CLOUD_TOKEN_PEPPER", ""),
        )
