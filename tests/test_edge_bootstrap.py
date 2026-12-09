"""build_default_service 的装配测试（不打开真实相机）。

注意：build_default_service 内部使用局部 import（from ..config import load_config 等），
因此必须 patch 被导入模块上的符号，而不是 findy.edge.service 上的属性。
"""
from __future__ import annotations

import pytest


class _FakeDB:
    last = None

    def __init__(self, path):
        self.path = str(path)
        self.inited = False
        _FakeDB.last = self

    def init_schema(self):
        self.inited = True


class _FakeEngine:
    last = None

    def __init__(self, cfg, db):
        self.cfg = cfg
        self.db = db
        _FakeEngine.last = self


class _FakeSource:
    kind = "mock"

    def __init__(self, **kwargs):
        self.kwargs = kwargs


class _Cfg:
    db_path = "data/findy.sqlite"
    data_dir = "data"

    class app:
        tz = "Asia/Shanghai"

    class capture:
        source = "webcam"
        interval_seconds = 7.5

        class webcam:
            width = 1280
            height = 720


def test_build_default_service_initializes_schema(monkeypatch):
    """Edge 独立运行时必须自己建表，否则 ensure_camera 会因缺表失败。"""
    import findy.config as config_mod
    import findy.db as db_mod
    import findy.refactor.capture as capture_mod
    import findy.edge.sources as sources_mod
    import findy.edge.service as svc

    monkeypatch.setattr(config_mod, "load_config", lambda path=None: _Cfg())
    monkeypatch.setattr(db_mod, "Database", _FakeDB)
    monkeypatch.setattr(capture_mod, "V8CaptureEngine", _FakeEngine)
    # 工厂在 service 内是局部 import（from .sources import create_edge_source），
    # 因此 patch 源模块。
    monkeypatch.setattr(sources_mod, "create_edge_source", lambda kind, **kw: _FakeSource(**kw))

    service = svc.build_default_service("dummy.yaml")

    assert _FakeDB.last is not None and _FakeDB.last.inited is True, "init_schema 必须被调用"
    assert _FakeEngine.last is not None
    assert service.interval_seconds == pytest.approx(7.5)
    assert service.source.kwargs == {"width": 1280, "height": 720}


def test_edge_source_kind_mapping():
    from findy.edge.service import _edge_source_kind
    from findy.sources import SourceError

    class _C1:
        class capture:
            source = "picamera2"

    class _C2:
        class capture:
            source = "webcam"

    class _C3:
        class capture:
            source = "esp32_serial"

    assert _edge_source_kind(_C1()) == "picamera2"
    assert _edge_source_kind(_C2()) == "v4l2"
    with pytest.raises(SourceError):
        _edge_source_kind(_C3())