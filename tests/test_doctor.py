"""doctor 子命令回归：机器可判定的安装体检（排错闭环）。

覆盖：
1. 引擎缺失：--json 输出合法 JSON，engine_loaded=false，退出码 1；
2. 最小上游就绪：engine_loaded=true，engine_modules=10，退出码 0；
3. suggested_mcp_config 结构正确（command 为字符串绝对路径或 null）；
4. doctor 不污染 stdio 主链路：普通 --help / 缺省启动行为不变。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC = PROJECT_ROOT / "src"


def _env(tmp_path: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["BLOGDISTILLER_DISABLE_WECHAT_CWD_GUARD"] = "1"
    env["BLOGDISTILLER_LOG_LEVEL"] = "ERROR"
    env["BLOGDISTILLER_DATA_DIR"] = str(tmp_path / "data")
    env["BLOGDISTILLER_OUTPUT_DIR"] = str(tmp_path / "out")
    return env


def _run_doctor(env: dict, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "blogdistiller_mcp", "doctor", *extra],
        capture_output=True,
        env=env,
        cwd=str(PROJECT_ROOT),
        timeout=120,
    )


def _make_minimal_upstream(root: Path) -> Path:
    """与 test_install_usability 同款最小可导入上游（缺 sohu_img_crypto）。"""
    app_dir = root / "backend" / "app"
    for pkg in (app_dir, app_dir / "cleaners", app_dir / "core", app_dir / "scrapers"):
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
    (app_dir / "config.py").write_text("OUTPUT_DIR = None\n", encoding="utf-8")
    (app_dir / "core" / "cache.py").write_text(
        "from pathlib import Path\nCACHE_DIR = Path('.')\nDB_PATH = None\n"
        "def init_db():\n    return None\n"
        "def get_cached_article(url):\n    return None\n",
        encoding="utf-8",
    )
    for name in ("zhihu_auth", "weibo_auth", "wechat_auth"):
        (app_dir / "core" / f"{name}.py").write_text(
            "DATA_DIR = None\nSESSION_FILE = None\n"
            "WEIBO_AUTH_FILE = None\nWECHAT_SESSION_FILE = None\n",
            encoding="utf-8",
        )
    (app_dir / "task_manager.py").write_text(
        "from pathlib import Path\nOUTPUT_DIR = None\n"
        "class _TM:\n    _snap_dir = Path('.')\n"
        "task_manager = _TM()\n",
        encoding="utf-8",
    )
    (app_dir / "models.py").write_text("class Article: ...\n", encoding="utf-8")
    (app_dir / "cleaners" / "html_cleaner.py").write_text(
        "def clean_html_content(*a, **k):\n    return '', '', []\n", encoding="utf-8"
    )
    (app_dir / "scrapers" / "custom_urls.py").write_text("", encoding="utf-8")
    return root


def test_doctor_json_engine_missing_exit_1(tmp_path):
    env = _env(tmp_path)
    env["BLOGDISTILLER_REPO_PATH"] = str(tmp_path / "nonexistent-repo")
    proc = _run_doctor(env, "--json")
    assert proc.returncode == 1, proc.stderr.decode("utf-8", errors="replace")[:400]
    report = json.loads(proc.stdout.decode("utf-8"))
    assert report["engine"]["engine_loaded"] is False
    assert report["engine"]["engine_modules"] == 0
    assert report["engine"]["engine_error"]
    assert report["next_steps"], "必须给出下一步修复建议"
    cfg = report["suggested_mcp_config"]
    if cfg is not None:
        entry = cfg["mcpServers"]["blogdistiller"]
        assert isinstance(entry["command"], str) and entry["args"] == []


def test_doctor_json_engine_ready_exit_0(tmp_path):
    upstream = _make_minimal_upstream(tmp_path / "upstream")
    env = _env(tmp_path)
    env["BLOGDISTILLER_REPO_PATH"] = str(upstream)
    proc = _run_doctor(env, "--json")
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")[:400]
    report = json.loads(proc.stdout.decode("utf-8"))
    assert report["engine"]["engine_loaded"] is True
    assert report["engine"]["engine_modules"] == 10
    assert report["engine"]["engine_error"] is None
    assert report["engine"]["repo_path"] == str(upstream)
    assert report["shell"]["version"]


def test_doctor_human_output_mentions_key_fields(tmp_path):
    env = _env(tmp_path)
    env["BLOGDISTILLER_REPO_PATH"] = str(tmp_path / "nonexistent-repo")
    proc = _run_doctor(env)
    assert proc.returncode == 1
    text = proc.stdout.decode("utf-8")
    for token in ("doctor", "引擎就绪", "engine_error", "下一步"):
        assert token in text, f"人类可读输出缺少 {token}"


def test_doctor_does_not_break_normal_cli(tmp_path):
    """doctor 拦截不影响常规 --help 与参数解析。"""
    proc = subprocess.run(
        [sys.executable, "-m", "blogdistiller_mcp", "--help"],
        capture_output=True,
        env=_env(tmp_path),
        cwd=str(PROJECT_ROOT),
        timeout=60,
    )
    assert proc.returncode == 0
    assert b"--transport" in proc.stdout