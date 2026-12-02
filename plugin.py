"""按群聊/私聊为 Maisaka replyer 选择模型。

MaiBot 传给 replyer 的 session_id 通常是 chat_sessions.session_id 的哈希，
不是 napcat:GroupMessage:<id>。因此这里会先查 MaiBot 主数据库：
  chat_sessions.session_id -> group_id / user_id
再按群号或 QQ 号匹配配置。

v1.0.2：
  * database_path 留空时自动探测数据库位置（兼容 /MaiMBot/data/MaiBot.db
    与 /MaiMBot/bots/<bot_id>/data/MaiBot.db 两种布局）；
  * 数据库打不开时打 warning（旧版是 debug，问题被吞掉）；
  * 可选在校验模型名是否存在于 host 模型目录，避免把 replyer 指向不存在的模型。

v1.0.3：
  * 配置里的模型字段改为 host 模型目录驱动的下拉，按群号/QQ 号路由改为逐行列表；
  * 兼容旧版 `[routing.group_models]` 表格式配置。

v1.2.0：
  * 配置页拆成「插件设置 → 群聊路由 → 私聊路由 → 兜底与熔断」四个分区；
  * 熔断参数移到 `[fallback]` 段，旧 `[routing]` 段自动迁移。

v1.1.0：
  * 新增模型熔断与兜底：被动读取 MaiBot 日志里的模型失败事件，目标模型在窗口期内
    连续失败就熔断一段时间，期间改用「兜底模型」（或回落到全局 replyer 列表）；
  * 解决把某个群钉死在不稳定上游时「一直重试、最终没有回复」的问题。

Hook: maisaka.replyer.before_request
"""

from __future__ import annotations

import asyncio
import copy
import glob
import logging
import os
import sqlite3
import time
import tomllib
from typing import Any, ClassVar, Dict, List, Optional, Tuple, cast
from pathlib import Path

from maibot_sdk import HookHandler, MaiBotPlugin

from . import config as config_mod
from .config import RouterSettings, resolve_model_name, rules_to_map, targets_to_map
from .health import LogWatcher, ModelHealth

logger = logging.getLogger(__name__)

# 候选数据库位置：先按 bot 实例目录，再退回旧的全局路径。
_DB_GLOBS = (
    "/MaiMBot/bots/*/data/MaiBot.db",
    "/MaiMBot/data/MaiBot.db",
)
_CATALOG_CANDIDATES = (
    "/MaiMBot/host/model_catalog.toml",
    "/MaiMBot/config/model_catalog.toml",
)
# 部署目录不统一时用来兜底的环境变量
_ROOT_ENV_VARS = (
    "MAIBOT_BOT_DIR",
    "MAIBOT_INSTANCE_DIR",
    "MAIBOT_DATA_DIR",
    "MAIBOT_HOME",
    "MAIBOT_ROOT",
)


def _candidate_roots(ctx: Any = None) -> List[str]:
    """列出可能的 bot 实例目录，用于拼 data/MaiBot.db 与 host/model_catalog.toml。

    依次来自：插件运行时授予的 data_dir、插件自身目录（__file__）、进程 cwd、环境变量。
    插件运行器的工作目录就是 bot 实例目录，所以 cwd 这条路最稳。
    """
    roots: List[str] = []

    def add(value: Any) -> None:
        try:
            text = str(Path(value).expanduser().resolve())
        except Exception:
            return
        if text and text != "/" and text not in roots:
            roots.append(text)

    data_dir = None
    try:
        data_dir = Path(ctx.paths.data_dir)  # <bot>/data/plugins/<plugin_id>
    except Exception:
        data_dir = None
    if data_dir is not None:
        for parent in list(data_dir.parents)[:5]:
            add(parent)

    here = Path(__file__).resolve()  # <bot>/plugins/<plugin>/plugin.py
    for parent in list(here.parents)[:5]:
        add(parent)

    try:
        add(Path.cwd())
    except Exception:
        pass

    for name in _ROOT_ENV_VARS:
        value = os.environ.get(name)
        if value:
            add(value)

    return roots


def _dedupe(paths: List[str]) -> List[str]:
    seen: List[str] = []
    for path in paths:
        if path not in seen:
            seen.append(path)
    return seen


def _db_candidates(ctx: Any = None) -> List[str]:
    """数据库候选路径：实例目录下的 data/MaiBot.db，加旧的绝对路径。"""
    candidates: List[str] = []
    for root in _candidate_roots(ctx):
        candidates.append(str(Path(root) / "data" / "MaiBot.db"))
        candidates.append(str(Path(root) / "MaiBot.db"))
    for pattern in _DB_GLOBS:
        candidates.extend(sorted(glob.glob(pattern)))
    return _dedupe(candidates)


def _catalog_candidates(ctx: Any = None) -> List[str]:
    """模型目录候选路径：实例目录下的 host/、config/，加旧的绝对路径。"""
    candidates: List[str] = []
    for root in _candidate_roots(ctx):
        candidates.append(str(Path(root) / "host" / "model_catalog.toml"))
        candidates.append(str(Path(root) / "config" / "model_catalog.toml"))
    candidates.extend(_CATALOG_CANDIDATES)
    return _dedupe(candidates)


class ReplyModelRouterPlugin(MaiBotPlugin):
    config_model: ClassVar[type[RouterSettings]] = RouterSettings

    @classmethod
    def get_config_model(cls) -> type[RouterSettings]:
        """返回配置模型；顺便按模型目录的修改时间刷新下拉选项。

        WebUI 打开配置页、校验配置时宿主都会走这里，因此新增模型后重新打开配置页
        即可看到，不需要重启 MaiBot。

        Returns:
            type[RouterSettings]: 当前生效的配置模型类。
        """
        try:
            config_mod.refresh_models()
        except Exception as exc:  # pragma: no cover - 刷新失败不应影响配置页
            logger.debug("刷新模型下拉选项失败: %s", exc)
        return config_mod.RouterSettings

    # session_id -> (expires_at, kind, key)
    _session_cache: Dict[str, Tuple[float, str, str]] = {}
    # 解析后的数据库路径缓存
    _db_path_cache: ClassVar[Tuple[str, float]] = ("", 0.0)
    # 模型名集合缓存
    _model_cache: ClassVar[Tuple[set, float]] = (set(), 0.0)
    # 只警告一次，避免刷屏
    _warned: ClassVar[set] = set()

    async def on_load(self) -> None:
        logger.info("群聊/私聊回复模型路由已加载 (v1.2.1)")
        self._session_cache = {}
        ReplyModelRouterPlugin._db_path_cache = ("", 0.0)
        ReplyModelRouterPlugin._model_cache = (set(), 0.0)
        ReplyModelRouterPlugin._warned = set()
        self._start_health_monitor()

    async def on_unload(self) -> None:
        self._stop_health_monitor()
        logger.info("群聊/私聊回复模型路由已卸载")

    async def on_config_update(self, scope: str, config_data: Dict[str, object], version: str) -> None:
        self._session_cache = {}
        ReplyModelRouterPlugin._db_path_cache = ("", 0.0)
        ReplyModelRouterPlugin._model_cache = (set(), 0.0)
        self._refresh_health_settings()
        logger.info("群聊/私聊回复模型路由配置已更新 scope=%s version=%s", scope, version)

    # ---------- 熔断/兜底 ----------

    def _start_health_monitor(self) -> None:
        """启动被动健康监控，从日志里识别模型失败。"""
        self._stop_health_monitor()
        self._health = ModelHealth()
        self._refresh_health_settings()
        self._watcher = LogWatcher(self._health, poll_seconds=10.0)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            logger.debug("当前没有事件循环，跳过健康监控启动。")
            return
        self._health_task = loop.create_task(self._watcher.run(self._health_log_dirs))

    def _stop_health_monitor(self) -> None:
        task = getattr(self, "_health_task", None)
        if task is not None and not task.done():
            task.cancel()
        self._health_task = None

    def _refresh_health_settings(self) -> None:
        health: Optional[ModelHealth] = getattr(self, "_health", None)
        if health is None:
            return
        cfg = cast(RouterSettings, self.config)
        health.configure(
            cfg.fallback.failure_threshold,
            cfg.fallback.failure_window_seconds,
            cfg.fallback.cooldown_seconds,
        )

    def _health_log_dirs(self) -> List[str]:
        dirs: List[str] = []
        for root in _candidate_roots(getattr(self, "ctx", None)):
            dirs.append(str(Path(root) / "logs"))
        dirs.extend(["/MaiMBot/logs"])
        return _dedupe(dirs)

    # ---------- 路径解析 ----------

    def _resolve_db_path(self) -> str:
        """返回可用的 MaiBot 主数据库路径；找不到返回空串。"""
        cfg = cast(RouterSettings, self.config)
        configured = str(cfg.plugin.database_path or "").strip()
        if configured and os.path.isfile(configured):
            return configured

        cached_path, cached_at = ReplyModelRouterPlugin._db_path_cache
        now = time.time()
        if cached_path and cached_at > now and os.path.isfile(cached_path):
            return cached_path

        candidates: List[str] = []
        if configured:
            candidates.append(configured)
        candidates.extend(_db_candidates(getattr(self, "ctx", None)))
        candidates = _dedupe(candidates)
        # 多个实例时用最近修改的那个
        existing = [p for p in candidates if os.path.isfile(p)]
        if existing:
            best = max(existing, key=lambda p: os.path.getmtime(p))
            ReplyModelRouterPlugin._db_path_cache = (best, now + 60.0)
            if configured and configured != best:
                if "db-fallback" not in ReplyModelRouterPlugin._warned:
                    ReplyModelRouterPlugin._warned.add("db-fallback")
                    logger.warning(
                        "配置的 MaiBot 数据库路径不存在(%s)，自动改用 %s；建议在插件配置里更新该路径。",
                        configured,
                        best,
                    )
            return best

        if "db-missing" not in ReplyModelRouterPlugin._warned:
            ReplyModelRouterPlugin._warned.add("db-missing")
            logger.warning(
                "未找到 MaiBot 数据库(配置=%r, 候选=%s)，session_id 将无法解析为群号/QQ号，路由不会生效。"
                "已按插件运行目录、插件自身目录、进程 cwd 与环境变量推断实例目录；"
                "仍找不到时请在插件配置里直接填写 MaiBot 主库的绝对路径。",
                configured,
                candidates,
            )
        return ""

    def _known_models(self) -> set:
        """读取 host 模型目录里的模型名集合；读不到返回空集合（视为不校验）。"""
        cached, cached_at = ReplyModelRouterPlugin._model_cache
        now = time.time()
        if cached and cached_at > now:
            return cached
        names: set = set()
        for path in _catalog_candidates(getattr(self, "ctx", None)):
            try:
                with open(path, "rb") as handle:
                    data = tomllib.load(handle)
                for item in data.get("models", []) or []:
                    name = str(item.get("name") or "").strip()
                    if name:
                        names.add(name)
                if names:
                    break
            except Exception:
                continue
        ReplyModelRouterPlugin._model_cache = (names, now + 120.0)
        return names

    # ---------- session 解析 ----------

    @staticmethod
    def _parse_platform_session(session_id: str) -> Tuple[str, str]:
        """兼容 napcat:GroupMessage:123 / napcat:FriendMessage:456。"""
        parts = str(session_id or "").split(":")
        if len(parts) >= 3:
            kind = parts[1].strip().lower()
            key = parts[2].strip()
            if "group" in kind:
                return "group", key
            if "friend" in kind or "private" in kind:
                return "private", key
        return "unknown", ""

    def _lookup_session(self, session_id: str) -> Tuple[str, str]:
        """把哈希 session_id 解析为 (group/private, 群号/QQ号)。"""
        sid = str(session_id or "").strip()
        if not sid:
            return "unknown", ""

        now = time.time()
        cached = self._session_cache.get(sid)
        if cached is not None and cached[0] > now:
            return cached[1], cached[2]

        kind, key = "unknown", ""
        db_path = self._resolve_db_path()
        if db_path:
            try:
                uri = f"file:{db_path}?mode=ro"
                with sqlite3.connect(uri, uri=True, timeout=2.0) as conn:
                    row = conn.execute(
                        "SELECT group_id, user_id FROM chat_sessions WHERE session_id = ? LIMIT 1",
                        (sid,),
                    ).fetchone()
                if row:
                    group_id, user_id = row
                    if group_id:
                        kind, key = "group", str(group_id)
                    elif user_id:
                        kind, key = "private", str(user_id)
            except Exception as exc:
                if "db-error" not in ReplyModelRouterPlugin._warned:
                    ReplyModelRouterPlugin._warned.add("db-error")
                    logger.warning("读取 chat_sessions 失败(%s): %s", db_path, exc)

        if kind == "unknown":
            kind, key = self._parse_platform_session(sid)

        # 成功映射缓存 5 分钟；未映射只缓存 30 秒，避免新会话一直查库。
        ttl = 300.0 if kind != "unknown" else 30.0
        self._session_cache[sid] = (now + ttl, kind, key)
        return kind, key

    def _pick_model(self, session_id: str, current: str) -> Optional[str]:
        cfg = cast(RouterSettings, self.config)
        if not cfg.plugin.enabled:
            return None

        kind, key = self._lookup_session(session_id)
        chosen = ""
        if kind == "group":
            picked = targets_to_map(cfg.group.group_targets, cfg.group.group_model)
            overrides = rules_to_map(cfg.group.group_models, "group_id")
            chosen = str(
                picked.get(key, "")
                or overrides.get(key, "")
                or resolve_model_name(cfg.group.default_group_model)
            ).strip()
        elif kind == "private":
            picked = targets_to_map(cfg.private.private_targets, cfg.private.private_model)
            overrides = rules_to_map(cfg.private.private_models, "qq_id")
            chosen = str(
                picked.get(key, "")
                or overrides.get(key, "")
                or resolve_model_name(cfg.private.default_private_model)
            ).strip()

        if not chosen:
            return None

        health: Optional[ModelHealth] = getattr(self, "_health", None)
        if health is not None and health.is_open(chosen):
            fallback = resolve_model_name(cfg.fallback.fallback_model)
            logger.warning(
                "路由目标模型 %r 处于熔断中（连续失败），改用兜底模型 %r。",
                chosen,
                fallback or "（跟随全局 replyer 模型列表）",
            )
            chosen = fallback

        if not chosen or chosen == str(current or "").strip():
            return None

        if cfg.plugin.validate_model:
            known = self._known_models()
            if known and chosen not in known:
                if "bad-model" not in ReplyModelRouterPlugin._warned:
                    ReplyModelRouterPlugin._warned.add("bad-model")
                    logger.warning(
                        "路由目标模型 %r 不在 host 模型目录中，已跳过改写；请检查插件配置或 model_catalog.toml。",
                        chosen,
                    )
                return None
        return chosen

    @HookHandler(
        "maisaka.replyer.before_request",
        name="route_reply_model",
        description="按群聊/私聊 session 改写 replyer 的 model_name",
        timeout_ms=2000,
    )
    async def route_reply_model(
        self,
        session_id: str = "",
        model_name: str = "",
        **kwargs: Any,
    ) -> Dict[str, Any]:
        try:
            chosen = self._pick_model(session_id, model_name)
        except Exception as exc:  # 配置错误不能阻断聊天
            logger.warning("回复模型路由读取失败，保持全局模型: %s", exc)
            return {"action": "continue"}

        if not chosen:
            cfg = cast(RouterSettings, self.config)
            if cfg.plugin.log_selection:
                kind, key = self._lookup_session(session_id)
                logger.info(
                    "replyer 模型路由未命中: session=%s kind=%s key=%r current=%r",
                    session_id,
                    kind,
                    key,
                    model_name,
                )
            return {"action": "continue"}

        cfg = cast(RouterSettings, self.config)
        if cfg.plugin.log_selection:
            logger.info(
                "replyer 模型路由: session=%s current=%r -> model=%r",
                session_id,
                model_name,
                chosen,
            )
        return {
            "action": "continue",
            "modified_kwargs": {
                **kwargs,
                "session_id": session_id,
                "model_name": chosen,
            },
        }

    @HookHandler(
        "maisaka.replyer.before_model_request",
        name="merge_system_messages",
        description="对只接受单条 system 的模型合并多条 SystemMessageItem",
        timeout_ms=2000,
    )
    async def merge_system_messages(
        self,
        items: List[Dict[str, Any]],
        item_schema_version: int = 1,
        selected_model_name: str = "",
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """把多条 system item 合并到最前面，兼容严格上游。"""
        try:
            cfg = cast(RouterSettings, self.config)
            if not cfg.plugin.enabled:
                return {"action": "continue"}
            target_models = {str(name).strip() for name in cfg.plugin.merge_system_models if str(name).strip()}
            if str(selected_model_name).strip() not in target_models:
                return {"action": "continue"}
            if not isinstance(items, list):
                return {"action": "continue"}

            system_items = [item for item in items if isinstance(item, dict) and item.get("item_type") == "SystemMessageItem"]
            if len(system_items) <= 1:
                return {"action": "continue"}

            merged = copy.deepcopy(system_items[0])
            merged_parts: List[Dict[str, Any]] = []
            for index, item in enumerate(system_items):
                parts = item.get("parts")
                if not isinstance(parts, list):
                    continue
                if index > 0:
                    merged_parts.append({"type": "text", "text": "\n\n"})
                merged_parts.extend(copy.deepcopy(parts))
            merged["parts"] = merged_parts

            new_items = [merged]
            new_items.extend(
                copy.deepcopy(item)
                for item in items
                if not (isinstance(item, dict) and item.get("item_type") == "SystemMessageItem")
            )
            logger.info(
                "replyer system 合并: model=%r system_items=%d -> 1",
                selected_model_name,
                len(system_items),
            )
            return {
                "action": "continue",
                "modified_kwargs": {
                    **kwargs,
                    "items": new_items,
                    "item_schema_version": item_schema_version,
                },
            }
        except Exception as exc:  # 绝不阻断正常聊天
            logger.warning("合并 system 消息失败，保持原请求: %s", exc)
            return {"action": "continue"}


def create_plugin() -> ReplyModelRouterPlugin:
    return ReplyModelRouterPlugin()
