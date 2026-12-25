"""真实进程与发布包冒烟用例：入口脚本可执行、Web 子进程可服务、wheel 自包含。

与 `tests/e2e`（浏览器）不同，这里只验证「真的起进程 / 真的装包」也能通，
不依赖浏览器，属于默认离线套件。
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import sysconfig
import time
import zipfile
from http.client import HTTPConnection
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


def _env_with_src() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(SRC) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    env["PYTHONIOENCODING"] = "utf-8"
    env["LLM_API_KEY"] = "test-llm-key"
    env["DASHSCOPE_API_KEY"] = "test-dashscope-key"
    return env


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _http_get(port: int, path: str) -> tuple[int, dict[str, str], str]:
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        body = resp.read().decode("utf-8", errors="replace")
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, body
    finally:
        conn.close()


def test_console_scripts_respond_to_help():
    # venv 中脚本与 python 同级（Windows Scripts / POSIX bin）；系统级 Python
    # （如 GitHub Actions windows runner）则装在 sysconfig 的 scripts 目录下。
    scripts_dir = Path(sysconfig.get_path("scripts"))
    exe_dir = Path(sys.executable).parent
    folders = list(dict.fromkeys((scripts_dir, exe_dir, exe_dir / "Scripts")))
    expected = {"videread": "--mode", "videread-web": "--port"}
    for name, flag in expected.items():
        exe = next(
            (
                p
                for folder in folders
                for p in (folder / f"{name}.exe", folder / name)
                if p.is_file()
            ),
            None,
        )
        assert exe is not None, f"未找到控制台脚本 {name}（需要先 pip install -e .）"
        result = subprocess.run(
            [str(exe), "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            env=_env_with_src(),
        )
        assert result.returncode == 0, result.stderr
        assert flag in result.stdout


def test_web_process_serves_pages_and_api(tmp_path: Path):
    port = _free_port()
    out_root = tmp_path / "runs"
    log_path = tmp_path / "web.log"
    cmd = [
        sys.executable,
        "-m",
        "videread.web",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--out",
        str(out_root),
    ]
    with log_path.open("wb") as log_file:
        proc = subprocess.Popen(
            cmd, cwd=ROOT, env=_env_with_src(), stdout=log_file, stderr=subprocess.STDOUT
        )
    try:
        deadline = time.monotonic() + 30
        ready = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                log = log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
                raise AssertionError(f"videread.web 提前退出（退出码 {proc.returncode}）：\n{log}")
            try:
                status, _headers, _body = _http_get(port, "/api/runs")
                if status == 200:
                    ready = True
                    break
            except OSError:
                time.sleep(0.1)
        assert ready, "videread.web 未在 30s 内就绪"

        status, headers, _body = _http_get(port, "/")
        assert status == 302
        assert headers.get("location") == "/editorial"

        status, _headers, body = _http_get(port, "/editorial")
        assert status == 200
        assert "VIDEREAD" in body
        assert "editorial/js/index.js" in body

        status, _headers, body = _http_get(port, "/read/unknown")
        assert status == 200
        assert "reader-page" in body

        status, _headers, body = _http_get(port, "/static/editorial/js/reader.js")
        assert status == 200
        assert "injectTsJumps" in body

        status, _headers, body = _http_get(port, "/api/runs")
        assert status == 200
        assert json.loads(body)["runs"] == []
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)


def test_wheel_bundles_templates_static_and_entry_points(tmp_path: Path):
    dist = tmp_path / "dist"
    dist.mkdir()
    build = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "--no-deps",
            "--no-build-isolation",
            "--wheel-dir",
            str(dist),
            str(ROOT),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        env=_env_with_src(),
    )
    assert build.returncode == 0, (build.stdout + build.stderr)[-3000:]
    wheels = list(dist.glob("videread-*.whl"))
    assert len(wheels) == 1
    wheel = wheels[0]

    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
        for rel in (
            "videread/templates/report.html",
            "videread/templates/outline-report.html",
            "videread/templates/brief-report.html",
            "videread/web/static/editorial/index.html",
            "videread/web/static/editorial/reader.html",
            "videread/web/static/editorial/js/reader.js",
        ):
            assert rel in names, f"wheel 缺少 {rel}"
        entry_points = archive.read(
            next(name for name in names if name.endswith("entry_points.txt"))
        ).decode("utf-8")
        assert "videread = videread.cli:main" in entry_points
        assert "videread-web = videread.web:main" in entry_points

    site = tmp_path / "site"
    install = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--no-deps",
            "--no-index",
            "--quiet",
            "--target",
            str(site),
            str(wheel),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )
    assert install.returncode == 0, install.stderr[-2000:]

    env = os.environ.copy()
    env["PYTHONPATH"] = str(site)
    env["PYTHONIOENCODING"] = "utf-8"
    probe = (
        "import json, videread\n"
        "from pathlib import Path\n"
        "from videread.render import template_for\n"
        "pkg = Path(videread.__file__).resolve().parent\n"
        "print(json.dumps({"
        "'pkg': str(pkg), "
        "'standard': template_for('standard').is_file(), "
        "'outline': template_for('outline').is_file(), "
        "'static': (pkg / 'web' / 'static' / 'editorial' / 'index.html').is_file()"
        "}))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    info = json.loads(result.stdout.strip().splitlines()[-1])
    assert Path(info["pkg"]).resolve().is_relative_to(site.resolve())
    assert info["standard"] and info["outline"] and info["static"]
