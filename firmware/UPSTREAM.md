# 固件依赖与本地构建

板型 `xiaohei-bot` 面向 ESP32-S3。引脚和闪存布局见 [config.h](xiaohei-bot/config.h) 和 [config.json](xiaohei-bot/config.json)。先核对硬件，其他板子需要对应的板级实现。

[构建脚本](build.sh) 从公开仓库 `78/xiaozhi-esp32` 读取固定提交 `caf76ef1b4d2f449da0a525ee3cacde3b103c429`，在临时目录复制 [板级代码](xiaohei-bot/) 并应用 [补丁](patch.py)。[上游许可](LICENSE.upstream)随源码保留。已有该版本时可指定 `XIAOHEI_UPSTREAM` 为本地 Git 仓库的绝对路径。首次下载后缓存于 `firmware/.upstream`。设备提示音使用上游默认资源。

在项目根目录运行。编译工具使用 Docker 镜像 `espressif/idf:release-v6.1`。首次构建还会获取组件。如有需要，设置 `XIAOHEI_DOCKER_PROXY` 为容器能访问的代理地址。构建缓存卷是 `xiaohei-source-build`。

```bash
./cloud/证书.sh
XIAOHEI_CHECK_ONLY=1 ./firmware/build.sh
./firmware/build.sh
```

检查输出的 `firmware/out/flash_args` 和各分区文件。合并镜像为 `xiaohei.bin`，设备更新使用 `xiaozhi.bin`。命令不执行刷机。证书在本机生成，重新生成根密钥会改变信任关系。

默认由通用命令词识别“你好小黑”。独立唤醒模型可选。训练工具在 [wake](../wake/)。录音前取得参与人同意，再按需设置 `XIAOHEI_DEVICE` 和 `XIAOHEI_SSH`，并在本机复制 `wake/labels.example.json` 为 `wake/labels.json`。训练项为每次喊声的起止秒数，测试项为起始秒数。训练集、验证集、环境噪声各自分开。噪声录音文件名以 `noise-` 开头。使用匹配的工具链和自己的样本训练后，执行 `python3 wake/进固件.py 模型路径` 生成本地头文件，重新构建。录音、标注、模型、环境噪声和生成的头文件均不提交。
