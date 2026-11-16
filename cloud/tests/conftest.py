"""pytest 共享 fixture：临时数据库 + TestClient，完全离线。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from cloud.server.app import create_app  # noqa: E402
from cloud.server.config import CloudSettings  # noqa: E402

#: 测试用预共享注册密钥
TEST_PROVISIONING_KEY = "test-provisioning-key"


@pytest.fixture
def settings(tmp_path: Path) -> CloudSettings:
    """每个测试一个独立临时 SQLite，互不干扰。"""
    return CloudSettings(
        db_path=tmp_path / "cloud.sqlite",
        host="127.0.0.1",
        port=0,
        provisioning_key=TEST_PROVISIONING_KEY,
        token_pepper="test-pepper",
    )


@pytest.fixture
def client(settings: CloudSettings) -> TestClient:
    """构造指向临时数据库的 TestClient。"""
    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client
