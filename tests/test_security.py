"""安全边界用例：路径穿越防护矩阵、仓库凭据不入库检查。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from videread.web.app import create_app

ROOT = Path(__file__).resolve().parents[1]

EVIL_IDS = [
    "..%2f..%2fsecret.txt",
    "%2e%2e%2f%2e%2e%2fsecret.txt",
    "..%5c..%5csecret.txt",
]


@pytest.fixture
def security_client(tmp_path: Path):
    out_root = tmp_path / "runs"
    out_root.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP SECRET", encoding="utf-8")
    with TestClient(create_app(out_root)) as client:
        yield client, secret


@pytest.mark.parametrize("evil", EVIL_IDS)
def test_run_scoped_routes_never_read_or_delete_outside_out_root(security_client, evil):
    client, secret = security_client
    requests_methods = [
        ("GET", f"/report/{evil}", None),
        ("GET", f"/api/runs/{evil}", None),
        ("GET", f"/api/runs/{evil}/markdown", None),
        ("GET", f"/api/runs/{evil}/pdf", None),
        ("GET", f"/api/runs/{evil}/png", None),
        ("GET", f"/api/runs/{evil}/cover", None),
        ("GET", f"/api/runs/{evil}/qa", None),
        ("POST", f"/api/runs/{evil}/favorite", None),
        ("DELETE", f"/api/runs/{evil}/favorite", None),
        ("POST", f"/api/runs/{evil}/title", {"title": "hacked"}),
        ("POST", f"/api/runs/{evil}/qa", {"question": "hi"}),
        ("DELETE", f"/api/runs/{evil}/qa/0", None),
        ("DELETE", f"/api/runs/{evil}", None),
    ]
    for method, path, payload in requests_methods:
        response = client.request(method, path, json=payload)
        assert response.status_code != 200, f"{method} {path} 不应成功"
        assert "TOP SECRET" not in response.text

    export = client.post("/api/runs/export", json={"run_ids": [evil], "format": "md"})
    assert export.status_code != 200
    assert export.status_code != 206
    assert secret.is_file()
    assert secret.read_text(encoding="utf-8") == "TOP SECRET"


def test_sensitive_local_files_are_git_ignored_and_untracked():
    sensitive = [
        ".env",
        ".llm-settings.json",
        "bilibili_cookies.txt",
        "www.bilibili.com_cookies.txt",
        ".bili_login_status.txt",
    ]
    tracked = subprocess.run(
        ["git", "ls-files", *sensitive],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if tracked.returncode != 0:
        pytest.skip("当前环境没有 git，跳过凭据未入库检查")
    assert tracked.stdout.strip() == "", f"敏感文件被 git 跟踪：{tracked.stdout}"

    for name in sensitive:
        ignored = subprocess.run(
            ["git", "check-ignore", "-q", name],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        assert ignored.returncode == 0, f"{name} 未被 .gitignore 忽略"


def test_cross_origin_post_is_rejected(tmp_path: Path):
    """无鉴权接口的跨站简单 POST 必须被 Origin 校验拦下。"""
    with TestClient(create_app(tmp_path)) as client:
        evil = client.post(
            "/api/jobs/deadbeef/cancel", headers={"Origin": "https://evil.example"}
        )
        assert evil.status_code == 403
        assert "Origin" in evil.text

        same = client.post(
            "/api/jobs/deadbeef/cancel", headers={"Origin": "http://testserver"}
        )
        assert same.status_code == 404  # 同源请求放行，路由本身查无此任务

        no_origin = client.post("/api/jobs/deadbeef/cancel")
        assert no_origin.status_code == 404  # CLI / 测试没有 Origin 头

        # file:// 页面 / 沙箱 iframe 的 Origin: null 不再豁免
        opaque = client.post(
            "/api/jobs/deadbeef/cancel", headers={"Origin": "null"}
        )
        assert opaque.status_code == 403
        file_origin = client.post(
            "/api/jobs/deadbeef/cancel", headers={"Origin": "file://"}
        )
        assert file_origin.status_code == 403
        # 同主机但不同 scheme（http 请求带 https Origin）也是跨源
        wrong_scheme = client.post(
            "/api/jobs/deadbeef/cancel", headers={"Origin": "https://testserver"}
        )
        assert wrong_scheme.status_code == 403
