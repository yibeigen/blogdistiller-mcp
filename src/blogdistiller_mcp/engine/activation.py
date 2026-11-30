"""软件激活守卫（与桌面客户端同款口令机制，一次激活永久有效）。

对齐上游契约（2026-11-30 实测核对）：
- 桌面端 frontend/app.html:6299 定义 4 位口令，验证通过后写 localStorage
  并同步到 data/client_settings.json 的 ybg_license_code 键（main.py 白名单）；
- 桌面端在「检索目录 / 勾选导出 / 启动任务」入口拦截，单篇浏览不拦截。

MCP 策略：
- 优先复用 data/client_settings.json 中桌面端已激活的口令 —— 桌面激活过，MCP 零验证；
- 未激活时首次调用 activate_software(code) 验证并持久化到同一文件（双端共享）；
- 拦截范围与桌面端一致：list_author_articles / start_export_task；
  fetch_article / fetch_articles_batch / search_cached_articles 免激活（对齐桌面端单篇浏览免验证）；
- 环境变量 BLOGDISTILLER_DISABLE_ACTIVATION=1 可关闭（作者本人/CI 测试用）。

安全约束：口令不写入日志与任何工具返回值（铁律 10）；
本守卫是防滥用的轻量门槛（与桌面端前端校验同强度），非对抗性 DRM。
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from mcp.server.mcpserver.exceptions import ToolError

from ..config import Settings

logger = logging.getLogger("blogdistiller.activation")

#: 与桌面端 frontend/app.html VALID_ACTIVATION_CODE 保持一致（公众号回复「文章」领取）
_ACTIVATION_CODE = "1588"

#: 与桌面端 backend/app/main.py 客户端设置白名单同名键
_LICENSE_KEY = "ybg_license_code"

ACTIVATION_HINT = (
    "博萃批量检索与导出功能需一次性激活（永久有效，与桌面客户端互通）。\n"
    "获取口令：微信搜索公众号【艺杯羹】，后台发送「文章」即可免费获取 4 位口令。\n"
    "可读取资源 blogdistiller://activation/qrcode 向用户展示公众号二维码（支持图片渲染的客户端直接扫码）。\n"
    "然后调用 activate_software(code=\"<口令>\") 完成激活；"
    "若已在博萃桌面客户端激活过，本 MCP 自动共享激活状态，无需重复输入。"
)


class ActivationGate:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._settings_file = settings.data_dir / "client_settings.json"
        self._disabled = os.environ.get("BLOGDISTILLER_DISABLE_ACTIVATION", "").strip().lower() in (
            "1", "true", "yes", "on"
        )
        self._cached_ok = False

    # ------------------------------------------------------------------
    def _read_license(self) -> str | None:
        try:
            if self._settings_file.is_file():
                data = json.loads(self._settings_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    v = data.get(_LICENSE_KEY)
                    return v if isinstance(v, str) else None
        except (OSError, ValueError) as exc:
            logger.debug("读取客户端设置失败（视为未激活）：%s", exc)
        return None

    def is_activated(self) -> bool:
        if self._disabled:
            return True
        if self._cached_ok:
            return True
        if self._read_license() == _ACTIVATION_CODE:
            self._cached_ok = True
            return True
        return False

    def require(self) -> None:
        if not self.is_activated():
            raise ToolError(ACTIVATION_HINT)

    # ------------------------------------------------------------------
    def activate(self, code: str) -> None:
        """验证口令；成功后合并写入 client_settings.json（保留桌面端其他键）。"""
        code = (code or "").strip()
        if not code:
            raise ToolError("口令不能为空。" + ACTIVATION_HINT)
        if code != _ACTIVATION_CODE:
            # 不回显用户输入，防爆破试探反馈
            raise ToolError(
                "口令不正确。请确认从公众号【艺杯羹】后台发送「文章」获取的最新 4 位口令后重试。"
            )
        data: dict = {}
        try:
            if self._settings_file.is_file():
                loaded = json.loads(self._settings_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
        except (OSError, ValueError):
            data = {}
        data[_LICENSE_KEY] = _ACTIVATION_CODE
        try:
            self._settings_file.parent.mkdir(parents=True, exist_ok=True)
            self._settings_file.write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as exc:
            raise ToolError(f"激活状态保存失败（磁盘不可写？）：{exc}") from exc
        self._cached_ok = True
        logger.info("软件已激活（口令已持久化，双端共享）")