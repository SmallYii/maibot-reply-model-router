# 更新日志

## 1.0.4

- 修复别人安装后「读不到模型、下拉框空白」：模型目录改为多路径探测（`MAIBOT_MODEL_CATALOG` 环境变量 → `MAIBOT_HOME` → `/MaiMBot/host`、`/MaiMBot/config` → 从插件目录逐级向上查找 `host/model_catalog.toml` 与 `config/model_catalog.toml`）。
- 读不到模型目录时不再泄漏内部哨兵值：默认模型显示为空，模型字段降级为手动填写（占位提示「手动填写模型名」）。
- 新增只读诊断项「模型目录」，直接显示实际读取的文件路径，便于排查路径不一致。

## 1.0.3

- 模型字段改为从宿主 `model_catalog.toml` 生成的下拉选项，自动过滤 embedding / rerank 等非对话模型。
- 逐群 / 逐 QQ 配置从裸键值编辑器改为「一行一条」的列表（模型下拉 + 群号/QQ 号输入框）。
- 默认模型改为「跟随全局」，配置内以哨兵值 `__follow_global__` 存储（避免 Radix Select 空 value 导致设置页崩溃）。
- 旧版 `[routing.group_models]` / `[routing.private_models]` 表结构与空串默认值自动迁移。

## 1.0.2

- 修复数据库路径写死导致的失效：改为自动探测 `/MaiMBot/bots/*/data/MaiBot.db`（新布局）与 `/MaiMBot/data/MaiBot.db`（旧布局）。
- 数据库读取异常不再静默走 `debug`，改为告警一次。
- 新增 `validate_model`，改写前校验目标模型是否存在于 host 模型目录。
- 修正 `gemini-3.8-flash | A6` 这类带 provider 后缀的错误模型名。

## 1.0.0

- 首个版本：按群聊 / 私聊为 replyer 指定模型，支持为严格模型合并多条 system 消息。
