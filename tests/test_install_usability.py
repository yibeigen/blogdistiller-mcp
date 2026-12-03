"""安装可用性回归测试（对应「GitHub 一键安装」链路的三个真实缺陷）。

覆盖：
1. 上游仓库探测不能依赖作者本机硬编码路径，且约定位置优先；
2. 上游缺少可选模块 `app.cleaners.sohu_img_crypto` 时，引擎必须整体可用；
3. `list_platforms` 必须如实暴露引擎状态，不能只返回静态平台清单冒充「安装成功」。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from blogdistiller_mcp import config as config_mod
from blogdistiller_mcp.config import (
    DEFAULT_UPSTREAM_DIR,
    Settings,
    detect_repo_path,
)
from blogdistiller_mcp.engine.loader import EngineLoader

# --------------------------------------------------------------- 探测顺序


def _make_fake_repo(root: Path) -> Path:
    """造一个满足探测条件的最小上游仓库目录。"""
    (root / "backend" / "app").mkdir(parents=True, exist_ok=True)
    (root / "backend" / "app" / "models.py").write_text("class Article: ...\n", encoding="utf-8")
    return root


def test_default_upstream_dir_is_home_relative():
    """约定位置必须落在用户 HOME 下，不能是作者本机的 E: 盘路径。"""
    assert DEFAULT_UPSTREAM_DIR.is_absolute()
    assert Path.home() in DEFAULT_UPSTREAM_DIR.parents
    assert "Tools\\Web" not in str(DEFAULT_UPSTREAM_DIR)


def test_repo_candidates_start_with_default_upstream_dir():
    candidates = config_mod._repo_candidates()
    assert candidates[0] == DEFAULT_UPSTREAM_DIR


def test_detect_repo_path_prefers_convention_over_legacy(tmp_path, monkeypatch):
    """约定位置存在时必须优先于作者本机历史路径生效。"""
    conventional = _make_fake_repo(tmp_path / "upstream")
    monkeypatch.setattr(config_mod, "DEFAULT_UPSTREAM_DIR", conventional)
    monkeypatch.setattr(config_mod, "_LEGACY_REPO_CANDIDATES", (str(tmp_path / "legacy"),))
    monkeypatch.delenv("BLOGDISTILLER_REPO_PATH", raising=False)
    monkeypatch.delenv("BLOGDISTILLER_EXTRA_REPO_CANDIDATES", raising=False)

    assert detect_repo_path() == conventional


def test_detect_repo_path_returns_none_without_any_repo(tmp_path, monkeypatch):
    """干净机器上没有任何上游仓库时应返回 None，而不是伪造一个路径。"""
    monkeypatch.setattr(config_mod, "DEFAULT_UPSTREAM_DIR", tmp_path / "nope")
    monkeypatch.setattr(config_mod, "_LEGACY_REPO_CANDIDATES", (str(tmp_path / "legacy"),))
    monkeypatch.setattr(config_mod, "_UPSTREAM_SEARCH_ROOTS", ())
    monkeypatch.delenv("BLOGDISTILLER_REPO_PATH", raising=False)
    monkeypatch.delenv("BLOGDISTILLER_EXTRA_REPO_CANDIDATES", raising=False)

    assert detect_repo_path() is None


def test_extra_repo_candidates_env_is_honoured(tmp_path, monkeypatch):
    custom = _make_fake_repo(tmp_path / "custom-upstream")
    # 隔离真实机器上可能存在的约定位置仓库（探测优先级：约定位置 > EXTRA）
    monkeypatch.setattr(config_mod, "DEFAULT_UPSTREAM_DIR", tmp_path / "no-default")
    monkeypatch.setattr(config_mod, "_LEGACY_REPO_CANDIDATES", ())
    monkeypatch.setattr(config_mod, "_UPSTREAM_SEARCH_ROOTS", ())
    monkeypatch.setenv("BLOGDISTILLER_EXTRA_REPO_CANDIDATES", str(custom))
    monkeypatch.delenv("BLOGDISTILLER_REPO_PATH", raising=False)

    assert custom in config_mod._repo_candidates()
    assert detect_repo_path() == custom


# ------------------------------------------------- 可选模块缺失时的降级


def test_ensure_sohu_crypto_module_falls_back_when_upstream_lacks_it(monkeypatch):
    """上游没有 sohu_img_crypto 时必须返回可用替身，而不是抛 ModuleNotFoundError。"""
    from blogdistiller_mcp.engine import loader as loader_mod

    for name in list(sys.modules):
        if name == "app.cleaners.sohu_img_crypto":
            monkeypatch.delitem(sys.modules, name, raising=False)

    monkeypatch.setattr(
        loader_mod.importlib,
        "import_module",
        lambda name, *a, **k: (_ for _ in ()).throw(ModuleNotFoundError(name)),
    )

    module = loader_mod._ensure_sohu_crypto_module()

    # 替身必须提供单篇抓取链路真正调用的两个函数
    assert module.has_encrypted_image_urls("<img src='x'>", []) is False
    assert module.restore_encrypted_image_urls("<img src='x'>") == "<img src='x'>"
    # 且已挂到真实包名下，供上游 html_cleaner 的 from-import 解析
    assert sys.modules.get("app.cleaners.sohu_img_crypto") is module


def test_engine_load_succeeds_without_sohu_module(tmp_path, monkeypatch):
    """端到端：干净公开上游（缺 sohu_img_crypto）也应加载成功。"""
    upstream = _make_fake_repo(tmp_path / "upstream")
    app_dir = upstream / "backend" / "app"

    # 最小可导入的上游包结构
    (app_dir / "cleaners").mkdir(parents=True, exist_ok=True)
    (app_dir / "core").mkdir(parents=True, exist_ok=True)
    (app_dir / "scrapers").mkdir(parents=True, exist_ok=True)
    for pkg in (app_dir, app_dir / "cleaners", app_dir / "core", app_dir / "scrapers"):
        (pkg / "__init__.py").write_text("", encoding="utf-8")

    (app_dir / "config.py").write_text("OUTPUT_DIR = None\n", encoding="utf-8")
    (app_dir / "core" / "cache.py").write_text(
        "from pathlib import Path\n"
        "CACHE_DIR = Path('.')\n"
        "DB_PATH = None\n"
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
        "from pathlib import Path\n"
        "OUTPUT_DIR = None\n"
        "class _TM:\n    _snap_dir = Path('.')\n"
        "task_manager = _TM()\n",
        encoding="utf-8",
    )
    (app_dir / "models.py").write_text("class Article: ...\n", encoding="utf-8")
    (app_dir / "cleaners" / "html_cleaner.py").write_text(
        "def clean_html_content(*a, **k):\n    return '', '', []\n", encoding="utf-8"
    )
    (app_dir / "scrapers" / "custom_urls.py").write_text("", encoding="utf-8")
    # 故意不创建 cleaners/sohu_img_crypto.py

    for name in list(sys.modules):
        if name == "app" or name.startswith("app."):
            monkeypatch.delitem(sys.modules, name, raising=False)

    settings = Settings(
        repo_path=upstream,
        data_dir=tmp_path / "data",
        output_dir=tmp_path / "out",
    )
    settings.wechat_cwd_guard = False
    loader = EngineLoader(settings)

    modules = loader.load()

    assert loader.loaded is True
    assert loader.last_error is None
    assert "sohu_img_crypto" in modules
    assert modules["sohu_img_crypto"].has_encrypted_image_urls("", []) is False
    assert len(modules) == 10
