# 群聊/私聊回复模型路由（maibot-reply-model-router）

MaiBot 插件：按群聊 / 私聊为 Maisaka replyer 指定不同模型，另外可为只接受单条 system 的上游合并多条 `SystemMessageItem`。不改 MaiBot 核心代码。

## 怎么用

设置页里两套写法，任选其一：

1. **选择群聊 / 选择用户**（推荐）：点开列表搜索并选中会话，再在下面选「指定群聊使用的模型」。
   选中的 id 由宿主聊天列表给出，所以官方机器人适配器的 32 位 `group_openid` 群、数字群号都能匹配，不用手抄。
2. **按群号 / 按 QQ 号指定模型**（进阶）：逐行添加「模型 + 群号/QQ 号」，适合批量贴号。

优先级：目标选择器 > 逐行列表 > 群聊/私聊默认模型；都没有则跟随 MaiBot 全局 replyer 模型。

## 新增模型后不必重启

模型下拉选项来自宿主模型目录 `model_catalog.toml`。每次打开插件配置页（以及每次保存前的校验），
插件都会比对这份文件的路径、修改时间与大小；文件变了就立刻重建下拉选项。

所以在 WebUI 里加完模型，回到插件设置页刷新一下，就能在新下拉里看到它，选好保存即可生效，
**不需要重启 MaiBot**。

## 路径自动识别

插件不写死 `/MaiMBot`：先推断 bot 实例目录（插件 `data_dir` 向上、插件自身目录向上、进程 cwd、
`MAIBOT_BOT_DIR`/`MAIBOT_INSTANCE_DIR`/`MAIBOT_DATA_DIR`/`MAIBOT_HOME`/`MAIBOT_ROOT` 五个环境变量），
再找 `data/MaiBot.db`、`host/model_catalog.toml`、`config/model_catalog.toml`。
找不到数据库时日志会打印完整候选列表，也可以在配置里把 `database_path` 直接填成绝对路径；
找不到模型目录时，模型字段会降级为手动填写，设置页顶部的「模型目录」一栏显示实际读取的路径。

## 熔断与兜底

被插件显式指定的模型，在 MaiBot 主程序里**没有跨模型 failover**：模型持续报错时只会在自己身上重试到耗尽，然后整条回复失败。插件因此加了被动熔断：

- 从 `<bot>/logs/app_*.log.jsonl` 里读 `llm_models` 的失败事件（`模型 'X' 遇到可重试的HTTP错误…`、`模型 'X' 在遇到 502 错误并用尽重试次数`），只读文件，不额外调用模型、不消耗 token。
- 某个模型在「统计窗口」内失败次数达到「熔断阈值」就进入熔断；熔断期间命中该模型的会话自动改用「兜底模型」（选「跟随全局模型」则回落到 MaiBot 全局 replyer 列表，由宿主自己跨模型顺延）。
- 熔断时长到期后自动放行，重新尝试原模型；失败会再次熔断。所有判定只影响命中该模型的会话。

默认值：阈值 2 次 / 窗口 300 秒 / 熔断 300 秒。需要更快切换时可以把阈值调成 1。

## 配置

设置页按「插件设置 → 群聊路由 → 私聊路由 → 兜底与熔断」四个分区排列；手改 `config.toml` 时是：

```toml
[plugin]
config_version = "1.2.1"
enabled = true
database_path = ""            # 留空自动探测
validate_model = true
merge_system_models = [ "麦麦特调回复", "麦麦特调回复（今日版）" ]  # 只接受单条 system 的上游；留空 = 不合并
log_selection = true

[group]
default_group_model = "__follow_global__"    # 跟随全局 replyer 模型
group_targets = []            # [{ platform = "qq", type = "group", id = "群号或 openid", name = "群名" }]
group_model = "__follow_global__"
group_models = []             # 进阶写法：{ model = "模型名", group_id = "群号" }

[private]
default_private_model = "__follow_global__"  # 跟随全局 replyer 模型
private_targets = []          # [{ platform = "qq", type = "user", id = "QQ号", name = "昵称" }]
private_model = "__follow_global__"
private_models = []           # 进阶写法：{ model = "模型名", qq_id = "QQ 号" }

[fallback]
fallback_model = "__follow_global__"   # 熔断期间改用的模型；跟随全局 = 回落到全局 replyer 列表
failure_threshold = 2                  # 窗口内失败多少次就熔断
failure_window_seconds = 300           # 统计窗口（秒）
cooldown_seconds = 300                 # 熔断时长（秒）
```

> 旧版 `[routing]` 段与放在 `[plugin]` 里的熔断参数会在加载时自动迁移到上面的分区，旧配置不用改。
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
- 加载成功：`群聊/私聊回复模型路由已加载`
- 模型目录：设置页「模型目录」一栏显示实际读取的路径；显示「未找到」时模型需手动填写


## 安装

1. 从 [Releases](https://github.com/SmallYii/maibot-reply-model-router/releases) 下载最新 zip；
2. MaiBot WebUI →「插件」→ 上传插件（或解压到 `plugins/maibot-reply-model-router/`）；
3. 重启后日志出现 `群聊/私聊回复模型路由已加载` 即成功，插件设置页可直接下拉选模型。
