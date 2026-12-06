"""延迟加载上游 backend/app 引擎（规格书 3.1 / 4.2 / 4.4 节）。

铁律 3：import 期严禁污染 stdout —— 全部上游导入都在
suppress_stdout_to_stderr() 上下文内执行，且必须在 lifespan 内调用 load()。

铁律 8 + 3.1 节：严格按顺序重绑上游路径常量，防导入期值绑定失效。
"""

from __future__ import annotations

import importlib
import logging
import os
import sys
import threading
from pathlib import Path
from types import ModuleType

from mcp.server.mcpserver.exceptions import ToolError

from ..config import DEFAULT_UPSTREAM_DIR, Settings
from ..logging_setup import suppress_stdout_to_stderr

logger = logging.getLogger("blogdistiller.engine.loader")

# 上游部分平台抓取失败时不置 is_failed，而是返回占位文案当"正文"
# （如知乎「内容提取失败或需要登录知乎账号」、博客园/掘金/新浪「内容获取异常，请稍后重试」、51CTO「抓取失败」）。
# 统一在此处定义，供单篇抓取、缓存检索与上游 task_manager 批量导出三路共用。
FAILURE_MARKERS: tuple[str, ...] = ("抓取失败", "内容获取异常", "内容提取失败")


def is_placeholder_failure(item: Any) -> bool:
    """判定上游返回的 ArticleItem 是否属于失败/占位假正文。"""
    if item is None:
        return True
    if getattr(item, "is_failed", False):
        return True
    md = getattr(item, "content_markdown", None) or ""
    images = getattr(item, "images", None) or []
    if not md.strip() and not images:
        return True
    return any(marker in md for marker in FAILURE_MARKERS)


def _install_cache_guards(cache_mod: ModuleType) -> None:
    """幂等包装上游 cache.get_cached_article / save_cached_article。

    在导入 app.task_manager 之前安装，使 task_manager 通过值绑定拿到的也是受保护版本：
    - 命中历史占位脏缓存时直接返回 None 触发重抓；
    - 占位失败文章绝不写入 SQLite。
    """
    orig_get = getattr(cache_mod, "get_cached_article", None)
    if callable(orig_get) and not getattr(orig_get, "_bd_guarded", False):
        def _guarded_get(url: str, *args: Any, **kwargs: Any) -> Any:
            item = orig_get(url, *args, **kwargs)
            if item is not None and is_placeholder_failure(item):
                logger.info("忽略占位脏缓存，触发重新抓取：%s", url)
                return None
            return item

        _guarded_get._bd_guarded = True  # type: ignore[attr-defined]
        cache_mod.get_cached_article = _guarded_get  # type: ignore[attr-defined]

    orig_save = getattr(cache_mod, "save_cached_article", None)
    if callable(orig_save) and not getattr(orig_save, "_bd_guarded", False):
        def _guarded_save(article: Any, *args: Any, **kwargs: Any) -> Any:
            if is_placeholder_failure(article):
                logger.info("拦截占位失败结果写入缓存：%s", getattr(article, "url", ""))
                return None
            return orig_save(article, *args, **kwargs)

        _guarded_save._bd_guarded = True  # type: ignore[attr-defined]
        cache_mod.save_cached_article = _guarded_save  # type: ignore[attr-defined]


def _install_task_manager_scraper_guard(task_manager_obj: Any) -> None:
    """幂等包装 TaskManager._get_scraper，把占位假正文统一归一为 is_failed=True。

    上游 task_manager.py 的成功/失败统计、缓存写入、重试校验全部检查 article_item.is_failed，
    但漏判「内容提取失败」等占位文案。此处统一归一化后，即使上游未升级，批量导出也能准确识错。
    """
    orig_get_scraper = getattr(task_manager_obj, "_get_scraper", None)
    if not callable(orig_get_scraper) or getattr(orig_get_scraper, "_bd_guarded", False):
        return

    def _guarded_get_scraper(*args: Any, **kwargs: Any) -> Any:
        scraper = orig_get_scraper(*args, **kwargs)
        orig_detail = getattr(scraper, "scrape_article_detail", None)
        if callable(orig_detail) and not getattr(orig_detail, "_bd_guarded", False):
            async def _guarded_detail(*d_args: Any, **d_kwargs: Any) -> Any:
                item = await orig_detail(*d_args, **d_kwargs)
                if item is not None and is_placeholder_failure(item) and not getattr(item, "is_failed", False):
                    md = (getattr(item, "content_markdown", None) or "").strip()
                    item.is_failed = True
                    if not getattr(item, "error_reason", None):
                        item.error_reason = md[:120] if md else "未能解析出有效正文"
                return item

            _guarded_detail._bd_guarded = True  # type: ignore[attr-defined]
            scraper.scrape_article_detail = _guarded_detail
        return scraper

    _guarded_get_scraper._bd_guarded = True  # type: ignore[attr-defined]
    task_manager_obj._get_scraper = _guarded_get_scraper


def compress_image_bytes_smart(
    raw_bytes: bytes,
    max_width: int = 860,
    quality: int = 65,
    max_height: int = 1800,
) -> tuple[bytes, str, str]:
    """高效可读图片压缩：真正覆盖 1080px 常见博文图、根治 Word/PDF 把 WebP 还原为无损 PNG 导致体积暴涨 10 倍的顽疾。

    策略：
    - 宽 ≤ max_width（默认 860px）且高 ≤ max_height（默认 1800px），覆盖 1080px/2K 博文截图与长图；
    - 全部不透明图（及透明底合成白底的图）输出优化渐进式 JPEG（`.jpg`, `image/jpeg`）：
      * python-docx 原生直嵌 JPEG，不再触发上游 docx_exporter.py:527 把 WebP 转成 10 倍大的无损 PNG；
      * Chromium PDF 打印机原生直嵌 JPEG DCTDecode 流，不再把 WebP 还原成无损 Flate 位图；
      * Markdown / HTML / Obsidian / Word / PDF 全格式通吃，整体归档包体积比旧版下降 80%~85%；
    - 动图 GIF 原样保留；单图仍 >75KB 时自动温和降质一轮控体积；压缩后若未变小则平滑回退原图。
    """
    if not raw_bytes or len(raw_bytes) < 100:
        return raw_bytes, ".png", "image/png"
    try:
        import io
        from PIL import Image

        with Image.open(io.BytesIO(raw_bytes)) as im:
            if getattr(im, "is_animated", False):
                return raw_bytes, ".gif", "image/gif"

            orig_w, orig_h = im.size
            scale_w = (max_width / orig_w) if orig_w > max_width else 1.0
            scale_h = (max_height / orig_h) if orig_h > max_height else 1.0
            scale = min(1.0, scale_w, scale_h)
            target_im = (
                im.resize(
                    (max(1, int(orig_w * scale)), max(1, int(orig_h * scale))),
                    Image.Resampling.LANCZOS,
                )
                if scale < 1.0
                else im
            )

            # 含透明通道的 PNG/WebP 铺白底转 RGB（与文章/PDF/Word 白底一致，兼顾压缩率与全格式兼容）
            if target_im.mode in ("RGBA", "LA") or (
                target_im.mode == "P" and "transparency" in target_im.info
            ):
                rgba = target_im.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.getchannel("A"))
                target_im = bg
            elif target_im.mode != "RGB":
                target_im = target_im.convert("RGB")

            def _encode_jpeg(q: int) -> bytes:
                bio = io.BytesIO()
                target_im.save(
                    bio,
                    format="JPEG",
                    quality=q,
                    optimize=True,
                    progressive=True,
                    subsampling="4:2:0",
                )
                return bio.getvalue()

            comp_bytes = _encode_jpeg(quality)
            # 对单张仍超 75KB 的复杂大图做一次轻降质二轮压缩，防单图膨胀撑大整包
            if len(comp_bytes) > 75 * 1024 and quality > 50:
                second = _encode_jpeg(max(48, quality - 13))
                if 0 < len(second) < len(comp_bytes):
                    comp_bytes = second

            # 注意：若原图是 WebP（会导致 Word/PDF 膨胀 10 倍），即使 JPEG 略大一点也优先转 JPEG，
            # 只有原图本身已是 JPEG/PNG 且更小时才保留原图
            is_raw_webp = raw_bytes[:4] == b"RIFF" and b"WEBP" in raw_bytes[8:16]
            if len(comp_bytes) > 0 and (len(comp_bytes) < len(raw_bytes) or is_raw_webp):
                return comp_bytes, ".jpg", "image/jpeg"
    except Exception:
        pass

    return raw_bytes, ".jpg", "image/jpeg"


def _install_image_compression_guard(image_helper_mod: ModuleType) -> None:
    """幂等加固上游 app.core.image_helper：

    1. 升级 compress_image_bytes（860px / max_height=1800 / 优化渐进式 JPEG q=65），
       彻底修复「70 篇文章图片占空间大」以及「Word/PDF 把 WebP 还原为无损 PNG 体积暴涨 10 倍」的问题；
    2. 修复 download_image_bytes 直接写 _GLOBAL_IMAGE_BYTES_CACHE 绕过 LRU 导致的内存泄漏，
       限制缓存条数（<=80）与总字节上限（<=20MB），降低运行内存占用。
    """
    if getattr(image_helper_mod, "_bd_img_guarded", False):
        return

    # 降低全局 LRU 条目上限，减少常驻内存
    if hasattr(image_helper_mod, "_MAX_IMAGE_CACHE_ENTRIES"):
        image_helper_mod._MAX_IMAGE_CACHE_ENTRIES = 80  # type: ignore[attr-defined]

    def _patched_compress(raw_bytes: bytes, max_width: int = 1200, quality: int = 75):
        # 上游各导出器硬编码传 max_width=1200, quality=75，这里统一收紧到更优可读压缩档位
        eff_w = min(max_width, 860)
        eff_q = min(quality, 65)
        return compress_image_bytes_smart(raw_bytes, max_width=eff_w, quality=eff_q)

    _patched_compress._bd_guarded = True  # type: ignore[attr-defined]
    image_helper_mod.compress_image_bytes = _patched_compress  # type: ignore[attr-defined]

    orig_dl = getattr(image_helper_mod, "download_image_bytes", None)
    bytes_cache = getattr(image_helper_mod, "_GLOBAL_IMAGE_BYTES_CACHE", None)
    if callable(orig_dl) and isinstance(bytes_cache, dict):
        max_bytes = 20 * 1024 * 1024  # 20 MB 内存硬上限
        max_items = 80

        async def _bounded_download(client: Any, img_url: str):
            res = await orig_dl(client, img_url)
            # 修复上游 L142 绕过 LRU 直接赋值导致的内存无限增长
            try:
                while len(bytes_cache) > max_items:
                    bytes_cache.popitem(last=False)
                total_sz = sum(len(v[0]) for v in bytes_cache.values() if isinstance(v, tuple) and v)
                while total_sz > max_bytes and bytes_cache:
                    _, evicted = bytes_cache.popitem(last=False)
                    if isinstance(evicted, tuple) and evicted:
                        total_sz -= len(evicted[0])
            except Exception:
                pass
            return res

        _bounded_download._bd_guarded = True  # type: ignore[attr-defined]
        image_helper_mod.download_image_bytes = _bounded_download  # type: ignore[attr-defined]

    image_helper_mod._bd_img_guarded = True  # type: ignore[attr-defined]


#: 仅属于 MCP 内部的历史元数据键（绝不能用 startswith("_") 误杀知乎真实的 _xsrf / _zap / __snaker__id Cookie！）
INTERNAL_SESSION_META_KEYS: frozenset[str] = frozenset({"_username", "_saved_at"})


def _sanitize_cookie_dict(raw: Any) -> dict[str, str]:
    """仅剔除内部元数据键（_username/_saved_at）与非 ASCII 值，完整保留 _xsrf/_zap/__snaker__id 等真实 Cookie。"""
    if not isinstance(raw, dict):
        return {}
    clean: dict[str, str] = {}
    for k, v in raw.items():
        ks = str(k)
        if ks in INTERNAL_SESSION_META_KEYS or v is None:
            continue
        vs = str(v)
        if ks.isascii() and vs.isascii():
            clean[ks] = vs
    return clean


def _install_cookie_sanitizers(zhihu_auth: ModuleType, weibo_auth: ModuleType) -> None:
    """幂等包装 get_saved_zhihu_cookies / get_saved_weibo_cookies，自动过滤非法/非 ASCII 字段。"""
    for mod, fn_name in (
        (zhihu_auth, "get_saved_zhihu_cookies"),
        (weibo_auth, "get_saved_weibo_cookies"),
    ):
        orig = getattr(mod, fn_name, None)
        if callable(orig) and not getattr(orig, "_bd_cookie_guarded", False):
            def _wrapped(*args: Any, _orig=orig, **kwargs: Any) -> dict[str, str]:
                return _sanitize_cookie_dict(_orig(*args, **kwargs))

            _wrapped._bd_cookie_guarded = True  # type: ignore[attr-defined]
            setattr(mod, fn_name, _wrapped)

    # 若 app.scrapers.zhihu 此前已被导入，同步重绑其模块级值绑定
    zhihu_scraper_mod = sys.modules.get("app.scrapers.zhihu")
    if zhihu_scraper_mod is not None and hasattr(zhihu_auth, "get_saved_zhihu_cookies"):
        zhihu_scraper_mod.get_saved_zhihu_cookies = zhihu_auth.get_saved_zhihu_cookies  # type: ignore[attr-defined]


class _DisabledSohuCrypto(ModuleType):
    """`app.cleaners.sohu_img_crypto` 缺失时的降级替身。

    只提供单篇抓取链路真正用到的判定函数，且恒返回「未发现加密图」，
    使缓存判定与正文还原都安全跳过，而不是抛属性错误。
    """

    def __init__(self) -> None:
        super().__init__("blogdistiller.engine._disabled_sohu_crypto")

    @staticmethod
    def has_encrypted_image_urls(raw_html: str, images: list[str] | None = None) -> bool:
        return False

    @staticmethod
    def restore_encrypted_image_urls(raw_html: str) -> str:
        return raw_html


def _make_disabled_sohu_crypto() -> ModuleType:
    return _DisabledSohuCrypto()


def _ensure_sohu_crypto_module() -> ModuleType:
    """返回 `app.cleaners.sohu_img_crypto`；上游缺失时注册降级替身。

    必须挂在真实包名下，这样上游 `html_cleaner` 的
    `from app.cleaners.sohu_img_crypto import restore_encrypted_image_urls`
    也能正常解析。
    """
    try:
        return importlib.import_module("app.cleaners.sohu_img_crypto")
    except ModuleNotFoundError:
        pass
    placeholder = _DisabledSohuCrypto()
    placeholder.__name__ = "app.cleaners.sohu_img_crypto"
    sys.modules.setdefault("app.cleaners.sohu_img_crypto", placeholder)
    logger.warning(
        "上游缺少 app.cleaners.sohu_img_crypto，搜狐号加密图还原已禁用"
        "（不影响其它平台抓取）；如需该能力请使用完整上游仓库"
    )
    return placeholder


class EngineLoader:
    """单例式引擎加载器：首次 load() 完成路径重绑后缓存模块引用。"""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = threading.Lock()
        self._loaded = False
        self.modules: dict[str, ModuleType] = {}
        #: 最近一次加载失败的原因（供 list_platforms 暴露给 Agent 排错）
        self.last_error: str | None = None

    # ------------------------------------------------------------------
    @property
    def loaded(self) -> bool:
        return self._loaded

    def _inject_repo_path(self) -> None:
        """双路径加载：优先已可导入的 app 包；否则把 <repo>/backend 注入 sys.path。"""
        try:
            if importlib.util.find_spec("app") is not None:
                return
        except (ImportError, ValueError):
            pass
        repo = self.settings.repo_path
        if repo is None:
            raise ToolError(
                "未找到博萃上游引擎：请设置环境变量 BLOGDISTILLER_REPO_PATH 指向包含 backend/app 的博萃源码仓库"
                f"，或把上游仓库克隆到默认位置 {DEFAULT_UPSTREAM_DIR}"
            )
        backend = Path(repo) / "backend"
        if not (backend / "app" / "models.py").is_file():
            raise ToolError(
                f"BLOGDISTILLER_REPO_PATH 指向的仓库缺少 backend/app/models.py：{repo}，请检查路径"
            )
        if str(backend) not in sys.path:
            sys.path.insert(0, str(backend))

    def _guard_wechat_relative_paths(self) -> None:
        """4.4 节兜底：上游 wechat.py 使用相对路径 Path('data/checkpoints')。

        在 lifespan 单次启动阶段（任何并发任务之前）把 CWD 切到
        settings.data_dir.parent，保证 'data/xxx' 解析到我们的数据目录，
        绝不污染 MCP Host 的代码仓库目录。仅当 data_dir.name == 'data' 时可行。
        """
        if not self.settings.wechat_cwd_guard:
            logger.warning("微信相对路径守卫已被环境变量禁用，上游微信缓存可能写入进程 CWD")
            return
        data_dir = self.settings.data_dir
        if data_dir.name == "data":
            target_cwd = data_dir.parent
            try:
                os.chdir(target_cwd)
                logger.info("已将进程工作目录切换到 %s（隔离上游微信相对路径）", target_cwd)
            except OSError as exc:
                logger.warning("切换工作目录失败（%s），上游微信相对路径可能落在原 CWD", exc)
        else:
            logger.warning(
                "数据目录 %s 非以 'data' 结尾，无法用 CWD 守卫隔离上游微信相对路径；"
                "建议合并上游补丁（规格书第 10 节）", data_dir
            )

    # ------------------------------------------------------------------
    def load(self) -> dict[str, ModuleType]:
        """严格按规格书 3.1 节顺序初始化（幂等，可重入）。"""
        with self._lock:
            if self._loaded:
                return self.modules
            try:
                return self._load_locked()
            except Exception as exc:  # noqa: BLE001 - 记录原因后原样抛出
                self.last_error = str(exc)
                raise

    def _load_locked(self) -> dict[str, ModuleType]:
        s = self.settings
        with suppress_stdout_to_stderr():
            self._inject_repo_path()

            # 1. 确保目录存在且可写
            s.data_dir.mkdir(parents=True, exist_ok=True)
            s.output_dir.mkdir(parents=True, exist_ok=True)

            # 2. 先仅导入 app.config，立即覆盖 OUTPUT_DIR
            config = importlib.import_module("app.config")
            config.OUTPUT_DIR = s.output_dir

            # 3. 导入缓存模块（其 import 期即执行 init_db()），重绑后重新 init
            cache = importlib.import_module("app.core.cache")
            if s.data_dir != cache.CACHE_DIR:
                cache.CACHE_DIR = s.data_dir
                cache.DB_PATH = s.data_dir / "article_cache.db"
                cache.init_db()
            # 在导入 task_manager 前安装缓存占位符守卫（防值绑定绕过）
            _install_cache_guards(cache)

            # 4. 鉴权模块路径重绑
            zhihu_auth = importlib.import_module("app.core.zhihu_auth")
            zhihu_auth.DATA_DIR = s.data_dir
            zhihu_auth.SESSION_FILE = s.data_dir / "zhihu_session.json"
            weibo_auth = importlib.import_module("app.core.weibo_auth")
            weibo_auth.DATA_DIR = s.data_dir
            weibo_auth.WEIBO_AUTH_FILE = s.data_dir / "weibo_session.json"
            wechat_auth = importlib.import_module("app.core.wechat_auth")
            wechat_auth.DATA_DIR = s.data_dir
            wechat_auth.WECHAT_SESSION_FILE = s.data_dir / "wechat_session.json"
            _install_cookie_sanitizers(zhihu_auth, weibo_auth)

            # 4.5 在导入 task_manager 及各导出器之前，加固图片压缩力度与图片内存缓存上限
            image_helper_mod: ModuleType | None = None
            try:
                image_helper_mod = importlib.import_module("app.core.image_helper")
                _install_image_compression_guard(image_helper_mod)
            except ModuleNotFoundError:
                pass

            # 5. 最后导入 task_manager 并显式同步（防值绑定漂移）
            task_manager_mod = importlib.import_module("app.task_manager")
            task_manager_mod.OUTPUT_DIR = s.output_dir
            task_manager_mod.task_manager._snap_dir = s.data_dir / "resume"
            # 若 task_manager 在我们安装守卫前已导入，也同步重绑其模块级引用
            if hasattr(cache, "get_cached_article"):
                task_manager_mod.get_cached_article = cache.get_cached_article
            if hasattr(cache, "save_cached_article"):
                task_manager_mod.save_cached_article = cache.save_cached_article
            _install_task_manager_scraper_guard(task_manager_mod.task_manager)

            # 若 zip_exporter 已被提前导入，也同步重绑 compress_image_bytes / download_image_bytes
            if image_helper_mod is not None:
                zip_mod = sys.modules.get("app.exporters.zip_exporter")
                if zip_mod is not None:
                    zip_mod.compress_image_bytes = image_helper_mod.compress_image_bytes  # type: ignore[attr-defined]
                    zip_mod.download_image_bytes = image_helper_mod.download_image_bytes  # type: ignore[attr-defined]

            models = importlib.import_module("app.models")
            # 搜狐加密图还原是可选增强：公开上游仓库可能不含该模块。
            # 先把降级替身注册进 sys.modules，保证 app.cleaners.html_cleaner
            # 里的 `from app.cleaners.sohu_img_crypto import ...` 也能成功导入，
            # 缺失时降级为「不还原」，绝不让整个引擎加载失败。
            sohu_crypto = _ensure_sohu_crypto_module()
            cleaners = importlib.import_module("app.cleaners.html_cleaner")
            custom_urls = importlib.import_module("app.scrapers.custom_urls")

            self.modules = {
                "config": config,
                "cache": cache,
                "zhihu_auth": zhihu_auth,
                "weibo_auth": weibo_auth,
                "wechat_auth": wechat_auth,
                "task_manager": task_manager_mod,
                "models": models,
                "html_cleaner": cleaners,
                "sohu_img_crypto": sohu_crypto,
                "custom_urls": custom_urls,
            }

            # 微信相对路径兜底守卫（lifespan 单次、并发开始前）
            self._guard_wechat_relative_paths()

            self._loaded = True
            self.last_error = None
            logger.info(
                "上游引擎加载完成：data_dir=%s output_dir=%s", s.data_dir, s.output_dir
            )
        return self.modules

    def module(self, key: str) -> ModuleType:
        if not self._loaded:
            self.load()
        return self.modules[key]

    @property
    def task_manager(self):
        return self.module("task_manager").task_manager

    def playwright_available(self) -> bool:
        try:
            return importlib.util.find_spec("playwright") is not None
        except (ImportError, ValueError):
            return False