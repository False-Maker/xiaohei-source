# 小黑 · Xiaohei

小黑把 ESP32-S3 桌面机器人的语音对话、微信消息和电脑任务连在一起。你可以对着设备提问，也可以在微信里让已授权的电脑处理文件。任务进度、确认请求和结果会回到发起会话。

[快速开始](#快速开始) · [系统架构](#系统架构) · [本地部署](#本地部署) · [设备与服务接入](#设备与服务接入) · [常见问题](#常见问题) · [数据与权限](#数据与权限)

| 想做什么 | 从哪里开始 | 需要准备 |
| --- | --- | --- |
| 看消息怎样处理 | [离线测试](#快速开始) | Git、Bash、Python 3.12 |
| 在 Mac 上运行语音服务 | [本地部署](#本地部署) | uv、Docker Desktop、听写模型、已授权的聊天服务 |
| 让机器人开口说话 | [固件构建](firmware/UPSTREAM.md) | 匹配引脚的 ESP32-S3 主板、16 MB 闪存、USB 数据线 |
| 让两台电脑协作 | [云端部署](#云端部署) · [Windows 安装](pc/INSTALL.md) | 独立 Linux 主机、Windows 与 WSL、[电脑任务环境](#电脑任务) |
| 接收微信消息 | [微信接入](wechat/接入.md) · [消息处理流程](wechat/docs/flow.md) | 已配对的 Windows 助手、获准使用的账号 |

> 仓库提供源码、配置模板和模拟测试。真实账号、密钥、证书、模型权重和运行数据由部署者自行准备。[Windows 群适配](wechat/接入.md#接群与验收)提供增量监听、独立窗口收发和回执核对，需自行准备获授权的 SDK 和已就绪的读取对象。Windows SILK 语音解码器也需单独准备。

## 快速开始

在仓库页面复制克隆地址，用 Git 克隆到新目录。以下命令均从仓库根目录执行，除非另有说明。

### 只用 Python 验证消息处理

在 macOS 或 Linux 上运行以下两组测试。测试使用虚构账号、临时目录和本机回环服务，无需登录微信、连接主板或调用真实模型。

```bash
python3 -IB wechat/WXBot-onekey/SiverWXbot_plus/tests/test_wx_common.py
python3 -IB wechat/WXBot-onekey/test_golive.py
```

两组测试都应以 `OK` 结束。第一组验证消息处理规则，第二组模拟群服务发布和回退。只想阅读或验证源码，可以在这里结束。

### 验证语音与对话服务

准备好 uv 和 Python 3.12。安装依赖时需要可用的软件源或本地缓存。

```bash
./setup.sh
uv venv --python 3.12 brain/.venv
uv pip install --python brain/.venv/bin/python -r brain/requirements.txt
```

[初始化脚本](setup.sh)只补齐缺少的目录和本地配置。重复运行会保留已有配置。随后执行以下离线测试。

```bash
brain/.venv/bin/python -B brain/test_asr.py
brain/.venv/bin/python -B brain/test_ears.py
brain/.venv/bin/python -B brain/test_review.py
brain/.venv/bin/python -B brain/test_made.py
```

四个脚本依次验证听写、唤醒、记录回顾和媒体处理，成功时退出码均为 `0`。微信私聊的完整模拟环境和分组测试见[微信测试指南](wechat/docs/operations.md#私聊离线测试)。

## 系统架构

```mermaid
flowchart LR
    Board["ESP32-S3 桌面设备"] <-->|音频| Speech["语音服务"]
    Speech <-->|听写与回复| Brain["对话与任务服务"]
    Board <-->|发现与控制| Brain
    Brain <-->|项目与任务| Mac["Mac 助手"]
    Brain <-->|项目与任务| Win["Windows 助手 · WSL"]
    Win <-->|会话与回执| WeChat["微信私聊与群聊"]
```

[语音插件](server/)负责听写和语音合成。[对话服务](brain/brain.py)管理会话、设备和任务，可在 Mac 或云主机运行。[Mac 助手](brain/helper.py)和 [Windows 助手](brain/pc.py)主动建立连接，在各自的电脑上执行已授权的操作。

例如，用户在微信里提交一个文件处理请求时，[微信入口](wechat/)先核对发起人和项目权限。电脑助手接收任务，遇到需要确认的步骤时，先把问题发回原会话。任务完成后，原会话收到执行结果和可交付的文件。

## 本地部署

> **启动前请先隔离工作资料。** 电脑助手会发现本机项目、同步记录并安装工具钩子。即使项目表为空，也可能自动发现项目。首次试用请使用独立系统账号，备份工具设置。真实模型和语音服务可能产生费用。

### 配置 Mac

完成[快速开始](#快速开始)中的初始化和依赖安装。另需 Docker Desktop、Docker Compose v2、FFmpeg、OpenSSL 和已经授权的 `claude` 命令。聊天服务按 [cli.py](brain/cli.py) 的规则读取本机授权配置。

| 本地路径 | 配置方法 |
| --- | --- |
| `brain/config.json` | 把 `model` 改成已开通的模型名。首次在本机运行时留空 `brain_url` 或省略该字段。参见[配置模板](brain/config.example.json)。 |
| `brain/人设.md` | 写入可在各入口共享的对话规则，避免放入个人资料。参见[通用示例](brain/persona.example.md)。 |
| `brain/others.json` | 初始保持空表，需要授权时按账号和项目配置。参见[权限模板](brain/others.example.json)。 |
| `server/data/.config.yaml` | 检查听写、音色和对话地址。默认由容器访问 `host.docker.internal:8020/chat`。参见[语音模板](server/config.example.yaml)。 |
| `server/models/SenseVoiceSmall/model.pt` | 放入自行取得的本地听写权重。启动容器前确认这是非空文件。 |
| `server/data/doubao.key` | 使用豆包语音时写入一行密钥，将文件权限设为 `600`。云端听写需要此项。 |

需要容器代理时设置 `XIAOHEI_DOCKER_PROXY`。本地模式下，语音服务使用 TCP `8000`，设备控制使用 TCP `8011`，设备发现使用 UDP `8012`。只允许受信局域网访问这些端口。

### 启动与验收

```bash
test -s server/models/SenseVoiceSmall/model.pt && \
  docker compose -f server/docker-compose.yml config -q && \
  echo "模型文件和容器配置检查通过"
```

看到“模型文件和容器配置检查通过”后再启动服务。若没有提示，先检查模型文件的位置和大小。

```bash
./启动.sh
curl --noproxy '*' -fsS http://127.0.0.1:8010/status
./xiaohei 在吗
```

状态接口应返回包含 `devices` 的 JSON，命令行应列出已连接的电脑。尚未接入主板时，`devices` 可以为空。运行 `./xiaohei 帮助` 查看可用命令，运行 `./停止.sh` 停止本机服务和语音容器。

## 设备与服务接入

### 桌面机器人

1. 对照[引脚定义](firmware/xiaohei-bot/config.h)和[板级配置](firmware/xiaohei-bot/config.json)确认硬件型号，再按[固件构建指南](firmware/UPSTREAM.md)生成证书并编译。构建只生成镜像。
2. 只连接一块目标主板。执行 `./firmware/刷机.sh 备份`，在 `firmware/` 内运行 `shasum -a 256 -c backup/sha256.txt`。将原机镜像和校验文件另存，确认备份有效后再从仓库根目录执行 `./firmware/刷机.sh 刷`。
3. 用手机连接 `Xiaohei-xxxx` 热点，配置与 Mac 同网段的 2.4 GHz Wi-Fi。在状态接口的 `devices` 中确认设备已报到，按 BOOT 键或说“你好小黑”测试对话。

需要恢复时，只对原主板执行 `./firmware/刷机.sh 还原`。自定义唤醒词使用 [wake](wake/) 下的工具和自行取得授权的样本。

### 云端部署

以下步骤适用于独立的 Debian 或 Ubuntu 主机。先备份两端。部署脚本通过 SSH 以 root 身份运行，可能安装软件、创建交换空间、同步本地数据并重启容器。请先审阅[打包与部署脚本](cloud/部署.sh)中的文件清单。

1. 准备 SSH、rsync、Docker Compose v2 和 TCP `9443`。在服务器上创建 `/opt/xiaohei/cloud/secrets.env`，分别设置 `ANTHROPIC_BASE_URL` 和 `ANTHROPIC_AUTH_TOKEN`，每行一项，文件权限为 `600`。
2. 在 Mac 上将命令中的 `服务器IPv4` 换成目标地址，执行 `./cloud/部署.sh root@服务器IPv4`。在服务器的 `/opt/xiaohei/cloud` 运行 `docker compose ps`，确认 `brain`、`speech` 和 `gate` 正常。握手检查应对有效口令返回 `200`，对无效口令返回 `403`。
3. 确认设备在线后执行 `./cloud/切换.sh 上云 root@服务器IPv4`。用 `./xiaohei 在吗` 检查电脑连接，再验证设备对话。详见[容器配置](cloud/compose.yml)和[网关配置](cloud/nginx.conf)。

切换会迁移状态并修改连接地址。回到本机前先保全云端新增的数据，再执行 `./cloud/切换.sh 回家 root@服务器IPv4`。不要重复初始化已有数据的主机。

### Windows 与微信

1. **配对电脑。** 在持有签名私钥的 Mac 上运行 `./cloud/Win安装包.sh root@服务器IPv4`。默认操作会换发一次性口令。安全传输 `pc/xiaohei-pc.zip`，按 [WSL 安装指南](pc/INSTALL.md)完成配对。检查 `http://127.0.0.1:18010/status` 中的 `brain` 为 `true`。
2. **绑定私聊。** 按[微信接入指南](wechat/接入.md)创建空白配置、登记账号并由本人扫码。需要邀请其他成员时参考[单人邀请](cloud/join/README.md)。
3. **按需接群。** 群聊和私聊分开处理。先用模拟接口验证未授权用户无法派发任务，再验证结果只回到原会话。按[群适配接入示例](wechat/接入.md#接群与验收)先验证只收，再决定是否启用发送。

### 电脑任务

在每台执行任务的电脑上准备好 `codex` 命令。Windows 端在 WSL 中操作。启动助手前，在助手的运行环境中将 `XIAOHEI_TASK_MODEL` 设为已开通的模型名。

1. 核对本机已授权的 HTTPS 中转地址，去掉末尾斜杠。
2. 按 UTF-8 编码计算地址的 SHA-256，末尾不要加换行。将十六进制摘要保存至 `~/.config/xiaohei/relay.sha256`，只允许本人写入。
3. 先用空白项目验证只读任务。地址不匹配或授权不可用时，[校验程序](brain/codex_relay.py)会停止任务。

[夜间任务](brain/night.py)默认关闭。开启前请准备 `夜里/怎么做.md`、`夜里/理记忆.md`、`夜里/考题.json` 和 `夜里/真试题.json`，并确认[评估工具](夜里/)使用的模型和费用。

## 常见问题

| 现象 | 先检查 |
| --- | --- |
| `8010/status` 无响应 | 确认 `brain/.venv` 已安装依赖，检查 `logs/brain.log` 和 `logs/helper.log`。 |
| 设备在线但没有声音 | 检查模型文件和语音配置，运行 `docker compose -f server/docker-compose.yml logs --tail 50 speech`。 |
| 设备一直未报到 | 检查 Wi-Fi 网段、防火墙和设备发现端口，运行 `./firmware/刷机.sh 日志` 查看串口输出。 |
| Windows 助手显示离线 | 核对证书、服务器地址和口令是否属于同一部署，查看 [Windows 维护说明](pc/README.md)。 |
| 私聊正常但群聊没有回复 | 核对已授权的读取对象、群编号、群开关和独立群窗。群适配默认只收，私聊扫码不会启用群聊。 |

## 数据与权限

- 本地生成的配置、账号绑定、证书、模型、录音、聊天、日志、安装包和备份应单独保管。只给可信账号所需的项目权限。
- 提交前执行 `git diff --cached` 和 `python3 -IB tools/check_source.py`。脚本检查暂存文件的路径、类型和常见敏感信息，还需人工复核注释、示例和测试数据。详见[归档检查](wechat/docs/privacy.md)。
- 升级前保存可用版本和数据备份。回退时在新目录重新构建，配合原部署的证书和配置，避免覆盖新消息或运行状态。

## 第三方组件

固件基于 [xiaozhi-esp32](firmware/UPSTREAM.md) 的固定版本，保留 [MIT 许可](firmware/LICENSE.upstream)。微信群组件保留 [Apache-2.0 许可](wechat/WXBot-onekey/SiverWXbot_plus/LICENSE)。面板资源见[前端依赖清单](wechat/WXBot-onekey/SiverWXbot_plus/templates/static/vendor/README.txt)。这些许可分别适用于对应组件。
