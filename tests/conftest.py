"""通用 fixture：临时数据目录、隔离 Settings（不依赖真实上游仓库）。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

# 确保 src 布局可导入（无需安装包）
_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from blogdistiller_mcp.config import Settings  # noqa: E402


@pytest.fixture
def settings(tmp_path) -> Settings:
    """完全隔离的临时配置：数据目录 / 输出目录均在 tmp_path 内。"""
    data_dir = tmp_path / "data"
    output_dir = tmp_path / "downloads"
    data_dir.mkdir()
    output_dir.mkdir()
    return Settings(
        repo_path=None,
        data_dir=data_dir,
        output_dir=output_dir,
        allowed_output_roots=[output_dir],
        allow_private_network=False,
    )