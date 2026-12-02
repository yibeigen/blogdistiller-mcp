"""blogdistiller-mcp doctor：一条命令输出机器可判定的安装状态。

面向 Agent 排错（规格书排错闭环）：不启动 MCP server，只体检并输出
- 外壳版本 / 解释器 / 当前用户（定位多账户安装可见性问题）
- uv 可执行文件、uv tool dir、blogdistiller-mcp 是否在 uv tool list 中
- 上游引擎真实加载结果（engine_loaded / engine_error）
- 可直接粘贴的 exe 绝对路径 mcp.json 兜底配置

--json 输出结构化结果供 Agent 判定；退出码：0=引擎就绪，1=引擎未就绪，
2=连外壳配置都异常。stdout 仅承载报告本身（非 stdio 模式，无协议约束）。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .logging_setup import configure_stderr_logging


def _uv_tool_info(uv_exe: str | None) -> dict:
    """探测 uv 工具目录与已安装工具清单；uv 不可用时如实标注。"""
    info: dict = {
        "uv_executable": uv_exe,
        "uv_version": None,
        "uv_tool_dir": None,
        "installed_in_uv_tools": False,
        "uv_probe_error": None,
    }
    if uv_exe is None:
        info["uv_probe_error"] = "PATH 中未找到 uv（不影响 exe 绝对路径方式启动）"
        return info
    env = dict(os.environ)
    env.setdefault("PYTHONUTF8", "1")
    try:
        ver = subprocess.run(
            [uv_exe, "--version"], capture_output=True, timeout=30, env=env
        )
        info["uv_version"] = ver.stdout.decode("utf-8", errors="replace").strip() or None
        td = subprocess.run(
            [uv_exe, "tool", "dir"], capture_output=True, timeout=30, env=env
        )
        info["uv_tool_dir"] = td.stdout.decode("utf-8", errors="replace").strip() or None
        tl = subprocess.run(
            [uv_exe, "tool", "list"], capture_output=True, timeout=60, env=env
        )
        listing = tl.stdout.decode("utf-8", errors="replace")
        info["installed_in_uv_tools"] = any(
            line.split(" ")[0] == "blogdistiller-mcp" for line in listing.splitlines()
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        info["uv_probe_error"] = str(exc)
    return info


def _exe_candidates() -> list[Path]:
    """按可信度排列 blogdistiller-mcp 可执行文件候选。"""
    cands: list[Path] = []
    # 1) 与当前解释器同环境的入口（uv tool 环境 / venv 内运行时最准）
    scripts_dir = Path(sys.executable).parent
    for name in ("blogdistiller-mcp.exe", "blogdistiller-mcp"):
        p = scripts_dir / name
        if p.is_file():
            cands.append(p)
    # 2) uv tool 默认 bin 目录
    home = Path.home()
    for name in ("blogdistiller-mcp.exe", "blogdistiller-mcp"):
        p = home / ".local" / "bin" / name
        if p.is_file():
            cands.append(p)
    # 3) PATH 上的命令
    found = shutil.which("blogdistiller-mcp")
    if found:
        cands.append(Path(found))
    # 去重保序
    seen: set[str] = set()
    unique: list[Path] = []
    for c in cands:
        key = str(c).lower() if os.name == "nt" else str(c)
        if key not in seen:
            seen.add(key)
            unique.append(c)
    return unique


def collect_report() -> dict:
    """体检并返回结构化报告（引擎加载在子进程语义下仅执行一次）。"""
    from . import __version__
    from .config import Settings
    from .engine.loader import EngineLoader

    settings = Settings.from_env()
    loader = EngineLoader(settings)
    engine_error: str | None = None
    try:
        loader.load()
    except Exception as exc:  # noqa: BLE001 - doctor 必须吞掉并如实报告
        engine_error = str(exc)

    exe_cands = _exe_candidates()
    recommended_exe = str(exe_cands[0]) if exe_cands else None
    uv_exe = shutil.which("uv")
    report = {
        "shell": {
            "name": "blogdistiller-mcp",
            "version": __version__,
            "python": sys.version.split()[0],
            "executable": sys.executable,
            "user": os.environ.get("USERNAME") or os.environ.get("USER") or "unknown",
            "home": str(Path.home()),
            "exe_candidates": [str(p) for p in exe_cands],
            "recommended_exe": recommended_exe,
        },
        "uv": _uv_tool_info(uv_exe),
        "engine": {
            "engine_loaded": loader.loaded,
            "engine_modules": len(loader.modules),
            "repo_path": str(settings.repo_path) if settings.repo_path else "",
            "engine_error": engine_error,
            "data_dir": str(settings.data_dir),
            "output_dir": str(settings.output_dir),
            "playwright_available": loader.playwright_available(),
        },
        "suggested_mcp_config": (
            {
                "mcpServers": {
                    "blogdistiller": {"command": recommended_exe, "args": []}
                }
            }
            if recommended_exe
            else None
        ),
        "next_steps": _next_steps(loader.loaded, engine_error, settings, recommended_exe, uv_exe),
    }
    return report


def _next_steps(
    loaded: bool,
    engine_error: str | None,
    settings,
    recommended_exe: str | None,
    uv_exe: str | None,
) -> list[str]:
    steps: list[str] = []
    if not loaded:
        steps.append(
            "上游引擎未就绪：git clone https://github.com/yibeigen/wechat-article-exporter.git "
            "~/.blogdistiller/upstream（或在客户端配置 env 里设 BLOGDISTILLER_REPO_PATH 指向已有仓库）"
        )
        if engine_error:
            steps.append(f"engine_error 原文：{engine_error}")
    if recommended_exe is None:
        steps.append(
            "未找到 blogdistiller-mcp 可执行文件：请在目标账户下执行 "
            'uv tool install --from "https://github.com/yibeigen/blogdistiller-mcp.git" blogdistiller-mcp'
        )
    else:
        steps.append(
            "客户端连不上/报 not found in the package registry 时，改用 suggested_mcp_config "
            "里的 exe 绝对路径配置（绕开 uv 进程的账户/PATH/工具目录差异），然后完全退出客户端重开"
        )
    if uv_exe is None:
        steps.append("PATH 中没有 uv：exe 绝对路径方式不受影响；如需 uv 命令请先安装 uv")
    steps.append(
        "最终验收（两条都要过）：list_platforms 的 environment.engine_loaded=true；"
        'fetch_article {"url": "https://www.cnblogs.com/"} 返回正文'
    )
    return steps


def _print_human(report: dict) -> None:
    sh, uv, eng = report["shell"], report["uv"], report["engine"]
    print(f"博萃 BlogDistiller doctor  ·  v{sh['version']}")
    print(f"  Python      : {sh['python']}  ({sh['executable']})")
    print(f"  当前用户    : {sh['user']}   HOME: {sh['home']}")
    print(f"  uv          : {uv['uv_version'] or '未找到'}   tool dir: {uv['uv_tool_dir'] or '未知'}")
    print(f"  uv 已安装   : {'是' if uv['installed_in_uv_tools'] else '否（当前 uv 上下文看不见本工具）'}")
    if uv["uv_probe_error"]:
        print(f"  uv 探测异常 : {uv['uv_probe_error']}")
    print(f"  引擎就绪    : {'✅ true' if eng['engine_loaded'] else '❌ false'}   模块数: {eng['engine_modules']}")
    print(f"  上游仓库    : {eng['repo_path'] or '未探测到'}")
    if eng["engine_error"]:
        print(f"  engine_error: {eng['engine_error']}")
    print(f"  推荐 exe    : {sh['recommended_exe'] or '未找到'}")
    if report["suggested_mcp_config"]:
        print("  兜底配置（exe 绝对路径，可直接粘贴进客户端 MCP 设置）:")
        print(json.dumps(report["suggested_mcp_config"], ensure_ascii=False, indent=2))
    print("  下一步:")
    for i, s in enumerate(report["next_steps"], 1):
        print(f"    {i}. {s}")


def run_doctor(argv: list[str]) -> int:
    """doctor 子命令入口。argv 为 doctor 之后的参数。"""
    as_json = "--json" in argv
    configure_stderr_logging(os.environ.get("BLOGDISTILLER_LOG_LEVEL", "WARNING"))
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass
    try:
        report = collect_report()
    except Exception as exc:  # noqa: BLE001 - 外壳级异常也要机器可判定
        if as_json:
            print(json.dumps({"fatal_error": str(exc)}, ensure_ascii=False))
        else:
            print(f"doctor 自身异常：{exc}")
        return 2
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_human(report)
    return 0 if report["engine"]["engine_loaded"] else 1