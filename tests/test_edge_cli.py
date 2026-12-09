"""Edge CLI 参数解析测试（不执行任何采集）。"""
from __future__ import annotations

from findy.edge.__main__ import build_parser


def _parse(argv):
    return build_parser().parse_args(argv)


def test_config_before_subcommand():
    args = _parse(["--config", "a.yaml", "once"])
    assert args.command == "once"
    assert args.config == "a.yaml"


def test_config_after_subcommand():
    """运维脚本常见写法：python -m findy.edge once --config x.yaml"""
    args = _parse(["once", "--config", "b.yaml"])
    assert args.command == "once"
    assert args.config == "b.yaml"


def test_config_defaults_to_none():
    args = _parse(["status"])
    assert args.config is None


def test_probe_kind_default_and_override():
    assert _parse(["probe"]).kind == "mock"
    assert _parse(["probe", "--kind", "v4l2"]).kind == "v4l2"


def test_serve_options():
    args = _parse(["serve", "--interval", "1.5", "--status-interval", "10", "--verbose"])
    assert args.interval == 1.5
    assert args.status_interval == 10.0
    assert args.verbose is True