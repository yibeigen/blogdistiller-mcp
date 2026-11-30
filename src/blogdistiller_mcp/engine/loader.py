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

from ..config import Settings
from ..logging_setup import suppress_stdout_to_stderr

logger = logging.getLogger("blogdistiller.engine.loader")


class EngineLoader:
    """单例式引擎加载器：首次 load() 完成路径重绑后缓存模块引用。"""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = threading.Lock()
        self._loaded = False
        self.modules: dict[str, ModuleType] = {}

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
                "（默认探测 E:\\Tools\\Web\\下载各个平台）"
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

                # 5. 最后导入 task_manager 并显式同步（防值绑定漂移）
                task_manager_mod = importlib.import_module("app.task_manager")
                task_manager_mod.OUTPUT_DIR = s.output_dir
                task_manager_mod.task_manager._snap_dir = s.data_dir / "resume"

                models = importlib.import_module("app.models")
                cleaners = importlib.import_module("app.cleaners.html_cleaner")
                sohu_crypto = importlib.import_module("app.cleaners.sohu_img_crypto")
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