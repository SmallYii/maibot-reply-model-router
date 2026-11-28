"""群聊/私聊回复模型路由配置。

v1.0.3：
  * 模型字段改为从 host 模型目录（model_catalog.toml）读取的下拉选项，
    不再要求手写模型标识符；
  * 按群号/QQ 号的路由改成「模型 + 账号」的逐行列表，键值含义直观化；
  * 默认模型初始留空，留空即跟随 MaiBot 全局 replyer 模型；
  * 兼容旧版 `[routing.group_models]` / `[routing.private_models]` 表格式配置。
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Literal, Mapping, Tuple

from maibot_sdk import Field, PluginConfigBase
from pydantic import model_validator

_CATALOG_CANDIDATES = (
    "/MaiMBot/host/model_catalog.toml",
    "/MaiMBot/config/model_catalog.toml",
)
_LOCAL_CONFIG = Path(__file__).resolve().parent / "config.toml"


def _catalog_models() -> List[str]:
    """读取 host 模型目录里可用于回复的模型名（排除向量/重排模型，保持文件顺序）。"""
    skip_types = {"embedding", "image_embedding", "rerank", "vector", "embedding_image"}
    for path in _CATALOG_CANDIDATES:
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
            if model_type in skip_types:
                continue
            name = str(item.get("name") or "").strip()
            if name and name not in names:
                names.append(name)
        if names:
            return names
    return []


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

_MODEL_CHOICES: Tuple[str, ...] = tuple(_catalog_models())
for _extra in _legacy_models():
    if _extra and _extra != FOLLOW_GLOBAL and _extra not in _MODEL_CHOICES:
        _MODEL_CHOICES = _MODEL_CHOICES + (_extra,)

if _MODEL_CHOICES:
    # 下拉选项来自 host 模型目录；读不到目录时退回普通字符串输入。
    ModelName = Literal[_MODEL_CHOICES]  # type: ignore[valid-type]
    DefaultModelName = Literal[(FOLLOW_GLOBAL,) + _MODEL_CHOICES]  # type: ignore[valid-type]
    _FIRST_MODEL = _MODEL_CHOICES[0]
else:  # pragma: no cover - 仅在模型目录缺失时触发
    ModelName = str  # type: ignore[misc,assignment]
    DefaultModelName = str  # type: ignore[misc,assignment]
    _FIRST_MODEL = ""

_FOLLOW_GLOBAL_HINT = "选「跟随全局模型」即不覆盖 MaiBot 全局 replyer 模型。"
_FOLLOW_GLOBAL_I18N = {"zh_CN": {f"choice:{FOLLOW_GLOBAL}": "（跟随全局模型）"}}


def resolve_model_name(value: Any) -> str:
    """把下拉值还原成真正要用的模型名；「跟随全局」返回空串。"""
    text = str(value or "").strip()
    if not text or text == FOLLOW_GLOBAL or text == "None":
        return ""
    return text


class PluginSettings(PluginConfigBase):
    """插件总开关。"""

    __ui_label__: ClassVar[str] = "插件设置"

    config_version: str = Field(
        default="1.0.3",
        description="配置版本，请勿手动修改。",
        json_schema_extra={"hidden": True, "disabled": True},
    )

    enabled: bool = Field(
        default=True,
        description="关闭后完全使用 MaiBot 全局模型，不做任何改写。",
        json_schema_extra={
            "label": "启用路由",
            "hint": "总开关。关闭后本插件不会修改 replyer 的模型选择。",
        },
    )

    database_path: str = Field(
        default="",
        description="MaiBot 主数据库路径；留空自动探测 /MaiMBot/bots/*/data/MaiBot.db 与 /MaiMBot/data/MaiBot.db。",
        json_schema_extra={
            "label": "MaiBot 数据库路径",
            "hint": "留空即可。多实例时建议填当前实例的绝对路径，例如 /MaiMBot/bots/<bot_id>/data/MaiBot.db。",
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

    merge_system_models: List[ModelName] = Field(
        default_factory=list,
        description="对这些模型把多条 SystemMessageItem 合并成一条，兼容只接受单条 system 的上游。",
        json_schema_extra={
            "label": "合并 system 消息的模型",
            "hint": "留空 = 不合并。只有选中的模型会合并多条 system，其他模型保持原样。",
        },
    )


class GroupModelRule(PluginConfigBase):
    """单个群号使用的模型。"""

    model: ModelName = Field(
        default=_FIRST_MODEL,
        description="该群使用的 replyer 模型。",
        json_schema_extra={"label": "模型", "placeholder": "选择模型"},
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
        json_schema_extra={"label": "模型", "placeholder": "选择模型"},
    )
    qq_id: str = Field(
        default="",
        description="QQ 号。",
        json_schema_extra={"label": "QQ 号", "placeholder": "此处填写QQ号"},
    )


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


class RoutingSettings(PluginConfigBase):
    """按会话选择 replyer 模型。"""

    __ui_label__: ClassVar[str] = "回复模型路由"

    default_group_model: DefaultModelName = Field(
        default=FOLLOW_GLOBAL,
        description="群聊未匹配到具体群号时使用的模型；跟随全局表示不覆盖。",
        json_schema_extra={
            "label": "群聊默认模型",
            "hint": _FOLLOW_GLOBAL_HINT,
            "i18n": _FOLLOW_GLOBAL_I18N,
        },
    )

    default_private_model: DefaultModelName = Field(
        default=FOLLOW_GLOBAL,
        description="私聊未匹配到具体 QQ 号时使用的模型；跟随全局表示不覆盖。",
        json_schema_extra={
            "label": "私聊默认模型",
            "hint": _FOLLOW_GLOBAL_HINT,
            "i18n": _FOLLOW_GLOBAL_I18N,
        },
    )

    group_models: List[GroupModelRule] = Field(
        default_factory=list,
        description="按群号覆盖模型，每行选择模型再填群号。",
        json_schema_extra={
            "label": "按群号指定模型",
            "hint": "列表为空 = 不按群号覆盖。模型选项来自全局模型目录，不受 replyer 任务模型列表限制，选中即生效。",
        },
    )

    private_models: List[PrivateModelRule] = Field(
        default_factory=list,
        description="按 QQ 号覆盖模型，每行选择模型再填 QQ 号。",
        json_schema_extra={
            "label": "按 QQ 号指定模型",
            "hint": "列表为空 = 不按 QQ 号覆盖。私聊会话从这里匹配，模型选项同样来自全局模型目录。",
        },
    )

    log_selection: bool = Field(
        default=True,
        description="每次选择模型时写入一行日志，便于排查。",
        json_schema_extra={"label": "记录模型选择日志"},
    )

    @model_validator(mode="before")
    @classmethod
    def _upgrade_legacy_tables(cls, data: Any) -> Any:
        """兼容 v1.0.2 的 `[routing.group_models]` 表，并把空串折成「跟随全局」。"""
        if not isinstance(data, Mapping):
            return data
        upgraded = dict(data)
        for section in ("group_models", "private_models"):
            if section in upgraded:
                upgraded[section] = _rules_to_mapping(section, upgraded[section])
        for name in ("default_group_model", "default_private_model"):
            if name in upgraded:
                current = upgraded[name]
                if not str(current or "").strip():
                    upgraded[name] = FOLLOW_GLOBAL
        return upgraded


class RouterSettings(PluginConfigBase):
    plugin: PluginSettings = Field(default_factory=PluginSettings)
    routing: RoutingSettings = Field(default_factory=RoutingSettings)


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
