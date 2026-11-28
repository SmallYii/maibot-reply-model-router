# 群聊/私聊回复模型路由（maibot-reply-model-router）

MaiBot 插件：按群聊 / 私聊为 Maisaka replyer 指定不同模型，另外可为只接受单条 system 的上游合并多条 `SystemMessageItem`。不改 MaiBot 核心代码。

- 插件 ID：`local.reply-model-router`
- 当前版本：**1.0.3**
- 依赖：MaiBot SDK 2.20+，宿主 1.4.x
- 许可证：[MIT](LICENSE)

## v1.0.3 改了什么（配置界面体验）

1. **模型改成下拉选择**：配置文件里的模型字段现在会从宿主 `model_catalog.toml`
   自动生成选项，WebUI 里直接下拉选，不用再手打模型标识符（打错了只会在运行期告警）。
   embedding / rerank 这类非对话模型不会出现在下拉里。
2. **逐群 / 逐 QQ 改成一行一条的列表**：以前是 `键名/值` 的裸键值编辑器
   （要自己填 `"群号" = "模型名"`），现在是列表，每行两个框——
   **模型**（下拉）和 **群号**（或 **QQ 号**）。看不懂 TOML 也能配。
3. **默认模型默认为「跟随全局」**：`default_group_model` / `default_private_model`
   在配置里存为 `__follow_global__`，WebUI 下拉里显示为「（跟随全局模型）」。
   选它 = 不改写，行为等价于关掉这一层覆盖。
   （说明：MaiBot 前端用的 Radix Select 不允许 `value` 为空字符串，直接放一个空选项
   会让整个插件设置页崩掉，所以这里用哨兵值，插件读取时再折回空串。）
4. 升级兼容：旧版 `[routing.group_models]` 表 / `[routing.private_models]` 表
   在读取时会被自动转成新列表结构；旧配置里的空串默认值也会自动折成
   `__follow_global__`，不用手工改配置。

## v1.0.2 修复了什么

1. **数据库路径自动探测**（这就是之前“失效”的根因）
   MaiBot 把主库从 `/MaiMBot/data/MaiBot.db` 换成了按实例存放的
   `/MaiMBot/bots/<bot_id>/data/MaiBot.db`。旧版把路径写死成前者，sqlite 打不开 →
   `session_id` 解析不出群号 → 每条消息都 `kind=unknown` → 路由静默不生效。
   现在 `database_path` 留空即自动按 `/MaiMBot/bots/*/data/MaiBot.db` →
   `/MaiMBot/data/MaiBot.db` 顺序探测，多个实例时取最近修改的那个。
2. **数据库打不开不再静默**
   旧版用 `logger.debug`，日志里看不到；现在打 `warning` 且只打一次。
3. **模型名校验**
   新增 `validate_model`（默认开）。改写前会读 host 的 `model_catalog.toml`，
   目标模型不存在时只告警并跳过改写，而不是让 replyer 拿着一个不存在的模型名去请求。
4. 默认值修正：`gemini-3.8-flash | A6` 这种带 provider 后缀的写法在模型目录里
   并不存在（目录里叫 `gemini-3.8-flash`），已改正。

## 配置

平时用 WebUI 的表单就够了；手改 `config.toml` 时是：

```toml
[plugin]
config_version = "1.0.3"
enabled = true
database_path = ""            # 留空自动探测
validate_model = true
merge_system_models = []      # 下拉多选；留空 = 不合并

[routing]
default_group_model = "__follow_global__"    # 跟随全局 replyer 模型
default_private_model = "__follow_global__"  # 跟随全局 replyer 模型
log_selection = true
group_models = []             # 逐行添加：{ model = "模型名", group_id = "群号" }
private_models = []           # 逐行添加：{ model = "模型名", qq_id = "QQ 号" }
```

> `__follow_global__` 是「跟随全局模型」的占位值，手写 `""` 或省略该键也会被当成它。

逐行写法（等价于 WebUI 里加的每一行）：

```toml
[[routing.group_models]]
model = "glm-5.3-flash"
group_id = "1015610655"

[[routing.private_models]]
model = "gemini-3.8-flash"
qq_id = "3395089589"
```

优先级：`group_models[群号]` > `default_group_model`；私聊同理。留空表示不覆盖全局。

## Hook

| Hook | 作用 |
|---|---|
| `maisaka.replyer.before_request` | 把 `model_name` 改写为按会话选中的模型 |
| `maisaka.replyer.before_model_request` | 对 `merge_system_models` 里的模型合并多条 system |

宿主调用 `before_request` 时 `model_name` 恒为空串（这是正常现象，不是 bug），
插件在返回的 `modified_kwargs.model_name` 里塞入目标模型即可生效。

## 排查

日志关键字：

- 生效：`replyer 模型路由: session=... current='' -> model='xxx'`
- 未命中：`replyer 模型路由未命中: session=... kind=group key='123456'`
- 库找不到：`未找到 MaiBot 数据库(...)` → 检查 `database_path` 或 bot 实例目录
- 模型名错：`路由目标模型 'xxx' 不在 host 模型目录中` → 对照 `model_catalog.toml`
- 加载成功：`群聊/私聊回复模型路由已加载 (v1.0.3)`

> 注意：备份旧插件目录时不要放在 `plugins/` 下面，MaiBot 会把它当成第二个插件扫描，
> 触发「检测到重复插件 ID，已阻止加载」。备份移到 `plugins/` 之外即可。

## 安装

1. 从 [Releases](https://github.com/SmallYii/maibot-reply-model-router/releases) 下载最新 zip；
2. MaiBot WebUI →「插件」→ 上传插件（或解压到 `plugins/maibot-reply-model-router/`）；
3. 重启后日志出现 `群聊/私聊回复模型路由已加载 (v1.0.3)` 即成功，插件设置页可直接下拉选模型。

## 许可证

[MIT](LICENSE) © 2026 SmallYii
