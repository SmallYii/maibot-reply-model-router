"""群聊/私聊回复模型路由配置。

v1.2.1：
  * 新增 `refresh_models()`：WebUI 每次打开插件配置页都会对比模型目录的修改时间，
    目录变了就重建下拉选项，新增/删除模型不必再重启 MaiBot；
  * 「模型目录」诊断项改为动态读取，刷新后立即显示最新路径。

v1.2.0：
  * 配置页拆成四个分区，按「插件设置 → 群聊路由 → 私聊路由 → 兜底与熔断」排列，
    避免所有选项挤在一页；
  * 熔断参数从 `[plugin]` 挪到 `[fallback]`，`[routing]` 段自动迁移到
    `[group]` / `[private]`，旧配置无需手工改动。

v1.1.0：
  * 新增熔断相关配置：`fallback_model`（兜底模型）、`failure_threshold`（熔断阈值）、
    `failure_window_seconds`（统计窗口）、`cooldown_seconds`（熔断时长）；
  * 目标模型连续失败时自动改用兜底模型，避免一直重试同一个模型。

v1.0.6：
  * 新增「选择群聊 / 选择用户」宿主目标选择器：直接选会话，id 由界面的聊天列表给出，
    官方机器人的 openid 群也能匹配（手抄 group_openid 不再必需）；
  * 选中的群聊/私聊统一使用对应的「指定群聊/私聊使用的模型」；原有逐行列表保留为进阶用法；
  * 匹配优先级：目标选择器 > 逐行列表 > 群聊/私聊默认模型。

v1.0.5：
  * 数据库与模型目录改为按「bot 实例目录」推断：插件运行目录、插件自身目录、
    进程 cwd、环境变量（MAIBOT_BOT_DIR / MAIBOT_INSTANCE_DIR / MAIBOT_ROOT 等）都会参与探测，
    不再依赖写死的 /MaiMBot 路径；
  * 找不到数据库时给出完整候选列表，并提示可直接在配置里填写绝对路径。

v1.0.4：
  * 模型目录探测改为多路径（环境变量 / MAIBOT_HOME / 绝对路径 / 从插件目录向上逐级查找），
    解决别人安装后读不到模型、下拉框为空的问题；
  * 读不到目录时不再显示内部哨兵值，模型改为手动填写；
  * 新增只读「模型目录」诊断项，显示实际读取的文件路径。

v1.0.3：
  * 模型字段改为从 host 模型目录（model_catalog.toml）读取的下拉选项，
    不再要求手写模型标识符；
  * 按群号/QQ 号的路由改成「模型 + 账号」的逐行列表，键值含义直观化；
  * 默认模型初始留空，留空即跟随 MaiBot 全局 replyer 模型；
  * 兼容旧版 `[routing.group_models]` / `[routing.private_models]` 表格式配置。
"""

from __future__ import annotations

import importlib
import logging
import os
import sys
import tomllib
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Literal, Mapping, Tuple

from maibot_sdk import Field, PluginConfigBase
from pydantic import model_validator

logger = logging.getLogger(__name__)

_LOCAL_CONFIG = Path(__file__).resolve().parent / "config.toml"
_SKIP_MODEL_TYPES = {"embedding", "image_embedding", "rerank", "vector", "embedding_image"}


def _catalog_paths() -> List[Path]:
    """列出可能的模型目录位置，兼容不同部署形态与 MaiBot 版本。

    顺序：环境变量 → 插件目录逐级向上 → 进程 cwd → 旧的 /MaiMBot 固定路径。
    """
    paths: List[Path] = []

    def add(value: Any) -> None:
        if not value:
            return
        try:
            candidate = Path(str(value)).expanduser()
        except Exception:
            return
        if candidate not in paths:
            paths.append(candidate)

    add(os.environ.get("MAIBOT_MODEL_CATALOG"))
    home = os.environ.get("MAIBOT_HOME")
    if home:
        add(Path(str(home)) / "host" / "model_catalog.toml")
        add(Path(str(home)) / "config" / "model_catalog.toml")
    for name in ("MAIBOT_BOT_DIR", "MAIBOT_INSTANCE_DIR", "MAIBOT_ROOT"):
        value = os.environ.get(name)
        if value:
            add(Path(str(value)) / "host" / "model_catalog.toml")
            add(Path(str(value)) / "config" / "model_catalog.toml")
    here = Path(__file__).resolve().parent
    for parent in [here, *list(here.parents)[:6]]:
        add(parent / "host" / "model_catalog.toml")
        add(parent / "config" / "model_catalog.toml")
    try:
        cwd = Path.cwd()
        add(cwd / "host" / "model_catalog.toml")
        add(cwd / "config" / "model_catalog.toml")
    except Exception:
        pass
    # 最后才回退到旧的固定路径，避免别人的机器上误命中
    add("/MaiMBot/host/model_catalog.toml")
    add("/MaiMBot/config/model_catalog.toml")
    return paths


def _load_catalog() -> Tuple[List[str], str]:
    """返回（可用于回复的模型名列表, 命中的模型目录路径）。"""
    for path in _catalog_paths():
        try:
            with open(path, "rb") as handle:
                data = tomllib.load(handle)
        except Exception:
            continue
        names: List[str] = []
        for item in data.get("models", []) or []:
            if not isinstance(item, Mapping):
                continue
            model_type = str(item.get("model_type") or "").strip().lower()
            if model_type in _SKIP_MODEL_TYPES:
                continue
            name = str(item.get("name") or "").strip()
            if name and name not in names:
                names.append(name)
        if names:
            return names, str(path)
    return [], ""


def _catalog_models() -> List[str]:
    """兼容旧调用：只要模型名。"""
    return _load_catalog()[0]


def _legacy_models() -> List[str]:
    """旧配置里已经写过的模型名，保证升级后仍在下拉里可选。"""
    try:
        with open(_LOCAL_CONFIG, "rb") as handle:
            data = tomllib.load(handle)
    except Exception:
        return []

    found: List[str] = []

    def add(value: Any) -> None:
        text = str(value or "").strip()
        if text and text not in found:
            found.append(text)

    routing = data.get("routing") or {}
    if isinstance(routing, Mapping):
        add(routing.get("default_group_model"))
        add(routing.get("default_private_model"))
        for section in ("group_models", "private_models"):
            table = routing.get(section) or {}
            if isinstance(table, Mapping):
                for value in table.values():
                    add(value)
            elif isinstance(table, list):
                for row in table:
                    if isinstance(row, Mapping):
                        add(row.get("model"))
    plugin = data.get("plugin") or {}
    if isinstance(plugin, Mapping):
        for value in plugin.get("merge_system_models") or []:
            add(value)
    return found


# 前端用的是 Radix Select，选项的 value 不允许为空字符串（否则整页崩），
# 所以“跟随全局”用一个哨兵值表示，保存前再折回空串。
FOLLOW_GLOBAL = "__follow_global__"

_MODEL_CHOICES: Tuple[str, ...]
_MODEL_CHOICES, _CATALOG_SOURCE = _load_catalog()
_MODEL_CHOICES = tuple(_MODEL_CHOICES)
for _extra in _legacy_models():
    if _extra and _extra != FOLLOW_GLOBAL and _extra not in _MODEL_CHOICES:
        _MODEL_CHOICES = _MODEL_CHOICES + (_extra,)

if _MODEL_CHOICES:
    # 下拉选项来自 host 模型目录；读不到目录时退回普通字符串输入。
    ModelName = Literal[_MODEL_CHOICES]  # type: ignore[valid-type]
    DefaultModelName = Literal[(FOLLOW_GLOBAL,) + _MODEL_CHOICES]  # type: ignore[valid-type]
    _FIRST_MODEL = _MODEL_CHOICES[0]
    _DEFAULT_MODEL = FOLLOW_GLOBAL
    _MODEL_PLACEHOLDER = "选择模型"
    _FOLLOW_GLOBAL_HINT = "选「跟随全局模型」即不覆盖 MaiBot 全局 replyer 模型。"
    _FOLLOW_GLOBAL_I18N: Dict[str, Dict[str, str]] = {"zh_CN": {f"choice:{FOLLOW_GLOBAL}": "（跟随全局模型）"}}
    _GROUP_LIST_HINT = "列表为空 = 不按群号覆盖。模型选项来自全局模型目录，不受 replyer 任务模型列表限制，选中即生效。"
    _PRIVATE_LIST_HINT = "列表为空 = 不按 QQ 号覆盖。私聊会话从这里匹配，模型选项同样来自全局模型目录。"
else:  # pragma: no cover - 仅在模型目录缺失时触发
    ModelName = str  # type: ignore[misc,assignment]
    DefaultModelName = str  # type: ignore[misc,assignment]
    _FIRST_MODEL = ""
    _DEFAULT_MODEL = ""
    _MODEL_PLACEHOLDER = "手动填写模型名"
    _FOLLOW_GLOBAL_HINT = "未读取到 MaiBot 模型目录，可直接填写模型名；留空表示不覆盖，跟随全局 replyer 模型。"
    _FOLLOW_GLOBAL_I18N = {}
    _GROUP_LIST_HINT = "列表为空 = 不按群号覆盖。未读取到模型目录，模型请手动填写完整模型名。"
    _PRIVATE_LIST_HINT = "列表为空 = 不按 QQ 号覆盖。未读取到模型目录，模型请手动填写完整模型名。"


_MERGE_DEFAULT_MODELS: Tuple[str, ...] = ("麦麦特调回复", "麦麦特调回复（今日版）")


def _default_merge_models() -> List[str]:
    """默认对「麦麦特调回复」系列合并 system 消息；模型目录里没有的名字自动跳过。"""
    if _MODEL_CHOICES:
        return [name for name in _MERGE_DEFAULT_MODELS if name in _MODEL_CHOICES]
    return list(_MERGE_DEFAULT_MODELS)


_GROUP_SECTION_KEYS = (
    "default_group_model",
    "group_targets",
    "group_model",
    "group_models",
)

_PRIVATE_SECTION_KEYS = (
    "default_private_model",
    "private_targets",
    "private_model",
    "private_models",
)

_FALLBACK_SECTION_KEYS = (
    "fallback_model",
    "failure_threshold",
    "failure_window_seconds",
    "cooldown_seconds",
)


def resolve_model_name(value: Any) -> str:
    """把下拉值还原成真正要用的模型名；「跟随全局」返回空串。"""
    text = str(value or "").strip()
    if not text or text == FOLLOW_GLOBAL or text == "None":
        return ""
    return text


class PluginSettings(PluginConfigBase):
    """插件总开关与运行参数。"""

    __ui_label__: ClassVar[str] = "插件设置"
    __ui_order__: ClassVar[int] = 1

    config_version: str = Field(
        default="1.2.1",
        description="配置版本，请勿手动修改。",
        json_schema_extra={"hidden": True, "disabled": True},
    )

    model_catalog: str = Field(
        default_factory=lambda: _CATALOG_SOURCE or "（未找到 model_catalog.toml）",
        description="插件读取模型下拉选项所用文件的路径，仅供排查。",
        json_schema_extra={
            "label": "模型目录",
            "hint": "模型下拉选项的来源文件。显示「未找到」时说明本机路径与预期不同，此时模型只能手动填写。",
            "disabled": True,
        },
    )

    database_path: str = Field(
        default="",
        description="MaiBot 主数据库路径；留空自动探测实例目录下的 data/MaiBot.db。",
        json_schema_extra={
            "label": "MaiBot 数据库路径",
            "hint": "留空即可。多实例时建议填当前实例的绝对路径，例如 /MaiMBot/bots/<bot_id>/data/MaiBot.db。",
        },
    )

    merge_system_models: List[ModelName] = Field(
        default_factory=_default_merge_models,
        description="对这些模型把多条 SystemMessageItem 合并成一条，兼容只接受单条 system 的上游。",
        json_schema_extra={
            "label": "合并 system 消息的模型",
            "hint": "「麦麦特调回复」与「麦麦特调回复（今日版）」默认已选：这两个上游只接受单条 system，"
            "插件会把多条 system 合并后再发送，不选它们可能报「只能包含一条 system 消息」。"
            "其他模型保持原样；不需要合并时清空即可。",
        },
    )

    enabled: bool = Field(
        default=True,
        description="关闭后完全使用 MaiBot 全局模型，不做任何改写。",
        json_schema_extra={
            "label": "启用路由",
            "hint": "总开关。关闭后本插件不会修改 replyer 的模型选择。",
        },
    )

    validate_model: bool = Field(
        default=True,
        description="改写前校验目标模型名是否存在于 host 模型目录。",
        json_schema_extra={
            "label": "校验模型名",
            "hint": "下拉里的模型都来自 host 模型目录；开启后模型被删除时会跳过改写并打 warning。",
        },
    )

    log_selection: bool = Field(
        default=True,
        description="每次选择模型时写入一行日志，便于排查。",
        json_schema_extra={"label": "记录模型选择日志"},
    )


class GroupModelRule(PluginConfigBase):
    """单个群号使用的模型。"""

    model: ModelName = Field(
        default=_FIRST_MODEL,
        description="该群使用的 replyer 模型。",
        json_schema_extra={"label": "模型", "placeholder": _MODEL_PLACEHOLDER},
    )
    group_id: str = Field(
        default="",
        description="群号。",
        json_schema_extra={"label": "群号", "placeholder": "此处填写QQ群号"},
    )


class PrivateModelRule(PluginConfigBase):
    """单个 QQ 号使用的模型。"""

    model: ModelName = Field(
        default=_FIRST_MODEL,
        description="该私聊使用的 replyer 模型。",
        json_schema_extra={"label": "模型", "placeholder": _MODEL_PLACEHOLDER},
    )
    qq_id: str = Field(
        default="",
        description="QQ 号。",
        json_schema_extra={"label": "QQ 号", "placeholder": "此处填写QQ号"},
    )


class ChatTarget(PluginConfigBase):
    """宿主「选择群聊 / 选择用户」控件保存的目标；id 可能是数字号，也可能是 openid。"""

    platform: str = Field(
        default="",
        description="平台标识，由宿主控件写入。",
        json_schema_extra={"hidden": True},
    )
    type: str = Field(
        default="group",
        description="目标类型：group 或 user。",
        json_schema_extra={"hidden": True},
    )
    id: str = Field(
        default="",
        description="群号 / openid / QQ 号，由宿主控件写入。",
        json_schema_extra={"hidden": True},
    )
    name: str = Field(
        default="",
        description="目标显示名，仅用于界面展示。",
        json_schema_extra={"hidden": True},
    )


class GroupTarget(ChatTarget):
    """群聊目标；type 默认 group，供宿主选择器识别。"""

    type: str = Field(
        default="group",
        description="目标类型：group。",
        json_schema_extra={"hidden": True},
    )


class UserTarget(ChatTarget):
    """用户目标；type 默认 user，供宿主选择器识别。"""

    type: str = Field(
        default="user",
        description="目标类型：user。",
        json_schema_extra={"hidden": True},
    )


def _normalize_model_value(name: str, value: Any) -> Any:
    """把空串或已被删除的模型名折叠成「跟随全局」，并打一次 warning。"""
    text = str(value or "").strip()
    if not text or text == FOLLOW_GLOBAL:
        return _DEFAULT_MODEL
    if _MODEL_CHOICES and text not in _MODEL_CHOICES:
        logger.warning("配置 %s=%r 不在模型目录中（可能已被删除），已回退为%s。", name, text, _DEFAULT_MODEL)
        return _DEFAULT_MODEL
    return text


def _drop_unknown_rules(section: str, rows: Any) -> Any:
    """丢掉逐行规则里模型已不存在的行，避免 Literal 校验导致整份配置加载失败。"""
    if not isinstance(rows, list) or not _MODEL_CHOICES:
        return rows
    kept: List[Any] = []
    for row in rows:
        model_value = row.get("model") if isinstance(row, Mapping) else getattr(row, "model", "")
        if str(model_value or "").strip() in _MODEL_CHOICES:
            kept.append(row)
        else:
            logger.warning("丢弃 %s 中模型不存在的规则：model=%r（模型目录中无此模型）", section, model_value)
    return kept


def _rules_to_mapping(section: str, value: Any) -> Any:
    """把旧版 {key: model} 表转换成逐行列表；已经是列表的原样返回。"""
    if isinstance(value, list):
        return value
    if not isinstance(value, Mapping):
        return value
    key_name = "group_id" if section == "group_models" else "qq_id"
    rows: List[Dict[str, str]] = []
    for key, model in value.items():
        rows.append({key_name: str(key), "model": str(model)})
    return rows


class GroupRoutingSettings(PluginConfigBase):
    """群聊会话使用哪个 replyer 模型。"""

    __ui_label__: ClassVar[str] = "群聊路由"
    __ui_order__: ClassVar[int] = 2

    default_group_model: DefaultModelName = Field(
        default=_DEFAULT_MODEL,
        description="群聊未匹配到具体会话时使用的模型；跟随全局表示不覆盖。",
        json_schema_extra={
            "label": "群聊默认模型",
            "hint": _FOLLOW_GLOBAL_HINT,
            "i18n": _FOLLOW_GLOBAL_I18N,
        },
    )

    group_targets: List[GroupTarget] = Field(
        default_factory=list,
        description="从聊天列表中选择要单独指定模型的群聊，可多选。",
        json_schema_extra={
            "label": "选择群聊",
            "hint": "点开列表搜索并选择群聊（官方机器人的群也能选到，id 可能是 openid）；选好后再填下面的「指定群聊使用的模型」。",
            "x-widget": "target",
        },
    )

    group_model: DefaultModelName = Field(
        default=_DEFAULT_MODEL,
        description="上面选中的群聊统一使用的模型；跟随全局表示不覆盖。",
        json_schema_extra={
            "label": "指定群聊使用的模型",
            "hint": _FOLLOW_GLOBAL_HINT,
            "i18n": _FOLLOW_GLOBAL_I18N,
        },
    )

    group_models: List[GroupModelRule] = Field(
        default_factory=list,
        description="按群号覆盖模型，每行选择模型再填群号。",
        json_schema_extra={
            "label": "按群号指定模型",
            "hint": _GROUP_LIST_HINT,
        },
    )

    @model_validator(mode="before")
    @classmethod
    def _upgrade_legacy_tables(cls, data: Any) -> Any:
        """兼容旧版的表格式逐群配置，并折叠空串与已删除的模型名。"""
        if not isinstance(data, Mapping):
            return data
        upgraded = dict(data)
        if "group_models" in upgraded:
            upgraded["group_models"] = _rules_to_mapping("group_models", upgraded["group_models"])
            upgraded["group_models"] = _drop_unknown_rules("group_models", upgraded["group_models"])
        for name in ("default_group_model", "group_model"):
            if name in upgraded:
                upgraded[name] = _normalize_model_value(name, upgraded[name])
        return upgraded


class PrivateRoutingSettings(PluginConfigBase):
    """私聊会话使用哪个 replyer 模型。"""

    __ui_label__: ClassVar[str] = "私聊路由"
    __ui_order__: ClassVar[int] = 3

    default_private_model: DefaultModelName = Field(
        default=_DEFAULT_MODEL,
        description="私聊未匹配到具体会话时使用的模型；跟随全局表示不覆盖。",
        json_schema_extra={
            "label": "私聊默认模型",
            "hint": _FOLLOW_GLOBAL_HINT,
            "i18n": _FOLLOW_GLOBAL_I18N,
        },
    )

    private_targets: List[UserTarget] = Field(
        default_factory=list,
        description="从用户列表中选择要单独指定模型的私聊，可多选。",
        json_schema_extra={
            "label": "选择用户",
            "hint": "点开列表搜索并选择用户（可选未建立私聊的用户）；选好后再填下面的「指定私聊使用的模型」。",
            "x-widget": "target",
        },
    )

    private_model: DefaultModelName = Field(
        default=_DEFAULT_MODEL,
        description="上面选中的私聊统一使用的模型；跟随全局表示不覆盖。",
        json_schema_extra={
            "label": "指定私聊使用的模型",
            "hint": _FOLLOW_GLOBAL_HINT,
            "i18n": _FOLLOW_GLOBAL_I18N,
        },
    )

    private_models: List[PrivateModelRule] = Field(
        default_factory=list,
        description="按 QQ 号覆盖模型，每行选择模型再填 QQ 号。",
        json_schema_extra={
            "label": "按 QQ 号指定模型",
            "hint": _PRIVATE_LIST_HINT,
        },
    )

    @model_validator(mode="before")
    @classmethod
    def _upgrade_legacy_tables(cls, data: Any) -> Any:
        """兼容旧版的表格式逐 QQ 配置，并折叠空串与已删除的模型名。"""
        if not isinstance(data, Mapping):
            return data
        upgraded = dict(data)
        if "private_models" in upgraded:
            upgraded["private_models"] = _rules_to_mapping("private_models", upgraded["private_models"])
            upgraded["private_models"] = _drop_unknown_rules("private_models", upgraded["private_models"])
        for name in ("default_private_model", "private_model"):
            if name in upgraded:
                upgraded[name] = _normalize_model_value(name, upgraded[name])
        return upgraded


class FallbackSettings(PluginConfigBase):
    """目标模型失败后的熔断与兜底。"""

    __ui_label__: ClassVar[str] = "兜底与熔断"
    __ui_order__: ClassVar[int] = 4

    fallback_model: DefaultModelName = Field(
        default=_DEFAULT_MODEL,
        description="路由目标模型被熔断时改用的模型；跟随全局表示回落到 MaiBot 全局 replyer 模型列表。",
        json_schema_extra={
            "label": "兜底模型",
            "hint": "目标模型在窗口期内失败次数达到阈值后会被熔断，熔断期间改用这里选的模型；选「跟随全局模型」即回落到全局列表。",
            "i18n": _FOLLOW_GLOBAL_I18N,
        },
    )

    failure_threshold: int = Field(
        default=2,
        description="窗口期内累计多少次失败就熔断该模型。",
        json_schema_extra={
            "label": "熔断阈值（失败次数）",
            "hint": "统计窗口内该模型的失败次数达到这个值就熔断。",
        },
    )

    failure_window_seconds: int = Field(
        default=300,
        description="统计失败次数的窗口长度（秒）。",
        json_schema_extra={"label": "统计窗口（秒）", "hint": "只统计最近这段时间内的失败次数。"},
    )

    cooldown_seconds: int = Field(
        default=300,
        description="熔断时长（秒）；到期后自动重试原模型。",
        json_schema_extra={"label": "熔断时长（秒）", "hint": "到期后放行原模型；再次失败会重新熔断。"},
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        upgraded = dict(data)
        if "fallback_model" in upgraded:
            upgraded["fallback_model"] = _normalize_model_value("fallback_model", upgraded["fallback_model"])
        return upgraded


class RouterSettings(PluginConfigBase):
    plugin: PluginSettings = Field(default_factory=PluginSettings)
    group: GroupRoutingSettings = Field(default_factory=GroupRoutingSettings)
    private: PrivateRoutingSettings = Field(default_factory=PrivateRoutingSettings)
    fallback: FallbackSettings = Field(default_factory=FallbackSettings)

    @model_validator(mode="before")
    @classmethod
    def _migrate_sections(cls, data: Any) -> Any:
        """把 v1.1.0 及更早的 `[routing]` 段拆到 group/private/fallback 三段。"""
        if not isinstance(data, Mapping):
            return data
        upgraded = {key: value for key, value in data.items()}

        legacy = upgraded.pop("routing", None)
        if isinstance(legacy, Mapping):
            group_part = dict(upgraded.get("group") or {}) if isinstance(upgraded.get("group"), Mapping) else {}
            private_part = dict(upgraded.get("private") or {}) if isinstance(upgraded.get("private"), Mapping) else {}
            plugin_part = dict(upgraded.get("plugin") or {}) if isinstance(upgraded.get("plugin"), Mapping) else {}
            for key, value in legacy.items():
                if key in _GROUP_SECTION_KEYS:
                    group_part.setdefault(key, value)
                elif key in _PRIVATE_SECTION_KEYS:
                    private_part.setdefault(key, value)
                elif key == "log_selection":
                    plugin_part.setdefault(key, value)
            upgraded["group"] = group_part
            upgraded["private"] = private_part
            upgraded["plugin"] = plugin_part

        # 1.1.0 把熔断参数放在 [plugin] 里，1.2.0 起挪到 [fallback]。
        plugin_part = upgraded.get("plugin")
        if isinstance(plugin_part, Mapping):
            plugin_part = dict(plugin_part)
            fallback_part = dict(upgraded.get("fallback") or {}) if isinstance(upgraded.get("fallback"), Mapping) else {}
            for key in _FALLBACK_SECTION_KEYS:
                if key in plugin_part:
                    fallback_part.setdefault(key, plugin_part.pop(key))
            upgraded["plugin"] = plugin_part
            upgraded["fallback"] = fallback_part
        return upgraded


def _catalog_signature() -> Tuple[str, int, int]:
    """返回模型目录的（路径, mtime_ns, 大小）签名，用于判断下拉选项是否需要重建。"""
    for path in _catalog_paths():
        try:
            stat = path.stat()
        except OSError:
            continue
        return str(path), int(stat.st_mtime_ns), int(stat.st_size)
    return "", 0, 0


_CATALOG_SIGNATURE: Tuple[str, int, int] = _catalog_signature()


def refresh_models(force: bool = False) -> bool:
    """模型目录变化时重建模型下拉选项。

    WebUI 每次打开配置页、校验配置时都会调用一次；签名（路径 + 修改时间 + 大小）没变时
    直接返回，所以新增模型后重新打开配置页即可看到，不需要重启 MaiBot。

    实现方式：配置模型的 Literal 选项在模块导入时就固定了，重新执行本模块（importlib.reload）
    才会按最新目录重建，因此这里只在目录确实变化时 reload 一次。

    Args:
        force: 忽略签名缓存，强制重建。

    Returns:
        bool: 本次是否真的刷新了选项。
    """
    global _CATALOG_SIGNATURE

    signature = _catalog_signature()
    if not force and signature == _CATALOG_SIGNATURE:
        return False

    module = sys.modules.get(__name__)
    if module is None:  # pragma: no cover - 正常导入时不会发生
        return False
    importlib.reload(module)
    logger.info(
        "模型下拉选项已刷新：%d 个模型（来源 %s）",
        len(module._MODEL_CHOICES),
        module._CATALOG_SOURCE or "未找到 model_catalog.toml",
    )
    return True


def targets_to_map(targets: Any, model: Any) -> Dict[str, str]:
    """把「选择群聊 / 选择用户」控件保存的目标列表映射成 {id: 模型}。"""
    mapping: Dict[str, str] = {}
    text_model = str(model or "").strip()
    if not text_model or not isinstance(targets, list):
        return mapping
    for row in targets:
        if isinstance(row, Mapping):
            item_id = row.get("id")
        else:
            item_id = getattr(row, "id", "")
        text_id = str(item_id or "").strip()
        if text_id:
            mapping[text_id] = text_model
    return mapping


def rules_to_map(rules: Any, key_field: str) -> Dict[str, str]:
    """把配置里的逐行列表（或旧版表）归一化成 {群号/QQ号: 模型}。"""
    mapping: Dict[str, str] = {}
    if isinstance(rules, Mapping):
        for key, model in rules.items():
            text_key = str(key or "").strip()
            text_model = str(model or "").strip()
            if text_key and text_model:
                mapping[text_key] = text_model
        return mapping
    if not isinstance(rules, list):
        return mapping
    for row in rules:
        if isinstance(row, Mapping):
            key_value, model_value = row.get(key_field), row.get("model")
        else:
            key_value = getattr(row, key_field, "")
            model_value = getattr(row, "model", "")
        text_key = str(key_value or "").strip()
        text_model = str(model_value or "").strip()
        if text_key and text_model:
            mapping[text_key] = text_model
    return mapping
