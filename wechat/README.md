# 小黑 · 微信机器人

本目录把 **官方一对一私聊** 和 **Windows 群机器人** 放在一起。两个进程共用一套权限和消息规则，各存各的会话、派活记录和待发送队列。

Windows 个人微信只接名单里已核实的群。群提醒和日报只回原群，已绑定用户的私聊和通知仍由官方服务独占。归档只保存脱敏源码和离线用例，不能直接替换运行目录。

| 想了解什么 | 先看这里 |
| --- | --- |
| 微信收到一条消息，怎么判断、回答、派活、等确认、回传文件 | [从收消息到交付](docs/flow.md) |
| 离线测试、配置字段、运行依赖、故障定位与回退 | [环境与维护](docs/operations.md) |
| 哪些文件可以进 Git，怎么核对下一次上传 | [归档边界与检查](docs/privacy.md) |
| Windows 群客户端如何收发 | [接入示例](接入.md#接群与验收) · [监听与回执](WXBot-onekey/SiverWXbot_plus/group_adapter.py) · [独立窗口](WXBot-onekey/SiverWXbot_plus/group_window.py) |
| 没有真实账号或服务，想先看用例 | [私聊假服务](xiaohei-clawbot/tests/fake.py) · [通知与重启](xiaohei-clawbot/tests/test_clawbot.py) · [群路由隔离](WXBot-onekey/SiverWXbot_plus/tests/test_group_route.py) |

## 目录为什么这样放

- [`xiaohei-clawbot/`](xiaohei-clawbot/)：WSL 私聊服务。`clawbot.py` 管理进程与绑定，`ilink.py` 对接微信，`chat.py` 按人排队，`hub.py` 负责调度。它按相对路径加载下面的共用模块，不需要面板登录。
- [`WXBot-onekey/SiverWXbot_plus/`](WXBot-onekey/SiverWXbot_plus/)：`agent_core.py` 管权限、工具和对话，`agent_tasks.py`、`job_asks.py` 管派活和确认，`wx_common.py` 管消息合并、引用和媒体规则。`wxbot_core.py`、`agent_glue.py`、`group_route.py` 负责群入口；`web_server.py` 和 `templates/` 是管理面板。
- [`WXBot-onekey/`](WXBot-onekey/)：群面板发布、备份与回退逻辑及其模拟测试。这里的命令行不执行发布。私聊服务的更新不走这套脚本。
- [`examples/`](examples/)：从字段定义写的空白配置。没有联系人、群、登录或有效接口凭据。

两个目录必须同级。共用模块只有一份，不要各拷一份再分别改。改完共用逻辑要同时验证两端。

## 三分钟内先看一次离线流程

在干净的 Linux / WSL 目录、微信目录下运行。下面两条只需 Python 标准库，不联系微信，不会启停服务：

```bash
python3 -I -B WXBot-onekey/SiverWXbot_plus/tests/test_wx_common.py
python3 -I -B WXBot-onekey/test_golive.py
```

要模拟一条私聊从收到、发给模型、等待确认到收到文件，按[私聊测试步骤](docs/operations.md#私聊离线测试)准备虚拟环境。测试用回环地址、临时目录、假账号和自行生成的附件，不需要填写任何正式配置。

## 这不是可直接覆盖现网的安装包

归档保留两端业务逻辑、面板源码、静态资源、脱敏回归用例及服务定义。真实角色及别名、内部项目、联系人、群和用例中的标识已改成示例；登录、聊天、记忆内容、可执行依赖和历史备份均未携带。提示词中描述的是程序规则，不是实际用户档案。

[电脑助手及云端对话服务](../README.md)与微信端共用角色约定。[群适配](接入.md#接群与验收)提供指定群监听、窗口校验、发送及回执。第三方 SDK、登录材料和授权后端另行准备，管理端没有内置口令。不要将归档版覆盖到运行目录，也不要在有正式登录的同一用户下试开服务。

原项目的[许可文件](WXBot-onekey/SiverWXbot_plus/LICENSE)与[前端依赖清单](WXBot-onekey/SiverWXbot_plus/templates/static/vendor/README.txt)一并保留。第三方组件按各自许可使用。公开快照只包含审过的文件，运行目录和个人数据请留在本机。
