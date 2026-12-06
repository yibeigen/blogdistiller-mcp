"""用户导出偏好持久化与保存目录解析（与桌面端共享 client_settings.json）。

记住「上一次选择」（格式 / 图片样式 / 保存位置）以及可选的「固定保存位置」，
让每次批量下载确认面板把上次选择排在第一位，一眼看懂、避免误下默认格式。
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from mcp.server.mcpserver.exceptions import ToolError

logger = logging.getLogger("blogdistiller.engine.preferences")

# 对齐博萃桌面端第 3 步「选择导出格式」5 大主按钮顺序与命名
FORMAT_LABELS: dict[str, str] = {
    "pdf": "PDF 电子书",
    "md": "Markdown 知识库",
    "html": "单文件离线网页 (HTML)",
    "docx": "Word 文档",
    "txt": "纯文本 TXT",
}

# 兼容显式传 original_html
_EXTRA_FORMAT_LABELS: dict[str, str] = {
    "original_html": "网站原版离线网页",
}

IMAGE_MODE_LABELS: dict[str, str] = {
    "compressed": "压缩图（推荐，深度压缩省体积）",
    "original": "高清原图（完整保留，体积较大）",
    "none": "不配图（纯文本，速度最快/适合 RAG）",
}

#: 禁止直接作为导出目录的系统敏感路径前缀（小写比对）
_FORBIDDEN_WINDOWS_PREFIXES = (
    "c:\\windows",
    "c:\\program files",
    "c:\\program files (x86)",
    "c:\\programdata",
)
_FORBIDDEN_POSIX_PREFIXES = (
    "/etc",
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/system",
    "/library",
    "/var",
    "/proc",
    "/sys",
)
_FORBIDDEN_DIR_NAMES = {".ssh", ".gnupg", ".aws", ".kube"}


@dataclass
class ExportPreferences:
    """持久化在 data/client_settings.json 中的 MCP 导出偏好（不干扰桌面端键）。"""

    last_export_formats: list[str] = field(default_factory=list)
    last_image_mode: str | None = None
    last_output_dir: str | None = None
    fixed_output_dir: str | None = None
    open_progress_ui: bool = True

    @property
    def has_history(self) -> bool:
        return bool(self.last_export_formats or self.last_image_mode or self.last_output_dir)


def file_uri_to_path(uri: str) -> Path | None:
    """将 MCP roots 返回的 file:// URI 解析为本机绝对 Path。"""
    if not uri or not str(uri).lower().startswith("file://"):
        return None
    parts = urlsplit(str(uri))
    raw_path = unquote(parts.path or "")
    if os.name == "nt":
        # file:///E:/Tools/... -> E:/Tools/...
        if len(raw_path) >= 3 and raw_path[0] == "/" and raw_path[2] == ":":
            raw_path = raw_path[1:]
        elif parts.netloc and parts.netloc.lower() != "localhost":
            raw_path = f"//{parts.netloc}{raw_path}"
    if not raw_path:
        return None
    try:
        p = Path(raw_path).expanduser().resolve()
        return p if p.is_dir() else None
    except OSError:
        return None


def validate_user_chosen_output_dir(path_str: str) -> Path:
    """校验用户显式选择的保存文件夹：放行正常用户目录，拦截系统敏感目录与盘符根目录。"""
    if not isinstance(path_str, str) or not path_str.strip():
        raise ToolError("保存目录路径不能为空")
    if "\x00" in path_str:
        raise ToolError("保存目录路径含有非法空字节，已拒绝")
    try:
        target = Path(path_str).expanduser().resolve()
    except OSError as exc:
        raise ToolError(f"保存目录路径无效：{exc}") from exc

    # 拒绝直接写入磁盘根目录（如 C:\ 或 /）
    if target == target.parent:
        raise ToolError(f"出于安全策略，不允许直接保存到磁盘根目录（{target}），请指定子文件夹")

    lowered = str(target).lower()
    if os.name == "nt":
        for prefix in _FORBIDDEN_WINDOWS_PREFIXES:
            if lowered == prefix or lowered.startswith(prefix + "\\"):
                raise ToolError(f"出于安全策略，禁止将导出文件写入系统目录：{target}")
    else:
        for prefix in _FORBIDDEN_POSIX_PREFIXES:
            if lowered == prefix or lowered.startswith(prefix + "/"):
                raise ToolError(f"出于安全策略，禁止将导出文件写入系统目录：{target}")

    if any(part.lower() in _FORBIDDEN_DIR_NAMES for part in target.parts):
        raise ToolError(f"出于安全策略，禁止写入凭据/密钥目录：{target}")

    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ToolError(f"无法创建或访问保存目录 {target}：{exc}") from exc
    return target


class PreferenceStore:
    """读写 data/client_settings.json 中的 MCP 偏好字段（合并写入，保留桌面端全部字段）。"""

    _KEY_MAP = {
        "last_export_formats": "mcp_last_export_formats",
        "last_image_mode": "mcp_last_image_mode",
        "last_output_dir": "mcp_last_output_dir",
        "fixed_output_dir": "mcp_fixed_output_dir",
        "open_progress_ui": "mcp_open_progress_ui",
    }

    def __init__(self, data_dir: Path):
        self._file = Path(data_dir) / "client_settings.json"

    def _read_raw(self) -> dict[str, Any]:
        try:
            if self._file.is_file():
                loaded = json.loads(self._file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    return loaded
        except (OSError, ValueError) as exc:
            logger.debug("读取偏好设置失败（降级默认）：%s", exc)
        return {}

    def load(self) -> ExportPreferences:
        raw = self._read_raw()
        fmts = raw.get(self._KEY_MAP["last_export_formats"])
        if not isinstance(fmts, list):
            fmts = []
        fmts = [str(f) for f in fmts if str(f) in FORMAT_LABELS or str(f) in _EXTRA_FORMAT_LABELS]
        img = raw.get(self._KEY_MAP["last_image_mode"])
        if img not in IMAGE_MODE_LABELS:
            img = None
        last_dir = raw.get(self._KEY_MAP["last_output_dir"])
        last_dir = str(last_dir) if isinstance(last_dir, str) and last_dir.strip() else None
        fixed_dir = raw.get(self._KEY_MAP["fixed_output_dir"])
        if not (isinstance(fixed_dir, str) and fixed_dir.strip()):
            # 兼容桌面端已设置的默认保存文件夹
            desktop_dir = raw.get("blogdistiller_default_save_dir")
            fixed_dir = desktop_dir if isinstance(desktop_dir, str) and desktop_dir.strip() else None
        else:
            fixed_dir = fixed_dir.strip()
        open_ui = raw.get(self._KEY_MAP["open_progress_ui"])
        open_ui = True if not isinstance(open_ui, bool) else open_ui
        return ExportPreferences(
            last_export_formats=fmts,
            last_image_mode=img,
            last_output_dir=last_dir,
            fixed_output_dir=fixed_dir,
            open_progress_ui=open_ui,
        )

    def save(
        self,
        *,
        last_export_formats: list[str] | None = None,
        last_image_mode: str | None = None,
        last_output_dir: str | None = None,
        fixed_output_dir: str | None = None,
        clear_fixed_output_dir: bool = False,
        open_progress_ui: bool | None = None,
    ) -> ExportPreferences:
        data = self._read_raw()
        if last_export_formats is not None:
            data[self._KEY_MAP["last_export_formats"]] = list(last_export_formats)
        if last_image_mode is not None:
            data[self._KEY_MAP["last_image_mode"]] = last_image_mode
        if last_output_dir is not None:
            data[self._KEY_MAP["last_output_dir"]] = last_output_dir
        if clear_fixed_output_dir:
            data.pop(self._KEY_MAP["fixed_output_dir"], None)
        elif fixed_output_dir is not None:
            data[self._KEY_MAP["fixed_output_dir"]] = fixed_output_dir
        if open_progress_ui is not None:
            data[self._KEY_MAP["open_progress_ui"]] = bool(open_progress_ui)
        try:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            self._file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            logger.warning("保存 MCP 偏好设置失败（忽略）：%s", exc)
        return self.load()


def build_confirmation_summary(
    prefs: ExportPreferences,
    *,
    workspace_dir: Path | None,
    fallback_output_dir: Path,
    platform: str,
    author: str | None = None,
    article_count: int | None = None,
) -> tuple[str, dict[str, Any]]:
    """生成导出前选项确认文案与结构化选项单（永远把「上一次选择」放第一位）。"""
    # 解析当前默认推荐保存路径：固定保存位置 > 上次保存位置 > 当前工作区文件夹 > 默认下载目录
    workspace_str = str(workspace_dir) if workspace_dir else None
    default_dir = prefs.fixed_output_dir or prefs.last_output_dir or workspace_str or str(fallback_output_dir)

    last_fmts = prefs.last_export_formats or []
    last_img = prefs.last_image_mode
    last_dir = prefs.fixed_output_dir or prefs.last_output_dir

    # 格式选项排序：上次选择置顶
    fmt_order = list(FORMAT_LABELS.keys())
    if last_fmts:
        fmt_order = [f for f in last_fmts if f in FORMAT_LABELS] + [
            f for f in fmt_order if f not in last_fmts
        ]
    format_choices = [
        {
            "value": f,
            "label": FORMAT_LABELS[f] + ("【上次选择】" if f in last_fmts else ""),
        }
        for f in fmt_order
    ]

    # 图片选项排序：上次选择置顶
    img_order = list(IMAGE_MODE_LABELS.keys())
    if last_img in IMAGE_MODE_LABELS:
        img_order = [last_img] + [m for m in img_order if m != last_img]
    image_choices = [
        {
            "value": m,
            "label": IMAGE_MODE_LABELS[m] + ("【上次选择】" if m == last_img else ""),
        }
        for m in img_order
    ]

    # 保存位置选项：上次/固定目录置顶 -> 当前工作区文件夹 -> 默认下载目录 -> 自定义
    dir_choices: list[dict[str, str]] = []
    seen_dirs: set[str] = set()

    def _add_dir(path_val: str | None, tag: str) -> None:
        if not path_val:
            return
        norm = path_val.lower() if os.name == "nt" else path_val
        if norm in seen_dirs:
            return
        seen_dirs.add(norm)
        dir_choices.append({"value": path_val, "label": f"{tag}：{path_val}"})

    if prefs.fixed_output_dir:
        _add_dir(prefs.fixed_output_dir, "固定保存位置【上次使用】")
    elif prefs.last_output_dir:
        _add_dir(prefs.last_output_dir, "上次保存位置")
    if workspace_str:
        _add_dir(workspace_str, "当前文件夹（工作区默认）")
    _add_dir(str(fallback_output_dir), "系统默认下载目录")

    # 顶部一键复用「上一次配置」摘要
    quick_reuse: dict[str, Any] | None = None
    lines: list[str] = []
    head_parts = [f"平台：{platform}"]
    if author:
        head_parts.append(f"博主：{author}")
    if article_count is not None:
        head_parts.append(f"共 {article_count} 篇")
    lines.append(f"⏸️ 尚未开始下载（{' · '.join(head_parts)}）。请先向用户确认以下选项后再带 confirmed_by_user=True 启动下载：")

    if prefs.has_history:
        reuse_fmts = last_fmts or ["md"]
        reuse_img = last_img or "compressed"
        reuse_dir = last_dir or default_dir
        fmt_desc = "+".join(FORMAT_LABELS.get(f, f) for f in reuse_fmts)
        img_desc = IMAGE_MODE_LABELS.get(reuse_img, reuse_img).split("（")[0]
        quick_reuse = {
            "export_formats": reuse_fmts,
            "image_mode": reuse_img,
            "output_dir": reuse_dir,
            "label": f"使用上一次（{fmt_desc} ｜ {img_desc} ｜ {reuse_dir}）",
        }
        lines.append(f"\n⭐ **快捷选项**：{quick_reuse['label']}")

    lines.append("\n1. **导出格式**（必须完整列出全部 5 种，绝不可省略「单文件离线网页 (HTML)」！支持多选，自动附 ZIP；若客户端弹窗每题最多 4 个选项，必须在回复正文里把 5 种全列出来）：" + " / ".join(c["label"] for c in format_choices) + "；若只要文章链接不要正文，改调 export_article_links")
    lines.append("2. **配图样式**（三选一）：" + " / ".join(c["label"] for c in image_choices))
    lines.append("3. **保存位置**：" + " ｜ ".join(c["label"] for c in dir_choices) + "（也可直接说任意新路径，或说「固定保存到该位置」记住）")
    lines.append("4. **范围/筛选**：全部，或指定最新前 N 篇 / 日期范围 / 标题关键词（如已限定可保持不变）")
    lines.append("\n请把上述选项清晰展示给用户，等用户选定后，带着用户的选择和 confirmed_by_user=True 重新调用 start_export_task。")

    options_payload = {
        "quick_reuse_last": quick_reuse,
        "format_choices": format_choices,
        "image_mode_choices": image_choices,
        "output_dir_choices": dir_choices,
        "recommended_output_dir": default_dir,
        "has_fixed_output_dir": bool(prefs.fixed_output_dir),
        "open_progress_ui": prefs.open_progress_ui,
    }
    return "\n".join(lines), options_payload
