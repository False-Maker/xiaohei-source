# 小黑源码与接入

这套代码把语音设备、微信、对话服务和两台电脑连接起来。可以先在空目录跑模拟测试，接着接入本地语音，再按需启用云端、Windows 和微信。真实账号、模型、证书、项目名单和用户资料由部署者单独准备。

| 入口 | 消息怎么走 | 源码 |
| --- | --- | --- |
| 桌面设备 | 主板发现本地服务，音频经听写转为文字，对话结果转回声音和屏幕动作 | [固件](firmware/UPSTREAM.md) · [语音插件](server/) · [对话服务](brain/brain.py) |
| 电脑任务 | 助手登记项目，接收任务，按发起人返回进度、确认请求和文件 | [Mac](brain/helper.py) · [Windows](brain/pc.py) · [命令行](xiaohei) |
| 微信 | 私聊和群消息分开处理，按账号和项目授权，回复和交付回原会话 | [消息流程](wechat/docs/flow.md) · [配置与测试](wechat/docs/operations.md) · [单人邀请](cloud/join/README.md) |
| 云端 | 网关接入设备，语音服务和对话服务在内部通信，电脑主动连接 | [服务清单](cloud/compose.yml) · [网关](cloud/nginx.conf) |

## 1. 在空目录做离线检查

在新克隆的仓库根目录操作。准备 Python 3.12 和 uv。安装依赖需要软件源。以下测试使用虚构账号和回环服务，无需填写凭据、开麦或绑定微信。

```bash
./setup.sh
uv venv --python 3.12 brain/.venv
uv pip install --python brain/.venv/bin/python -r brain/requirements.txt
brain/.venv/bin/python -B brain/test_asr.py
brain/.venv/bin/python -B brain/test_ears.py
brain/.venv/bin/python -B brain/test_review.py
brain/.venv/bin/python -B brain/test_made.py
python3 -IB wechat/WXBot-onekey/SiverWXbot_plus/tests/test_wx_common.py
python3 -IB wechat/WXBot-onekey/test_golive.py
```

[初始化](setup.sh)只创建缺失的目录和本地文件。重复运行会保留填写过的内容。模板文件留空或保留示例值，实际参数只填在生成的副本中。

## 2. 本地语音与 Mac

使用隔离的系统用户和受信局域网，准备 Docker Desktop、ffmpeg、OpenSSL 和已获授权的 `claude` 命令。实际模型和语音请求可能产生费用。电脑助手会识别本机项目、添加工具钩子、同步记录并维护本机会话。空白项目表仍会触发自动发现，首次启动前请隔离工作资料并备份工具设置。

| 本地文件 | 需要填写的内容 |
| --- | --- |
| `brain/config.json` | 将 `model` 改为已开通的聊天模型，检查代理和端口。首次本地运行无需 `brain_url`。定时整理、自动迭代和历史回顾默认关闭。 |
| `brain/人设.md` | 仅写允许两端共享的通用对话规则。个人资料不应放入会传给群聊的段落。 |
| `brain/others.json` | 保持空表，直到需要授予特定成员单个项目权限。 |
| `server/data/.config.yaml` | 核对听写、音色和对话服务地址。Docker Desktop 通过 `host.docker.internal:8020` 访问宿主机。 |
| `server/models/SenseVoiceSmall/model.pt` | 放入自行取得的本地听写权重。本地语音容器挂载该文件。 |
| `server/data/doubao.key` | 使用豆包语音时填一行服务密钥，权限设为 600。云端听写需要这项。 |

本地聊天使用 [cli.py](brain/cli.py) 读到的授权配置。按需设置容器代理 `XIAOHEI_DOCKER_PROXY`。确认语音服务端口 8000、设备端口 8011 和 UDP 8012 只在受信网络可见。

```bash
./启动.sh
curl --noproxy '*' -fsS http://127.0.0.1:8010/status
./xiaohei 在吗
```

预期助手应答且已连接。失败时查 `logs/brain.log`、`logs/helper.log` 和 `docker compose -f server/docker-compose.yml logs --tail 50 speech`。停止本地助手用 `./停止.sh`，容器状态单独用 `docker compose -f server/docker-compose.yml ps` 核对。

## 3. 连接桌面设备

先按[固件构建](firmware/UPSTREAM.md)生成本机证书并编译，核实目标芯片、引脚和 16 MB 闪存。只插一块目标主板，使用可传输数据的 USB 线。运行 `./firmware/刷机.sh 备份`，把备份镜像和校验文件另存并验证。确认备份可用后才执行 `./firmware/刷机.sh 刷`。

手机连接 `Xiaohei-xxxx` 热点，配置与 Mac 同网段的 2.4 GHz Wi-Fi。确认状态接口的 `devices` 有新报到。说“你好小黑”或按 BOOT 试一次对话。排障用 `./firmware/刷机.sh 日志`。还原时只使用同一块主板的原厂备份，命令为 `./firmware/刷机.sh 还原`。

## 4. 首次迁到独立云主机（可选）

先跑通本地服务。准备独立 Linux 主机、受限 SSH 登录、Docker Compose v2 和 9443 端口。部署脚本会以 root 安装软件、按需配置交换空间并同步和重启容器。先备份两端，避免在已有生产主机上试装。

1. 在服务器 `/opt/xiaohei/cloud/secrets.env` 单独设置 `ANTHROPIC_BASE_URL` 和 `ANTHROPIC_AUTH_TOKEN`，每行一个字段，权限 600。应用配置和设备认证材料由部署脚本准备。
2. 在 Mac 执行 `./cloud/部署.sh root@服务器IPv4`。在云端 `/opt/xiaohei/cloud` 执行 `docker compose ps`，确认 brain、speech、gate 正常，部署脚本握手检查应分别得到 200 和 403。
3. 确认设备在线，执行 `./cloud/切换.sh 上云 root@服务器IPv4`。用 `./xiaohei 在吗` 核对连接。切换会迁移本地状态并修改连接地址，已有云端数据时不要重复初始化。
4. 需要切回本地时先备份当前数据，确认云端可读，再执行 `./cloud/切换.sh 回家 root@服务器IPv4`。不要覆盖后续新增的消息、任务和登录。

## 5. Windows、微信和任务权限（可选）

- 在持有本机签名私钥的 Mac 执行 `./cloud/Win安装包.sh root@服务器IPv4`。首次配对会换发口令。安全传输 `pc/xiaohei-pc.zip`，按 [WSL 安装](pc/INSTALL.md) 和 [维护说明](pc/README.md) 确认两端在线。
- [微信接入](wechat/接入.md)说明共用配置、扫码绑定和回执检查。私聊由官方入口接收。群端保留业务逻辑、模拟适配器和面板源码。Windows 客户端适配、语音解码器和账号授权需要另行准备。
- 电脑执行任务使用独立配置，权限很高。只在专用账号内为可信发起人启用。每端在启动前设置 `XIAOHEI_TASK_MODEL`，并按 [校验逻辑](brain/codex_relay.py) 核对本机已经获准的 HTTPS 中转地址。把去掉末尾斜杠的地址按 UTF-8、无换行计算 SHA-256，将十六进制摘要单独保存为 `~/.config/xiaohei/relay.sha256`，仅本人可写。没有匹配的本机配置时任务会停止。
- [夜间任务](brain/night.py)和[评估工具](夜里/)仅提供代码。启用前自行准备操作说明、记忆整理规则和测试题，分别放在 `夜里/怎么做.md`、`夜里/理记忆.md`、`夜里/考题.json` 和 `夜里/真试题.json`。使用真实模型的评估可能计费。

## 6. 更新和回退

提交前用 `python3 -IB tools/check_source.py` 检查暂存区，再人工核对人名、账号、地址、示例数据和改动范围。运行目录、安装包和部署包都可能含私密信息。代码升级前保存已验证版本，回退时在干净目录重新构建，再单独恢复匹配的证书与本地配置。不要将运行目录复制回源码仓库。
