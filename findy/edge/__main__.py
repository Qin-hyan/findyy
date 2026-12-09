"""独立运行入口：``python -m findy.edge <command>``（R1 代码侧准备）.

设计目的：让 Pi 上的采集服务**不依赖 FastAPI、不依赖 Windows 桌面端**即可运行。

    python -m findy.edge probe  --kind picamera2        # 只探测相机
    python -m findy.edge status --config config/findy.yaml
    python -m findy.edge once   --config config/findy.yaml
    python -m findy.edge serve  --config config/findy.yaml --interval 1.0

生产部署建议由 systemd 托管 ``serve``（WorkingDirectory=/opt/findy）。
本入口不做任何自动迁移：数据库结构升级必须显式执行
``python -m findy.edge.migrations --apply`` 并由用户确认。
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import time

from .service import build_default_service
from .sources import create_edge_source


def _print(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def cmd_probe(args) -> int:
    try:
        source = create_edge_source(args.kind)
        info = source.probe()
    except Exception as exc:  # noqa: BLE001 - CLI 需要把错误原样报出
        _print({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return 1
    finally:
        try:
            source.close()  # type: ignore[possibly-undefined]
        except Exception:
            pass
    _print({"ok": True, "camera": info.to_dict()})
    return 0


def cmd_status(args) -> int:
    service = build_default_service(args.config)
    _print({"ok": True, "status": service.status()})
    return 0


def cmd_once(args) -> int:
    service = build_default_service(args.config)
    result = service.capture_once()
    _print({"ok": result.ok, "result": result.to_dict(), "status": service.status()})
    return 0 if result.ok else 1


def cmd_serve(args) -> int:
    service = build_default_service(args.config)
    if args.interval:
        service.interval_seconds = float(args.interval)
    started = service.start()
    _print({"ok": True, "started": started})

    stopping = {"flag": False}

    def _handle(signum, _frame):  # pragma: no cover - signal path
        stopping["flag"] = True
        print(f"[findy-edge] signal {signum}: stopping", file=sys.stderr)

    signal.signal(signal.SIGINT, _handle)
    signal.signal(signal.SIGTERM, _handle)

    try:
        while not stopping["flag"]:
            time.sleep(max(1.0, float(args.status_interval)))
            if args.verbose:
                _print(service.status())
    finally:
        service.stop()
    _print({"ok": True, "stopped": True, "status": service.status()})
    return 0


def build_parser() -> argparse.ArgumentParser:
    """构造 CLI 解析器。

    ``--config`` 同时注册在主命令与子命令上（子命令用 SUPPRESS 以免覆盖全局值），
    这样 ``-m findy.edge once --config X`` 与 ``-m findy.edge --config X once``
    两种写法都成立——运维脚本里两种都很常见。
    """
    parser = argparse.ArgumentParser(prog="python -m findy.edge", description="Findy Edge Core (Pi 5)")
    parser.add_argument("--config", default=None, help="配置文件路径（默认 config/findy.yaml）")
    sub = parser.add_subparsers(dest="command", required=True)

    def _with_config(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
        p.add_argument(
            "--config",
            default=argparse.SUPPRESS,
            help="同全局 --config（可放在子命令之后）",
        )
        return p

    p = _with_config(sub.add_parser("probe", help="探测相机（不写库）"))
    p.add_argument("--kind", default="mock", help="picamera2 | v4l2 | mock")
    p.set_defaults(func=cmd_probe)

    p = _with_config(sub.add_parser("status", help="打印采集服务配置状态（不启动）"))
    p.set_defaults(func=cmd_status)

    p = _with_config(sub.add_parser("once", help="采集一帧并交给 v8 链路"))
    p.set_defaults(func=cmd_once)

    p = _with_config(sub.add_parser("serve", help="常驻采集（systemd 托管）"))
    p.add_argument("--interval", type=float, default=0.0, help="覆盖采集间隔（秒）")
    p.add_argument("--status-interval", type=float, default=30.0)
    p.add_argument("--verbose", action="store_true")
    p.set_defaults(func=cmd_serve)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())