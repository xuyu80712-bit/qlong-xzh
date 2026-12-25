import os
import re

import pytest
from fastapi.testclient import TestClient

from src.services.api import _FRONTEND_DIST, app


def test_frontend_root_assets_and_spa_fallback():
    index = os.path.join(_FRONTEND_DIST, "index.html")
    if not os.path.isfile(index):
        pytest.skip("frontend dist not built")
    c = TestClient(app)
    r = c.get("/")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert 'id="root"' in r.text

    # SPA 前端路由回退到 index.html
    spa = c.get("/screening")
    assert spa.status_code == 200
    assert 'id="root"' in spa.text

    # 未注册的 /api 路径返回 404 JSON，不回退 HTML
    assert c.get("/api/does_not_exist").status_code == 404
    assert c.get("/api").status_code == 404

    # 构建产物中的 JS/CSS 可通过 /assets 加载
    m = re.search(r'src="(/assets/[^"]+)"', r.text)
    assert m, "index.html does not reference a built JS asset"
    asset = c.get(m.group(1))
    assert asset.status_code == 200
    assert len(asset.content) > 0


def test_start_ui_bat_windows_compatible():
    root = os.path.dirname(os.path.dirname(__file__))
    bat = os.path.join(root, "start_ui.bat")
    assert os.path.isfile(bat)
    raw = open(bat, "rb").read()
    assert all(b < 128 for b in raw), "bat must be pure ASCII to avoid Windows codepage mojibake"
    assert raw.count(b"\r\n") > 20, "bat must use CRLF line endings"
    assert b"--port %PORT%" in raw and b"set \"PORT=8002\"" in raw
