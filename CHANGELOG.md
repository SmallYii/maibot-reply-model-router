# 更新日志

## 1.1.0

- 新增熔断与兜底：被动读取 MaiBot 日志里的模型失败事件（不额外消耗 token），某个模型在统计窗口内连续失败达到阈值就熔断一段时间，熔断期间自动改用「兜底模型」；兜底模型选「跟随全局模型」即回落到 MaiBot 全局 replyer 模型列表。
- 解决把某个群钉死在不稳定上游时「一直重试、最终没有回复」的问题：被显式指定的模型在宿主里没有跨模型 failover，只能靠插件事先避让。
- 新增配置项：`fallback_model`（兜底模型）、`failure_threshold`（熔断阈值，默认 2 次）、`failure_window_seconds`（统计窗口，默认 300 秒）、`cooldown_seconds`（熔断时长，默认 300 秒）。
- 熔断只在目标模型上生效：熔断期间命中该模型的会话改用兜底模型，其他模型不受影响；冷却结束自动恢复重试原模型。

## 1.0.6

- 新增「选择群聊 / 选择用户」目标选择器：直接用宿主的聊天列表选会话，不再手抄群号；官方机器人适配器的 32 位 `group_openid` 群也能正确匹配。
- 新增「指定群聊使用的模型」「指定私聊使用的模型」下拉，选中的会话统一用该模型。
- 匹配优先级：目标选择器 → 按群号/QQ 号列表 → 群聊/私聊默认模型；原有列表保留为进阶用法。
- 配置里的模型名若已从模型目录移除，加载时只丢弃该条规则并告警，不再让整个插件加载失败。

## 1.0.5

- 修复换部署目录后「读不到数据库、路由不生效」：不再依赖写死的 `/MaiMBot`，改为先推断 bot 实例目录（插件 `data_dir` 向上、插件自身目录向上、进程 cwd、`MAIBOT_BOT_DIR`/`MAIBOT_INSTANCE_DIR`/`MAIBOT_DATA_DIR`/`MAIBOT_HOME`/`MAIBOT_ROOT` 五个环境变量），再在实例目录下找 `data/MaiBot.db` 与 `host|config/model_catalog.toml`，最后才回退旧绝对路径。
- 找不到数据库时的告警改为打印完整候选列表，并提示可直接在配置里填绝对路径。
- 模型目录探测同步支持 `MAIBOT_BOT_DIR` / `MAIBOT_INSTANCE_DIR` / `MAIBOT_ROOT` 与当前工作目录。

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
