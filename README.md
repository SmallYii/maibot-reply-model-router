# 群聊/私聊回复模型路由（maibot-reply-model-router）

MaiBot 插件：按群聊 / 私聊为 Maisaka replyer 指定不同模型，另外可为只接受单条 system 的上游合并多条 `SystemMessageItem`。不改 MaiBot 核心代码。

- 插件 ID：`local.reply-model-router`
- 当前版本：**1.0.4**
- 依赖：MaiBot SDK 2.20+，宿主 1.4.x

## 1.0.4 修复：装到别的机器上没有模型下拉

1.0.3 只认 `/MaiMBot/host/model_catalog.toml` 和 `/MaiMBot/config/model_catalog.toml`，
部署目录不一样就读不到模型，下拉框是空的。1.0.4 改为依次尝试：
`MAIBOT_MODEL_CATALOG` 环境变量 → `MAIBOT_HOME` 下的 `host/`、`config/` → 上面两个绝对路径 →
从插件目录逐级向上找 `host/model_catalog.toml` 与 `config/model_catalog.toml`。

读不到目录时不再显示内部占位值，模型字段降级为手动填写；设置页顶部新增只读的「模型目录」一栏，
显示实际读取到的路径，显示「（未找到 model_catalog.toml）」时手动填模型名即可。

## 配置

平时用 WebUI 的表单就够了；手改 `config.toml` 时是：

```toml
[plugin]
config_version = "1.0.4"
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
group_id = "QQ群号"

[[routing.private_models]]
model = "gemini-3.8-flash"
qq_id = "QQ号"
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
- 加载成功：`群聊/私聊回复模型路由已加载 (v1.0.4)`
- 模型目录：设置页「模型目录」一栏显示实际读取的路径；显示「未找到」时模型需手动填写


## 安装

1. 从 [Releases](https://github.com/SmallYii/maibot-reply-model-router/releases) 下载最新 zip；
2. MaiBot WebUI →「插件」→ 上传插件（或解压到 `plugins/maibot-reply-model-router/`）；
3. 重启后日志出现 `群聊/私聊回复模型路由已加载 (v1.0.4)` 即成功，插件设置页可直接下拉选模型。
