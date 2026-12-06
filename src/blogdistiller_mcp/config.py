"""强类型配置与环境变量解析（规格书第 3 节）。

铁律 8：严禁假设 CWD —— 所有目录一律基于环境变量 / HOME 的绝对路径解析。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ENV_PREFIX = "BLOGDISTILLER_"

#: 上游引擎的约定安装位置（跨平台）。一键安装时把仓库克隆到这里即可零配置运行。
DEFAULT_UPSTREAM_DIR = Path.home() / ".blogdistiller" / "upstream"

#: 作者本机早期使用的仓库位置；仅在确实存在时生效，不作为必需依赖。
#: 可用环境变量 BLOGDISTILLER_EXTRA_REPO_CANDIDATES（os.pathsep 分隔）追加自定义位置。
_LEGACY_REPO_CANDIDATES = (
    r"E:\Tools\Web\下载各个平台",
)

#: 探测时依次尝试的目录名（在 HOME 及其常用子目录下）
_UPSTREAM_DIR_NAMES = (
    "blogdistiller-upstream",
    "wechat-article-exporter",
    "blogdistiller",
)

_UPSTREAM_SEARCH_ROOTS = (
    Path.home(),
    Path.home() / "Documents",
    Path.home() / "Downloads",
    Path.home() / "repos",
    Path.home() / "code",
)


def _is_upstream_repo(path: Path | None) -> bool:
    """目录是否为可用的上游仓库根（需含 backend/app/models.py）。"""
    if path is None:
        return False
    try:
        return (path / "backend" / "app" / "models.py").is_file()
    except OSError:
        return False


def _repo_candidates() -> list[Path]:
    """按优先级产出候选路径：约定位置 > 用户自定义 > HOME 常见目录 > 作者本机历史路径。"""
    candidates: list[Path] = [DEFAULT_UPSTREAM_DIR]
    extra_raw = os.environ.get(ENV_PREFIX + "EXTRA_REPO_CANDIDATES", "").strip()
    for piece in extra_raw.split(os.pathsep):
        if piece.strip():
            candidates.append(Path(piece.strip()).expanduser())
    for root in _UPSTREAM_SEARCH_ROOTS:
        for name in _UPSTREAM_DIR_NAMES:
            candidates.append(root / name)
    for legacy in _LEGACY_REPO_CANDIDATES:
        candidates.append(Path(legacy))
    # 去重但保持顺序
    seen: set[str] = set()
    unique: list[Path] = []
    for item in candidates:
        key = str(item)
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


def _env_path(name: str) -> Path | None:
    raw = os.environ.get(ENV_PREFIX + name, "").strip()
    if not raw:
        return None
    return Path(raw).expanduser().resolve()


def _env_int(name: str, default: int, lo: int | None = None, hi: int | None = None) -> int:
    raw = os.environ.get(ENV_PREFIX + name, "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        value = default
    if lo is not None:
        value = max(lo, value)
    if hi is not None:
        value = min(hi, value)
    return value


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(ENV_PREFIX + name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _writable_dir(path: Path) -> bool:
    """目录存在（或可创建）且可写。"""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".bd_write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def detect_repo_path() -> Path | None:
    """探测上游仓库根目录（需包含 backend/app/models.py）。"""
    env = _env_path("REPO_PATH")
    if env is not None:
        return env if (env / "backend" / "app" / "models.py").is_file() else env
    # 若 app 包已可直接导入（例如上游已把 backend 加入 sys.path），无需仓库路径
    try:
        import importlib.util

        if importlib.util.find_spec("app") is not None:
            return None
    except (ImportError, ValueError):
        pass
    for cand in _repo_candidates():
        if _is_upstream_repo(cand):
            return cand
    return None


@dataclass
class Settings:
    """集中配置。构造时即完成所有目录的绝对化与可写性回退。"""

    repo_path: Path | None = None
    data_dir: Path = field(default_factory=lambda: Path.home() / ".blogdistiller" / "data")
    output_dir: Path = field(default_factory=lambda: Path.home() / "Downloads" / "BlogDistiller-MCP")
    allowed_output_roots: list[Path] = field(default_factory=list)
    max_concurrency: int = 3
    max_export_jobs: int = 2
    default_max_chars: int = 30000
    batch_total_char_budget: int = 60000
    catalog_ttl_seconds: int = 1800
    allow_private_network: bool = False
    log_level: str = "INFO"
    #: 4.4 节微信相对路径兜底守卫开关（默认开启）
    wechat_cwd_guard: bool = True
    #: 未显式设置 BLOGDISTILLER_ALLOWED_OUTPUT_ROOTS 时，允许用户确认的任意非系统目录作为保存位置
    allow_user_chosen_output_dir: bool = False

    @classmethod
    def from_env(cls) -> "Settings":
        repo_path = detect_repo_path()

        # data_dir：显式指定 > 可写的 <REPO>/data > ~/.blogdistiller/data
        data_dir = _env_path("DATA_DIR")
        if data_dir is None:
            candidate = (repo_path / "data") if repo_path else None
            if candidate is not None and _writable_dir(candidate):
                data_dir = candidate
            else:
                data_dir = Path.home() / ".blogdistiller" / "data"
        if not _writable_dir(data_dir):
            data_dir = Path.home() / ".blogdistiller" / "data"
            _writable_dir(data_dir)

        # output_dir：显式指定 > ~/Downloads/BlogDistiller-MCP > ~/.blogdistiller/downloads
        output_dir = _env_path("OUTPUT_DIR")
        if output_dir is None:
            output_dir = Path.home() / "Downloads" / "BlogDistiller-MCP"
        if not _writable_dir(output_dir):
            output_dir = Path.home() / ".blogdistiller" / "downloads"
            _writable_dir(output_dir)

        roots_raw = os.environ.get(ENV_PREFIX + "ALLOWED_OUTPUT_ROOTS", "").strip()
        if roots_raw:
            allowed = [
                Path(p.strip()).expanduser().resolve()
                for p in roots_raw.split(os.pathsep)
                if p.strip()
            ]
        else:
            allowed = [output_dir, (Path.home() / "Downloads").resolve()]
        # 始终保证默认输出目录在白名单内
        if output_dir not in allowed:
            allowed.insert(0, output_dir)

        log_level = os.environ.get(ENV_PREFIX + "LOG_LEVEL", "INFO").strip().upper()
        if log_level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
            log_level = "INFO"

        return cls(
            repo_path=repo_path,
            data_dir=data_dir,
            output_dir=output_dir,
            allowed_output_roots=allowed,
            max_concurrency=_env_int("MAX_CONCURRENCY", 3, 1, 8),
            max_export_jobs=_env_int("MAX_EXPORT_JOBS", 2, 1, 4),
            default_max_chars=_env_int("DEFAULT_MAX_CHARS", 30000, 500, 100000),
            batch_total_char_budget=_env_int("BATCH_TOTAL_CHAR_BUDGET", 60000, 2000, 80000),
            catalog_ttl_seconds=_env_int("CATALOG_TTL_SECONDS", 1800, 60, 86400),
            allow_private_network=_env_bool("ALLOW_PRIVATE_NETWORK", False),
            log_level=log_level,
            wechat_cwd_guard=not _env_bool("DISABLE_WECHAT_CWD_GUARD", False),
            allow_user_chosen_output_dir=not bool(roots_raw),
        )