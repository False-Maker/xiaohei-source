# 环境与维护

[返回首页](../README.md) · [处理流程](flow.md) · [数据边界](privacy.md)

## 先分清三个环境

1. **归档工作区**：只做阅读、开发和离线回归。使用没有登录记录的独立系统用户或隔离环境。不要把它放进原程序目录，不要复制旧的 `config/`、虚拟环境、打包产物或登录目录来“跑起来”。
2. **原部署环境**：私聊在 WSL 中由用户级 systemd 服务 `xiaohei-clawbot` 托管。群端使用 Windows 运行环境，源码在 WSL。个人号只接已核验的指定群，不处理私聊。两套目录保持同级，私聊程序通过相对路径直接导入共用模块。
3. **外部服务**：本机小助手提供模型、任务路由、通知、确认和其他能力，另有云端对话和执行端。相关源码和接入步骤见[项目首页](../../README.md)。部署时另行准备登录、配置和凭据。请勿用示例身份接真实服务。

## 私聊离线测试

在微信目录，使用 Linux / WSL、Bash、GNU grep、`timeout`、`openssl` 和 Python 3.14（整理时 3.14.4）。`requirements.txt` 记录当时的直接依赖版本，非跨平台锁文件。使用批准的软件源或内部离线包；安装依赖是准备步骤，测试本身不需要外网。

```bash
python3 -m venv xiaohei-clawbot/venv
xiaohei-clawbot/venv/bin/python -m pip install -r xiaohei-clawbot/requirements.txt
PYTHONDONTWRITEBYTECODE=1 xiaohei-clawbot/tests/run.sh
```

- `tests/fake.py` 用本机临时 HTTP 服务模拟微信、CDN、小助手，用假模型提供回答。`tests/base.py` 在临时目录生成虚构账号、任务和队列。`tests/run.sh` 按测试类并行运行，要看到每组 `OK` 且退出码为 0。若只想复查通知：

  ```bash
  (cd xiaohei-clawbot/tests && ../venv/bin/python -B -m unittest test_clawbot.Morning)
  ```

- 私聊测试覆盖扫码冲突、非本人来件、消息重复、补充与引用、附件、点头、重启、通知回执和任务交件。OpenSSL 用于独立核对假附件的往返结果。
- `test_existing_wsl_decoder_with_synthetic_frames` 依赖 WSL 互操作及单独提供的 Windows SILK 解码器。仓库不分发该程序，缺失时这一项会明确跳过。普通语音流程仍用合成数据和模拟解码器测试。不要关闭二进制校验。

## 共用规则、群入口和发布测试

在 WSL 的微信目录可以先用标准库运行三项离线测试。无需启动面板、登录微信或创建正式配置。

```bash
python3 -I -B WXBot-onekey/SiverWXbot_plus/tests/test_wx_common.py
python3 -I -B WXBot-onekey/test_golive.py
python3 -I -B WXBot-onekey/SiverWXbot_plus/tests/test_group_adapter.py
```

第二项测试只使用假进程、临时目录和回环 HTTP 服务。原来需要检查真实备份或真实进程的测试不在归档中。归档的 `上线.py --查` 固定返回停用，仅说明**这份副本**不能拉起个人号，不能当作现网健康检查。

第三项验证群范围、停止、去重、换号、退群和回执。完整群测试需要 Windows Python 3.12、群端 `requirements.txt` 和已经获准使用的 `wechatauto`。其中 `test_group_window` 会运行 SDK 的监听队列，使用模拟消息和窗口，不操作真实微信。请在独立环境的 PowerShell 中运行。

```powershell
Set-Location WXBot-onekey\SiverWXbot_plus
$env:PYTHONNOUSERSITE = '1'
$env:PYTHONUTF8 = '1'
python -B -m unittest discover -s tests -p 'test_*.py'
```

不要把 `python_portable/` 提交到仓库。`test_group_route` 检查陌生窗口、换群、旧账、越界交件与群内消息顺序；`test_live_words` 检查群不领取私聊通知；`test_job_asks` 和 `test_results` 检查确认及结果只回原处。原来直接依赖真实名单、群场合、聊天片段的用例未整批复制。

## 配置契约

以下是对原部署的说明。离线测试不需要把示例复制到 `config/`。部署应先在隔离环境另行评审、发放凭据并验证接口，不得把现网配置提交回来。

| 位置或字段 | 用途与约束 |
| --- | --- |
| `WXBot-onekey/SiverWXbot_plus/config/agent.json` | 两端共用，见[空白样例](../examples/agent.example.json)。`enabled` 不是个人号停用开关，也不是私聊进程总开关。 |
| `people` | 以账号编号为键，值含 `name`、可选 `who`、`can`；每个人的有效显示名必须唯一且适合作文件名。普通成员不填 `who`。例：`{"name":"示例成员","can":["assign","Win小黑/示例项目甲"]}`。授权依据是编号，不能以同名代替。人员权限启动时固定；更改后需要重启对应入口，不能为此启动个人号的私聊进程。 |
| 角色约定 | 归档用 `主角色`（显示 `甲号`）和 `乙号` 两个演示标签。正式部署的 `agent_core.OWNER/AUNT/CALL/ALSO`、称呼及隐私过滤、绑定文件名、服务端 `who` / `to`、发布权限校验须一致。切勿把示例身份套到旧会话，也不要把真实映射写回源文件。 |
| `rooms` | 仅群端使用，键是群编号，`name` 是稳定内部称呼，`scene` 选择场合。`hush`、`night`、`random`、`welcome`、`poster` 影响群内应答策略，不改变权限。样例为空。 |
| `brain` | `url` 是受信本机小助手的 `/v1` 根；`key_file` 只指向仓库外、仅当前用户可读的文件，不能填密钥本身。`notify` 控制通知，`quiet` 控制静默时段。私聊还会按需读取 Windows 系统代理；本机接口不走它。 |
| 同目录 `config.json` | [空白结构](../examples/config.example.json)。`api_index` 是从 0 起的面板默认项；`agent.json` 的 `answer.api` 为 0 时用默认路径，正整数从 1 起。`answer.format=claude` 且 `api=0` 时群端优先借小助手，失败用默认项；普通成员私聊由 `Hub._api` 单独选择相同的主备策略。生产凭据通过本机受限配置提供。 |
| `xiaohei-clawbot/xiaohei-clawbot.service` | 原有用户级服务定义，`%h/projects/…` 是原安装目录，不是克隆路径。不能在原机从归档直接启用，可能操作原服务。`UMask=0077`、进程锁和停止超时要保留。 |

## 外部接口速查

- `GET /v1/character`、`GET /v1/people`：刷新外部人设和认识的人；`POST /v1/person` 是写入。没有本地缓存时不能把空值当权限。
- `POST /v1/chat/completions`：预设角色的私聊。`POST /v1/messages`：普通对话和工具。图文和语音可能离开本机，只接受信地址，不把请求体、授权头或响应另存进 Git。
- `POST /v1/listen`、`POST /v1/make`：语音听写、图片或声音生成。`POST /v1/now`、`/v1/memory`、`/v1/remember`、`/v1/said` 是上下文、检索、记事和回写，入口范围不同，见[处理流程](flow.md)。
- `POST /peer`：和 `/v1` 平级，用 `who`、`give`、`jobs` 等动作查询在线项目、提交、跟踪。`GET /v1/asks` 和 `POST /v1/asks/answer` 用于确认。通知轮询与 `POST /v1/notices/done` 仅由相应入口处理。

## 运维查错与回退

**以下命令只描述已部署实例，不是测试步骤。** 在获准维护的 Windows 电脑上，`systemctl --user is-active xiaohei-clawbot` 查进程；在原安装目录运行 `./clawbot 看` 查各窗口的绑定、状态和积压。输出包含人员信息，不要复制进仓库或工单。`./clawbot 出码 <名字> --不传` 仅本机出码；省略 `--不传` 会尝试将二维码传给 Mac。不要为查错随便出码、解绑或换绑。`退` 会移除登录，不是重启。

| 现象 | 先分辨什么 | 不要做什么 |
| --- | --- | --- |
| 服务在跑但一个窗口不回 | 是否已绑定、是否过期、是否曾由本人先发起、网络与代理是否可达 | 不用另一个人扫码补救 |
| 普通回复正常但通知没到 | `notify`、静默时段、收件人、上下文、待发队列、是否只欠回执 | 不清空队列，不从群端代收或重放正文 |
| 派活失败或结果没回 | 原账号绑定、项目权限、执行端在线、原始回执是否唯一，文件归属和格式是否一致 | 不改收件人，不凭文件名猜路径，不手写交件码 |
| 群端显示停用 | 归档的发布命令固定停用。使用[群适配](../接入.md#接群与验收)时检查授权、账号、锁屏和停用标记。标记的上级目录缺失或不可读也会拒绝启动 | 按仅群版本的维护流程处理，按群编号核实每个指定群都有独立窗口和监听，私聊为零，私人通知只由官方服务领取。不启混合版，不用真群试发 |

私聊服务更新前先在仓库外备份已验证的代码和独立配置，核对没有回复、交件、扫码、确认还在途中。离线通过后再按维护授权换版，重启用户服务并检查状态。失败就恢复前一份兼容的代码和配置；不要拿旧队列覆盖当前队列。私聊凭证、状态和备份按敏感数据单独保管。

群端原发布流程是检查停用状态、汇总待上线说明、离线测试、锁定版本、备份、等发送和确认结束、换版、自检。自动回退只接受已验证的只群版本；旧版会收私聊时应停止，不自动启动。**推送源码不会触发部署。** 将源码仓库归档为只读也不会停止已部署的服务。
