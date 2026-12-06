"""超轻量本机实时可视化进度看板 + 失败自动诊断 + 对话内进度条。

设计约束：
- 视觉对齐官网 doc.yibeigen.cn（暖米纸 #f6f2e8 + 墨 #171512 + 钴蓝 #1f2be0 + 官方 logo_icon.svg）；
- 零第三方依赖（标准库 http.server），运行内存 < 2MB，零磁盘临时文件占用；
- 严格仅绑定 127.0.0.1 随机空闲端口 + 一次性随机 Token，绝不暴露公网；
- 解析子阶段进度（如配图 40/120 张、打包 3/5 篇）并配合前端平滑插值，彻底告别「卡住不动后突然跳到 100%」。
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import subprocess
import sys
import threading
import webbrowser
from functools import lru_cache
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

logger = logging.getLogger("blogdistiller.engine.progress_ui")

GITHUB_REPO_URL = "https://github.com/yibeigen/blogdistiller-mcp"
DOCS_SITE_URL = "https://doc.yibeigen.cn"

_TERMINAL_STATUSES = {"completed", "failed", "cancelled"}
_ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"
_RATIO_RE = re.compile(r"(\d+)\s*/\s*(\d+)")

_FALLBACK_FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<rect width="64" height="64" fill="#f6f2e8"/>'
    '<rect x="8.5" y="8.5" width="47" height="47" fill="none" stroke="#171512" stroke-width="3"/>'
    '<rect x="11" y="11" width="44" height="44" fill="none" stroke="#1f2be0" stroke-width="1"/>'
    '<text x="32" y="44" text-anchor="middle" font-family="Georgia,serif" font-style="italic" '
    'font-size="30" font-weight="600" fill="#1f2be0">萃</text></svg>'
).encode("utf-8")


@lru_cache(maxsize=2)
def _load_brand_logo_svg() -> bytes:
    """只读加载一次官方 logo_icon.svg（~5KB），常驻缓存避免反复读盘。"""
    p = _ASSETS_DIR / "logo_icon.svg"
    try:
        if p.is_file():
            return p.read_bytes()
    except OSError:
        pass
    return _FALLBACK_FAVICON_SVG


@lru_cache(maxsize=2)
def _load_favicon_png() -> bytes:
    """只读加载官网同款 favicon-32.png（~1.9KB），保证浏览器标签页图标与 doc.yibeigen.cn 完全一致。"""
    p = _ASSETS_DIR / "favicon-32.png"
    try:
        if p.is_file():
            return p.read_bytes()
    except OSError:
        pass
    return b""


def compute_smooth_progress(
    *,
    status: str,
    raw_percent: float,
    current_index: int = 0,
    total_articles: int = 0,
    message: str = "",
) -> float:
    """融合主进度与子阶段文本进度（例如 `(40/120 张)`），消除阶段间卡顿跳跃。"""
    if status == "completed":
        return 100.0
    pct = max(0.0, min(99.5, float(raw_percent or 0.0)))

    # 1. 目录/启动初期：给一个可见起步值，避免长时间停在 0.0%
    if status in ("pending", "fetching_list"):
        m = _RATIO_RE.search(message)
        if m and int(m.group(2)) > 0:
            ratio = min(1.0, int(m.group(1)) / int(m.group(2)))
            return round(max(pct, 2.0 + ratio * 6.0), 1)
        return round(max(pct, 3.0 if status == "fetching_list" else 1.5), 1)

    # 2. 正文抓取期（映射到 5% ~ 76%）
    if status == "scraping_articles":
        if total_articles > 0 and current_index > 0:
            # 正在抓第 1 篇时先给起跑进度，避免 0% 干等
            ratio = min(1.0, max(0.0, (current_index - 0.5) / total_articles))
            pct = max(pct, 5.0 + ratio * 70.0)
        else:
            pct = max(pct, 5.0)
        return round(min(76.0, pct), 1)

    # 3. 导出/清洗/打包期（上游常停在 82% 或 96% 不动，这里解析子进度平滑推进 80% -> 99%）
    if status in ("cleaning", "exporting"):
        base = max(pct, 79.0)
        m = _RATIO_RE.search(message)
        if m and int(m.group(2)) > 0:
            ratio = min(1.0, int(m.group(1)) / int(m.group(2)))
            if "配图" in message:
                base = max(base, 81.0 + ratio * 8.0)   # 81% -> 89%
            elif "合并" in message or "PDF" in message or "Word" in message or "Markdown" in message:
                base = max(base, 89.0 + ratio * 9.5)   # 89% -> 98.5%
            else:
                base = max(base, 82.0 + ratio * 15.0)
        return round(min(99.0, base), 1)

    return round(pct, 1)


def render_text_progress_bar(
    percent: float,
    *,
    width: int = 20,
    current: int = 0,
    total: int = 0,
    succeeded: int = 0,
    failed: int = 0,
    status: str = "",
) -> str:
    """生成可直接展示在任意 MCP 聊天窗口的简洁进度条。"""
    pct = max(0.0, min(100.0, float(percent or 0.0)))
    filled = int(round(width * pct / 100.0))
    bar = "█" * filled + "░" * (width - filled)
    parts = [f"[{bar}] {pct:.1f}%"]
    if total > 0:
        parts.append(f"{current}/{total} 篇")
    if succeeded or failed:
        parts.append(f"✅{succeeded} ❌{failed}")
    if status:
        parts.append(status)
    return " · ".join(parts)


def diagnose_failures(
    failed_samples: list[dict[str, Any]],
    *,
    platform: str = "",
    retried: bool = False,
) -> dict[str, Any]:
    """弹性自愈诊断：自动分类失败原因并生成可执行修复建议。"""
    if not failed_samples:
        return {
            "total_failed": 0,
            "categories": {},
            "summary": "全部文章抓取成功，无需人工干预。",
            "recommended_action": None,
        }

    cats: dict[str, int] = {
        "auth_required": 0,
        "paywall_or_deleted": 0,
        "rate_limited_or_timeout": 0,
        "other": 0,
    }
    retryable_urls: list[str] = []

    for item in failed_samples:
        reason = str(item.get("error_reason") or "").lower()
        url = str(item.get("url") or "")
        if any(k in reason for k in ("盐选", "会员", "付费", "404", "已删除", "不存在", "视频页", "图集")):
            cats["paywall_or_deleted"] += 1
        elif any(k in reason for k in ("登录", "401", "403", "unhuman", "z_c0", "sub", "cookie", "内容提取失败")):
            cats["auth_required"] += 1
            if url:
                retryable_urls.append(url)
        elif any(k in reason for k in ("429", "521", "timeout", "超时", "风控", "限流", "内容获取异常", "网络")):
            cats["rate_limited_or_timeout"] += 1
            if url:
                retryable_urls.append(url)
        else:
            cats["other"] += 1
            if url:
                retryable_urls.append(url)

    nonzero = {k: v for k, v in cats.items() if v > 0}
    notes: list[str] = []
    actions: list[str] = []
    if cats["auth_required"]:
        notes.append(f"{cats['auth_required']} 篇疑似受登录态/知乎风控限制")
        if platform in ("zhihu", "weibo"):
            actions.append(
                f"先调 check_auth_status(\"{platform}\") 确认登录态是否失效；"
                f"若已失效可扫码续期，若仍有效则大概率是单篇风控/付费内容，可对其单独调 fetch_article(url, force_refresh=True) 尝试补抓"
            )
    if cats["rate_limited_or_timeout"]:
        notes.append(f"{cats['rate_limited_or_timeout']} 篇属瞬时限频/网络超时")
        actions.append("稍等 10~30 秒后可对失败链接单独调 fetch_article(url, force_refresh=True) 补抓")
    if cats["paywall_or_deleted"]:
        notes.append(f"{cats['paywall_or_deleted']} 篇为付费盐选/已删除/纯视频页（不可抓取，已自动跳过）")
    if cats["other"]:
        notes.append(f"{cats['other']} 篇为其他解析异常")

    prefix = "已自动重试一轮后仍有 " if retried else "共 "
    summary = f"{prefix}{len(failed_samples)} 篇失败：" + "；".join(notes) + "。"
    return {
        "total_failed": len(failed_samples),
        "categories": nonzero,
        "summary": summary,
        "recommended_action": "；".join(actions) if actions else "其余有效文章均已成功导出，失败项可按需跳过。",
        "retryable_urls": retryable_urls[:10],
    }


def _open_folder_native(folder: Path) -> bool:
    """在本机文件管理器打开导出目录（仅用于已鉴权的当前任务输出目录）。"""
    try:
        if not folder.exists():
            return False
        if sys.platform == "win32":
            os.startfile(str(folder))  # type: ignore[attr-defined]
            return True
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(folder)])
            return True
        subprocess.Popen(["xdg-open", str(folder)])
        return True
    except Exception as exc:
        logger.debug("打开目录失败（忽略）：%s", exc)
        return False


_HTML_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>博萃 BlogDistiller · 下载进度看板</title>
<link rel="icon" href="/favicon-32.png" type="image/png" sizes="32x32">
<link rel="icon" href="/assets/logo-icon.svg" type="image/svg+xml">
<style>
  :root{
    --paper:#f6f2e8; --paper-card:#fbf9f3; --paper-deep:#ede7d8; --paper-sunk:#e6dfcd;
    --ink:#171512; --ink-soft:#4a4439; --ink-faint:#6e6759;
    --blue:#1f2be0; --blue-soft:rgba(31,43,224,.08); --blue-line:rgba(31,43,224,.28);
    --rule:rgba(23,21,18,.13); --rule-strong:rgba(23,21,18,.28);
    --ok:#15803d; --ok-bg:#dcfce7; --err:#b91c1c; --err-bg:#fee2e2; --warn:#b45309; --warn-bg:#fef3c7;
    --mono:"JetBrains Mono",ui-monospace,"SF Mono",Consolas,monospace;
  }
  *{box-sizing:border-box;margin:0;padding:0}
  body{
    font-family:"Noto Sans SC","PingFang SC","Microsoft YaHei",system-ui,sans-serif;
    background:var(--paper); color:var(--ink); line-height:1.55;
    -webkit-font-smoothing:antialiased; padding:24px 18px 36px;
  }
  .wrap{max-width:920px;margin:0 auto;display:flex;flex-direction:column;gap:16px}
  .topbar{
    display:flex;justify-content:space-between;align-items:center;gap:14px;flex-wrap:wrap;
    padding-bottom:14px;border-bottom:1px solid var(--rule-strong);
  }
  .brand{display:flex;align-items:center;gap:12px}
  .brand-logo{width:40px;height:40px;border-radius:10px;flex-shrink:0;display:block;box-shadow:0 4px 12px rgba(23,21,18,.14)}
  .brand-title{font-size:17px;font-weight:700;letter-spacing:-.01em;display:flex;align-items:center;gap:8px;flex-wrap:wrap}
  .brand-sub{font-family:var(--mono);font-size:11px;color:var(--ink-faint);margin-top:2px;word-break:break-all}
  .top-actions{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
  .nav-link{
    font-size:12px;font-weight:500;color:var(--ink-soft);text-decoration:none;
    padding:6px 11px;border-radius:7px;border:1px solid var(--rule);background:var(--paper-card);
    transition:border-color .15s,color .15s,background .15s;
  }
  .nav-link:hover{color:var(--ink);border-color:var(--ink);background:#fff}
  .pill{
    font-family:var(--mono);font-size:11px;font-weight:600;letter-spacing:.03em;
    padding:5px 11px;border-radius:999px;background:var(--blue-soft);color:var(--blue);
    border:1px solid var(--blue-line);display:inline-flex;align-items:center;gap:6px;
  }
  .pill::before{content:"";width:7px;height:7px;border-radius:50%;background:currentColor}
  .pill.active::before{animation:pulse 1.4s ease-in-out infinite}
  .pill.completed{background:var(--ok-bg);color:var(--ok);border-color:rgba(21,128,61,.28)}
  .pill.failed,.pill.cancelled{background:var(--err-bg);color:var(--err);border-color:rgba(185,28,28,.28)}
  .pill.paused{background:var(--warn-bg);color:var(--warn);border-color:rgba(180,83,9,.28)}
  @keyframes pulse{0%,100%{opacity:1;transform:scale(1)}50%{opacity:.35;transform:scale(.75)}}

  .card{
    background:var(--paper-card);border:1px solid var(--rule);border-radius:12px;
    padding:20px 22px;box-shadow:0 1px 0 rgba(23,21,18,.04);
  }
  .hero-head{display:flex;justify-content:space-between;align-items:flex-end;gap:12px;margin-bottom:12px;flex-wrap:wrap}
  .pct-wrap{display:flex;align-items:baseline;gap:10px}
  .pct{font-family:var(--mono);font-size:38px;font-weight:700;letter-spacing:-.03em;line-height:1;font-variant-numeric:tabular-nums}
  .stage-label{font-size:13px;font-weight:600;color:var(--blue)}
  .meta-right{font-family:var(--mono);font-size:12px;color:var(--ink-faint);text-align:right}

  .bar-track{
    position:relative;height:14px;background:var(--paper-sunk);border-radius:999px;
    overflow:hidden;border:1px solid var(--rule);
  }
  .bar-fill{
    position:relative;height:100%;width:0%;border-radius:999px;
    background:linear-gradient(90deg,#1f2be0,#2563eb 60%,#0ea5e9);
    transition:width .22s cubic-bezier(.2,.7,.3,1);
    overflow:hidden;
  }
  .bar-fill.active::after{
    content:"";position:absolute;inset:0;
    background:linear-gradient(90deg,transparent 0%,rgba(255,255,255,.36) 50%,transparent 100%);
    transform:translateX(-100%);animation:shimmer 1.5s infinite;
  }
  .bar-fill.done{background:linear-gradient(90deg,#15803d,#10b981)}
  .bar-fill.err{background:#dc2626}
  @keyframes shimmer{100%{transform:translateX(100%)}}

  .steps{display:grid;grid-template-columns:repeat(5,1fr);gap:8px;margin-top:16px}
  .step{
    font-size:12px;padding:8px 10px;border-radius:8px;background:var(--paper);
    color:var(--ink-faint);border:1px solid var(--rule);
    display:flex;align-items:center;justify-content:center;gap:6px;transition:.2s;
  }
  .step .s-num{font-family:var(--mono);font-size:11px;opacity:.75}
  .step.active{background:var(--blue-soft);color:var(--blue);border-color:var(--blue-line);font-weight:600}
  .step.done{background:#eef7f0;color:var(--ok);border-color:rgba(21,128,61,.25)}

  .live-msg{
    margin-top:14px;font-size:13px;color:var(--ink-soft);background:var(--paper);
    border:1px solid var(--rule);border-radius:8px;padding:9px 12px;
    display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;
  }
  .live-msg-text{word-break:break-all;flex:1}
  .live-cur{font-family:var(--mono);font-size:11px;color:var(--ink-faint)}

  .actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:14px}
  button.btn{
    cursor:pointer;border:1px solid var(--rule-strong);background:var(--paper-card);color:var(--ink);
    font-size:12px;font-weight:600;padding:7px 13px;border-radius:8px;transition:.15s;
  }
  button.btn:hover:not(:disabled){background:#fff;border-color:var(--ink)}
  button.btn:disabled{opacity:.4;cursor:not-allowed}
  button.btn.primary{background:var(--ink);color:var(--paper);border-color:var(--ink)}
  button.btn.primary:hover:not(:disabled){background:#2c2823}
  button.btn.danger{color:var(--err);border-color:rgba(185,28,28,.35)}
  button.btn.danger:hover:not(:disabled){background:var(--err-bg)}

  .kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}
  .kpi{
    background:var(--paper-card);border:1px solid var(--rule);border-radius:10px;
    padding:14px 16px;display:flex;flex-direction:column;gap:2px;
  }
  .kpi .lbl{font-family:var(--mono);font-size:11px;color:var(--ink-faint);text-transform:uppercase;letter-spacing:.05em}
  .kpi .num{font-family:var(--mono);font-size:26px;font-weight:700;font-variant-numeric:tabular-nums}
  .kpi.ok .num{color:var(--ok)}.kpi.err .num{color:var(--err)}.kpi.cache .num{color:var(--blue)}

  .diag{
    background:var(--warn-bg);border:1px solid rgba(180,83,9,.28);border-radius:10px;
    padding:13px 16px;font-size:13px;color:#78350f;display:none;
  }
  .files{display:none}
  .sec-head{display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;gap:8px;flex-wrap:wrap}
  .sec-title{font-size:14px;font-weight:700}
  .sec-sub{font-family:var(--mono);font-size:11px;color:var(--ink-faint)}
  .file-row{
    display:flex;justify-content:space-between;align-items:center;gap:10px;
    padding:9px 12px;border:1px solid var(--rule);border-radius:8px;background:var(--paper);
    margin-top:8px;font-size:12px;flex-wrap:wrap;
  }
  .fmt-badge{
    font-family:var(--mono);font-size:11px;font-weight:700;padding:2px 7px;border-radius:5px;
    background:var(--ink);color:var(--paper);min-width:52px;text-align:center;
  }
  .file-path{font-family:var(--mono);color:var(--ink-soft);word-break:break-all;flex:1}
  .file-sz{font-family:var(--mono);color:var(--ink-faint);white-space:nowrap}

  .log-list{max-height:280px;overflow-y:auto;display:flex;flex-direction:column;gap:6px}
  .log-row{
    display:flex;align-items:center;gap:9px;font-size:12px;padding:7px 10px;
    border-radius:8px;background:var(--paper);border:1px solid rgba(23,21,18,.07);
  }
  .dot{width:7px;height:7px;border-radius:50%;flex-shrink:0}
  .dot.ok{background:var(--ok)}.dot.err{background:var(--err)}.dot.cache{background:var(--blue)}
  .log-idx{font-family:var(--mono);font-size:11px;color:var(--ink-faint);min-width:30px}
  .log-title{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ink)}
  .log-tag{font-family:var(--mono);font-size:11px;color:var(--ink-faint);flex-shrink:0}
  .log-tag.ok{color:var(--ok)}.log-tag.err{color:var(--err)}.log-tag.cache{color:var(--blue)}

  .foot{
    display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;
    font-family:var(--mono);font-size:11px;color:var(--ink-faint);padding-top:6px;border-top:1px solid var(--rule);
  }
  .foot a{color:var(--blue);text-decoration:none}
  .foot a:hover{text-decoration:underline}
  @media(max-width:680px){.kpis{grid-template-columns:repeat(2,1fr)}.steps{grid-template-columns:repeat(2,1fr)}}
</style>
</head>
<body>
<div class="wrap">
  <header class="topbar">
    <div class="brand">
      <img class="brand-logo" src="/assets/logo-icon.svg" alt="博萃 BlogDistiller" />
      <div>
        <div class="brand-title">
          <span id="title">博萃 BlogDistiller · 下载任务</span>
          <span id="pill" class="pill active">连接中</span>
        </div>
        <div class="brand-sub" id="sub">本机 MCP 实时看板 · 正在同步状态...</div>
      </div>
    </div>
    <div class="top-actions">
      <a class="nav-link" href="__GITHUB__" target="_blank" rel="noopener">GitHub 开源 ↗</a>
      <a class="nav-link" href="__DOCS__" target="_blank" rel="noopener">doc.yibeigen.cn ↗</a>
    </div>
  </header>

  <section class="card">
    <div class="hero-head">
      <div class="pct-wrap">
        <div class="pct" id="pct">0.0%</div>
        <div class="stage-label" id="stageLabel">准备中</div>
      </div>
      <div class="meta-right" id="meta">已用 0秒</div>
    </div>
    <div class="bar-track"><div class="bar-fill active" id="bar"></div></div>
    <div class="steps">
      <div class="step" id="s0"><span class="s-num">01</span>检索目录</div>
      <div class="step" id="s1"><span class="s-num">02</span>抓取正文</div>
      <div class="step" id="s2"><span class="s-num">03</span>自愈重试</div>
      <div class="step" id="s3"><span class="s-num">04</span>压缩配图</div>
      <div class="step" id="s4"><span class="s-num">05</span>打包落盘</div>
    </div>
    <div class="live-msg">
      <span class="live-msg-text" id="msg">正在启动导出流水线...</span>
      <span class="live-cur" id="curArt"></span>
    </div>
    <div class="actions">
      <button class="btn" id="btnPause" onclick="ctl('pause')">暂停</button>
      <button class="btn" id="btnResume" onclick="ctl('resume')">继续</button>
      <button class="btn" id="btnStopExport" onclick="ctl('stop_and_export')">截断并立即导出</button>
      <button class="btn danger" id="btnCancel" onclick="ctl('cancel')">取消任务</button>
      <button class="btn primary" id="btnOpenDir" onclick="ctl('open_dir')">打开保存文件夹</button>
    </div>
  </section>

  <section class="kpis">
    <div class="kpi"><span class="lbl">总篇数</span><span class="num" id="kTotal">0</span></div>
    <div class="kpi ok"><span class="lbl">已成功</span><span class="num" id="kOk">0</span></div>
    <div class="kpi err"><span class="lbl">失败</span><span class="num" id="kFail">0</span></div>
    <div class="kpi cache"><span class="lbl">缓存命中</span><span class="num" id="kCache">0</span></div>
  </section>

  <div class="diag" id="diagBox"></div>

  <section class="card files" id="filesCard">
    <div class="sec-head">
      <span class="sec-title">已落盘导出产物</span>
      <span class="sec-sub" id="outDirHint"></span>
    </div>
    <div id="filesList"></div>
  </section>

  <section class="card">
    <div class="sec-head">
      <span class="sec-title">实时抓取流水</span>
      <span class="sec-sub">最多保留最近 80 条 · 低内存零落盘</span>
    </div>
    <div class="log-list" id="logList"><div class="sec-sub">等待文章抓取事件...</div></div>
  </section>

  <footer class="foot">
    <span>本地 127.0.0.1 专享 · 凭据零回显 · 零磁盘临时文件</span>
    <span><a href="__GITHUB__" target="_blank" rel="noopener">github.com/yibeigen/blogdistiller-mcp</a></span>
  </footer>
</div>
<script>
const qs = new URLSearchParams(location.search);
const token = qs.get("token") || "";
const taskId = location.pathname.split("/").pop();
const statusLabels = {
  pending:"等待启动", fetching_list:"检索目录", scraping_articles:"抓取正文中",
  waiting_confirmation:"自愈重试中", paused:"已暂停", cleaning:"清洗正文",
  exporting:"压缩配图与打包", completed:"全部完成", failed:"执行失败", cancelled:"已取消"
};

let serverPct = 0;
let displayPct = 0;
let currentStatus = "pending";
let currentStepIdx = 0;
let serverElapsed = 0;
let lastSyncTs = performance.now();
let pollTimer = null;
let lastMsgTime = performance.now();
let lastServerSig = "";

function fmtSize(b){
  if(!b) return "0 B";
  if(b>=1048576) return (b/1048576).toFixed(2)+" MB";
  if(b>=1024) return (b/1024).toFixed(1)+" KB";
  return b+" B";
}
function fmtSec(s){
  s = Math.max(0, Math.round(s||0));
  const m = Math.floor(s/60), r = s%60;
  return m ? (m+"分"+String(r).padStart(2,"0")+"秒") : (r+"秒");
}
function stepIdx(st, msg){
  if(st==="completed") return 5;
  if(st==="exporting") return (msg||"").includes("配图") ? 3 : 4;
  if(st==="cleaning") return 3;
  if(st==="waiting_confirmation" || (msg||"").includes("重新尝试")) return 2;
  if(st==="scraping_articles" || st==="paused") return 1;
  return 0;
}
function esc(s){return String(s||"").replace(/[&<>"']/g,m=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[m]));}

// 阶段内平滑微推进上限（防止某步等待 5~15s 时进度条一动不动像死机；绝不超过下一阶段门槛）
function stageCeiling(st, sIdx, rawPct){
  if(st==="completed") return 100;
  if(st==="paused"||st==="failed"||st==="cancelled") return rawPct;
  if(sIdx<=0) return Math.min(8, Math.max(rawPct+3, 4));
  if(sIdx===1) return Math.min(77, rawPct + 8);
  if(sIdx===2) return Math.min(81, Math.max(rawPct+2, 79));
  if(sIdx===3) return Math.min(91, rawPct + 6);
  return Math.min(98.8, rawPct + 7);
}

// 60fps 平滑动画循环：数值与进度条丝滑追踪，不再生硬跳变
function animLoop(now){
  const active = !["completed","failed","cancelled","paused"].includes(currentStatus);
  let target = serverPct;
  if(active){
    const idleSec = (now - lastMsgTime) / 1000;
    const ceil = stageCeiling(currentStatus, currentStepIdx, serverPct);
    const creep = Math.min(Math.max(0, ceil - serverPct), idleSec * 0.45);
    target = Math.min(ceil, serverPct + creep);
  }
  const speed = currentStatus==="completed" ? 0.22 : 0.14;
  displayPct += (target - displayPct) * speed;
  if(Math.abs(target - displayPct) < 0.05) displayPct = target;
  if(currentStatus==="completed" && displayPct > 99.85) displayPct = 100;

  document.getElementById("pct").textContent = displayPct.toFixed(1) + "%";
  document.getElementById("bar").style.width = displayPct.toFixed(2) + "%";

  if(active){
    const liveElapsed = serverElapsed + (now - lastSyncTs) / 1000;
    const etaPart = window.__etaSec ? ` · 预计剩余 ${fmtSec(Math.max(1, window.__etaSec - (now - lastSyncTs)/1000))}` : "";
    document.getElementById("meta").textContent = `已用 ${fmtSec(liveElapsed)}${etaPart}`;
  }
  if(currentStatus!=="completed" || displayPct < 99.95){
    requestAnimationFrame(animLoop);
  }
}
requestAnimationFrame(animLoop);

async function ctl(action){
  try{
    const r = await fetch(`/api/control/${taskId}?token=${encodeURIComponent(token)}`, {
      method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({action})
    });
    const d = await r.json();
    if(d.message) document.getElementById("msg").textContent = d.message;
    poll();
  }catch(e){ alert("操作失败："+e); }
}

function copyText(txt, btn){
  const done=()=>{const old=btn.textContent; btn.textContent="已复制"; setTimeout(()=>btn.textContent=old,1200);};
  if(navigator.clipboard && navigator.clipboard.writeText){
    navigator.clipboard.writeText(txt).then(done).catch(()=>{});
  } else {
    const ta=document.createElement("textarea"); ta.value=txt; document.body.appendChild(ta); ta.select();
    try{document.execCommand("copy"); done();}finally{document.body.removeChild(ta);}
  }
}

async function poll(){
  try{
    const r = await fetch(`/api/task/${taskId}?token=${encodeURIComponent(token)}`, {cache:"no-store"});
    if(!r.ok){ pollTimer = setTimeout(poll, 1000); return; }
    const d = await r.json();
    currentStatus = d.status || "pending";
    const terminal = ["completed","failed","cancelled"].includes(currentStatus);

    document.getElementById("title").textContent = `${d.author_name || "博主"} · ${d.platform || "博萃"}`;
    document.getElementById("sub").textContent = `保存位置：${d.output_dir || ""}`;

    const pill = document.getElementById("pill");
    const stText = statusLabels[currentStatus] || currentStatus;
    pill.textContent = stText;
    pill.className = "pill " + currentStatus + (terminal || currentStatus==="paused" ? "" : " active");
    document.getElementById("stageLabel").textContent = stText;

    const rawPct = Math.max(0, Math.min(100, Number(d.progress_percent || 0)));
    const sig = `${currentStatus}|${rawPct}|${d.current_article_index}|${d.message}`;
    if(sig !== lastServerSig){ lastServerSig = sig; lastMsgTime = performance.now(); }
    serverPct = Math.max(serverPct, rawPct);
    if(currentStatus==="completed") serverPct = 100;

    serverElapsed = Number(d.elapsed_seconds || 0);
    lastSyncTs = performance.now();
    window.__etaSec = (!terminal && d.eta_seconds) ? Number(d.eta_seconds) : null;
    if(terminal){
      document.getElementById("meta").textContent = `总耗时 ${fmtSec(serverElapsed)}`;
    }

    const bar = document.getElementById("bar");
    bar.className = "bar-fill" + (currentStatus==="completed" ? " done" : ((currentStatus==="failed"||currentStatus==="cancelled") ? " err" : (currentStatus==="paused" ? "" : " active")));

    currentStepIdx = stepIdx(currentStatus, d.message);
    for(let i=0;i<5;i++){
      const el = document.getElementById("s"+i);
      el.className = "step" + (i<currentStepIdx ? " done" : (i===currentStepIdx ? " active" : ""));
    }

    document.getElementById("msg").textContent = d.error_message || d.message || "处理中...";
    document.getElementById("curArt").textContent = d.current_article_title ? (`#${d.current_article_index||""} ${d.current_article_title.slice(0,26)}`) : "";

    document.getElementById("kTotal").textContent = d.total_articles || 0;
    document.getElementById("kOk").textContent = d.succeeded_count || 0;
    document.getElementById("kFail").textContent = d.failed_count || 0;
    document.getElementById("kCache").textContent = d.cached_count || 0;

    document.getElementById("btnPause").disabled = terminal || currentStatus==="paused";
    document.getElementById("btnResume").disabled = currentStatus!=="paused";
    document.getElementById("btnStopExport").disabled = terminal;
    document.getElementById("btnCancel").disabled = terminal;

    const diag = document.getElementById("diagBox");
    if(d.diagnostics && d.diagnostics.total_failed > 0){
      diag.style.display = "block";
      diag.innerHTML = `<strong>自愈诊断：</strong>${esc(d.diagnostics.summary)}<div style="margin-top:4px;opacity:.9">${esc(d.diagnostics.recommended_action || "")}</div>`;
    } else {
      diag.style.display = "none";
    }

    const fc = document.getElementById("filesCard");
    if(d.files && d.files.length){
      fc.style.display = "block";
      document.getElementById("outDirHint").textContent = d.output_dir || "";
      document.getElementById("filesList").innerHTML = d.files.map(f=>`
        <div class="file-row">
          <span class="fmt-badge">${esc(f.format_key.toUpperCase())}</span>
          <span class="file-path">${esc(f.file_path)}</span>
          <span class="file-sz">${fmtSize(f.size_bytes)}</span>
          <button class="btn" data-path="${esc(f.file_path)}" onclick="copyText(this.dataset.path, this)">复制路径</button>
        </div>`).join("");
    }

    const logs = d.recent_articles || [];
    const ll = document.getElementById("logList");
    if(logs.length){
      ll.innerHTML = logs.slice().reverse().map(a=>{
        const ok = a.status==="success";
        const cls = ok ? (a.is_cached ? "cache" : "ok") : "err";
        const tag = ok ? (a.is_cached ? "⚡ 缓存" : "✓ 成功") : ("✗ " + (a.error_reason || "失败").slice(0,24));
        return `<div class="log-row"><span class="dot ${cls}"></span><span class="log-idx">#${a.index||""}</span><span class="log-title">${esc(a.title)}</span><span class="log-tag ${cls}">${esc(tag)}</span></div>`;
      }).join("");
    }

    if(!terminal){ pollTimer = setTimeout(poll, 450); }
  }catch(_){ pollTimer = setTimeout(poll, 1200); }
}
poll();
</script>
</body>
</html>
""".replace("__GITHUB__", GITHUB_REPO_URL).replace("__DOCS__", DOCS_SITE_URL)


class ProgressDashboardServer:
    """按需启动的超轻量 127.0.0.1 进度看板服务（daemon 线程，零磁盘占用）。"""

    def __init__(
        self,
        snapshot_provider: Callable[[str], dict[str, Any] | None],
        control_handler: Callable[[str, str], dict[str, Any]],
    ):
        self._snapshot_provider = snapshot_provider
        self._control_handler = control_handler
        self._token = secrets.token_urlsafe(18)
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._port: int | None = None
        self._lock = threading.Lock()

    def ensure_started(self) -> int:
        with self._lock:
            if self._httpd is not None and self._port is not None:
                return self._port

            outer = self

            class _Handler(BaseHTTPRequestHandler):
                def log_message(self, format: str, *args: Any) -> None:
                    # 绝不往 stdout/stderr 刷 HTTP 访问日志（铁律 3）
                    pass

                def _authorized(self, query: dict[str, list[str]]) -> bool:
                    got = (query.get("token") or [""])[0]
                    return bool(got) and secrets.compare_digest(got, outer._token)

                def _send_bytes(self, code: int, body: bytes, content_type: str, cache: str = "no-store") -> None:
                    self.send_response(code)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", cache)
                    self.end_headers()
                    self.wfile.write(body)

                def _send_json(self, code: int, payload: dict[str, Any]) -> None:
                    self._send_bytes(
                        code,
                        json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8",
                    )

                def do_GET(self) -> None:  # noqa: N802
                    parsed = urlsplit(self.path)
                    query = parse_qs(parsed.query)
                    path = parsed.path.rstrip("/")
                    # 静态品牌图标与官网同款 favicon（公开只读 2~5KB，不泄任何任务信息）
                    if path == "/assets/logo-icon.svg" or path == "/favicon.svg":
                        self._send_bytes(HTTPStatus.OK, _load_brand_logo_svg(), "image/svg+xml; charset=utf-8", "public, max-age=3600")
                        return
                    if path == "/favicon-32.png":
                        png = _load_favicon_png()
                        if png:
                            self._send_bytes(HTTPStatus.OK, png, "image/png", "public, max-age=3600")
                            return
                        self._send_bytes(HTTPStatus.OK, _load_brand_logo_svg(), "image/svg+xml; charset=utf-8", "public, max-age=3600")
                        return
                    if not self._authorized(query):
                        self._send_json(HTTPStatus.FORBIDDEN, {"error": "invalid token"})
                        return
                    if path.startswith("/task/"):
                        self._send_bytes(HTTPStatus.OK, _HTML_PAGE.encode("utf-8"), "text/html; charset=utf-8")
                        return
                    if path.startswith("/api/task/"):
                        tid = path.rsplit("/", 1)[-1]
                        snap = outer._snapshot_provider(tid)
                        if snap is None:
                            self._send_json(HTTPStatus.NOT_FOUND, {"error": "task not found"})
                            return
                        self._send_json(HTTPStatus.OK, snap)
                        return
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

                def do_POST(self) -> None:  # noqa: N802
                    parsed = urlsplit(self.path)
                    query = parse_qs(parsed.query)
                    if not self._authorized(query):
                        self._send_json(HTTPStatus.FORBIDDEN, {"error": "invalid token"})
                        return
                    path = parsed.path.rstrip("/")
                    if not path.startswith("/api/control/"):
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
                        return
                    tid = path.rsplit("/", 1)[-1]
                    try:
                        length = min(4096, int(self.headers.get("Content-Length", "0") or "0"))
                        body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                        action = str(body.get("action") or "")
                    except Exception:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "bad json"})
                        return
                    if action == "open_dir":
                        snap = outer._snapshot_provider(tid)
                        out_dir = snap.get("output_dir") if snap else None
                        ok = bool(out_dir) and _open_folder_native(Path(out_dir))
                        self._send_json(
                            HTTPStatus.OK,
                            {"ok": ok, "message": "已打开保存文件夹" if ok else "无法打开保存文件夹"},
                        )
                        return
                    if action not in ("pause", "resume", "stop_and_export", "cancel"):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "unsupported action"})
                        return
                    res = outer._control_handler(tid, action)
                    self._send_json(HTTPStatus.OK, res)

            httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
            httpd.daemon_threads = True
            self._port = int(httpd.server_address[1])
            self._httpd = httpd
            self._thread = threading.Thread(
                target=httpd.serve_forever, name="bd-progress-ui", daemon=True
            )
            self._thread.start()
            logger.info("本机轻量进度看板已启动：127.0.0.1:%d", self._port)
            return self._port

    def task_url(self, task_id: str) -> str:
        port = self.ensure_started()
        return f"http://127.0.0.1:{port}/task/{task_id}?token={self._token}"

    def open_for_task(self, task_id: str, *, auto_open: bool = True) -> str:
        """返回本机可视化进度页 URL；在桌面环境且非测试期时自动打开浏览器标签页。"""
        url = self.task_url(task_id)
        if (
            auto_open
            and sys.platform in ("win32", "darwin")
            and not os.environ.get("PYTEST_CURRENT_TEST")
            and os.environ.get("BLOGDISTILLER_NO_BROWSER_UI", "").strip().lower() not in ("1", "true", "yes")
        ):
            try:
                webbrowser.open(url, new=2)
            except Exception as exc:
                logger.debug("自动打开进度网页失败（忽略，链接仍可手动点击）：%s", exc)
        return url

    def shutdown(self) -> None:
        with self._lock:
            httpd, self._httpd = self._httpd, None
            self._port = None
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass
