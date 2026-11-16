"""命令行入口：``python -m cloud.server`` 启动云端服务。

默认只监听 ``127.0.0.1:8780``。访问日志关闭，避免任何请求头/令牌
被写入日志文件。
"""

from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn

from .app import create_app
from .config import CloudSettings


def main(argv: list[str] | None = None) -> int:
    """解析参数并启动 uvicorn 服务。"""
    settings = CloudSettings.from_env()
    parser = argparse.ArgumentParser(prog="python -m cloud.server", description="Findy 云端服务（MVP）")
    parser.add_argument("--host", default=settings.host, help=f"监听地址（默认 {settings.host}）")
    parser.add_argument("--port", type=int, default=settings.port, help=f"监听端口（默认 {settings.port}）")
    parser.add_argument(
        "--db",
        default=str(settings.db_path),
        help=f"SQLite 路径（默认 {settings.db_path}）",
    )
    parser.add_argument("--log-level", default="info", help="uvicorn 日志级别")
    args = parser.parse_args(argv)

    resolved = CloudSettings(
        db_path=Path(args.db).expanduser().resolve(),
        host=args.host,
        port=args.port,
        provisioning_key=settings.provisioning_key,
        token_pepper=settings.token_pepper,
        consent_policy_version=settings.consent_policy_version,
    )
    app = create_app(resolved)
    print(f"Findy Cloud 启动：http://{resolved.host}:{resolved.port}/api/v1/health", flush=True)
    uvicorn.run(
        app,
        host=resolved.host,
        port=resolved.port,
        log_level=args.log_level,
        access_log=False,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
