# 群聊/私聊回复模型路由（maibot-reply-model-router）

MaiBot 插件：按群聊 / 私聊为 Maisaka replyer 指定不同模型，另外可为只接受单条 system 的上游合并多条 `SystemMessageItem`。不改 MaiBot 核心代码。

- 插件 ID：`local.reply-model-router`
- 当前版本：**1.0.6**（更新记录见 [CHANGELOG.md](CHANGELOG.md)）
- 依赖：MaiBot SDK 2.20+，宿主 1.4.x

## 怎么用

设置页里两套写法，任选其一：

1. **选择群聊 / 选择用户**（推荐）：点开列表搜索并选中会话，再在下面选「指定群聊使用的模型」。
   选中的 id 由宿主聊天列表给出，所以官方机器人适配器的 32 位 `group_openid` 群、数字群号都能匹配，不用手抄。
2. **按群号 / 按 QQ 号指定模型**（进阶）：逐行添加「模型 + 群号/QQ 号」，适合批量贴号。

优先级：目标选择器 > 逐行列表 > 群聊/私聊默认模型；都没有则跟随 MaiBot 全局 replyer 模型。

## 路径自动识别

插件不写死 `/MaiMBot`：先推断 bot 实例目录（插件 `data_dir` 向上、插件自身目录向上、进程 cwd、
`MAIBOT_BOT_DIR`/`MAIBOT_INSTANCE_DIR`/`MAIBOT_DATA_DIR`/`MAIBOT_HOME`/`MAIBOT_ROOT` 五个环境变量），
再找 `data/MaiBot.db`、`host/model_catalog.toml`、`config/model_catalog.toml`。
找不到数据库时日志会打印完整候选列表，也可以在配置里把 `database_path` 直接填成绝对路径；
找不到模型目录时，模型字段会降级为手动填写，设置页顶部的「模型目录」一栏显示实际读取的路径。

## 配置

平时用 WebUI 的表单就够了；手改 `config.toml` 时是：

```toml
[plugin]
config_version = "1.0.6"
enabled = true
database_path = ""            # 留空自动探测
validate_model = true
merge_system_models = []      # 下拉多选；留空 = 不合并

[routing]
default_group_model = "__follow_global__"    # 跟随全局 replyer 模型
default_private_model = "__follow_global__"  # 跟随全局 replyer 模型
log_selection = true

# 选择器写法：选中的会话统一使用下面的模型
group_targets = []            # [{ platform = "qq", type = "group", id = "群号或 openid", name = "群名" }]
group_model = "__follow_global__"
private_targets = []          # [{ platform = "qq", type = "user", id = "QQ号", name = "昵称" }]
private_model = "__follow_global__"

# 进阶写法：逐行添加
group_models = []             # { model = "模型名", group_id = "群号" }
private_models = []           # { model = "模型名", qq_id = "QQ 号" }
```

> `__follow_global__` 是「跟随全局模型」的占位值，手写 `""` 或省略该键也会被当成它。

逐行写法（等价于 WebUI 里加的每一行）：

```toml
[[routing.group_models]]
model = "glm-5.3-flash"
group_id = "QQ群号"

[[routing.private_models]]
model = "gemini-3.8-flash"
qq_id = "QQ号"
```

优先级：`group_targets` 命中 > `group_models[群号]` > `default_group_model`；私聊同理。留空表示不覆盖全局。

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
- 加载成功：`群聊/私聊回复模型路由已加载 (v1.0.5)`
- 模型目录：设置页「模型目录」一栏显示实际读取的路径；显示「未找到」时模型需手动填写


## 安装

1. 从 [Releases](https://github.com/SmallYii/maibot-reply-model-router/releases) 下载最新 zip；
2. MaiBot WebUI →「插件」→ 上传插件（或解压到 `plugins/maibot-reply-model-router/`）；
3. 重启后日志出现 `群聊/私聊回复模型路由已加载 (v1.0.5)` 即成功，插件设置页可直接下拉选模型。
