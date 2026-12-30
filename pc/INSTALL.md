# 首次接入 Windows

1. 准备一个单独的 WSL 用户、Python 3.12、venv、OpenSSL 和已授权的聊天工具。检查 Windows 能访问 WSL 的本机端口 18010。安装包中的地址、一次性口令和根证书须来自同一部署。
2. 在该用户的 Linux 主目录内解压安装包，在解压得到的 `xiaohei-pc/` 中执行 `bash install.sh`。安装目录是 `~/xiaohei`。首次配对会消耗一次性口令，再次配对需重新签发。
3. 检查 `~/xiaohei/xiaohei 在吗` 和 `curl --noproxy '*' -fsS http://127.0.0.1:18010/status`。确认连接的是预期服务器，再用 `~/xiaohei/xiaohei 登记 --看看` 核对项目。助手会寻找本机项目、同步资料并安装工作通知钩子，首次接入使用空的独立系统账号。
4. 启动项和计划任务会在 Windows 登录后唤起 WSL。无人登录时的启动任务是可选项，先在 Windows PowerShell 用 `./boot.ps1 -Linux 用户名 -Distro 发行版 -Check` 检查。需要时再去掉 `-Check`。用户和发行版必须与上一步相同。

不要上传安装包、解压目录、配置、日志或运行目录。安装失败先检查 `~/xiaohei/data/log.txt`，对外提供日志前要去掉凭据、账号和项目路径。
