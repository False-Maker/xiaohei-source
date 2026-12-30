#!/bin/bash
# 在 WSL 里装小黑的小助手：bash install.sh。重复运行没关系，登记过的项目和钥匙都留着。
# 往 ~/xiaohei 和 Windows 的“启动”文件夹里放东西，开起来以后在 Claude Code 的设置里加几条报信的钩子；不用 sudo，不碰微信机器人。
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); to=$HOME/xiaohei
port=$(python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))["port"])' "$here/setup.json")

python3 -I -c 'import sys; sys.exit(sys.version_info < (3, 10))' || { echo "Python 太旧，要 3.10 以上：$(python3 --version)"; exit 1; }
[ -x "$to/run.sh" ] && "$to/run.sh" stop || true
umask 077
mkdir -p "$to/data"
[ "$here" = "$to" ] || cp "$here"/*.py "$here"/{run.sh,install.sh,boot.ps1,xiaohei,setup.json,others.json,built.json,version,ca.crt,README.md,INSTALL.md} "$to/"
chmod +x "$to/run.sh" "$to/xiaohei"
[ -f "$to/projects.json" ] || echo '{}' > "$to/projects.json"

if ! "$to/venv/bin/python" -c 'import aiohttp' 2>/dev/null; then
  echo "== 装 Python 的包"
  rm -rf "$to/venv"
  python3 -m venv "$to/venv" || { rm -rf "$to/venv"; echo "缺一个系统包。请在 WSL 里跑：sudo apt update && sudo apt install -y python3-venv ，再重新运行这个脚本"; exit 1; }
  "$to/venv/bin/pip" install -q --disable-pip-version-check -i https://pypi.tuna.tsinghua.edu.cn/simple 'aiohttp>=3.9,<4' \
    || "$to/venv/bin/pip" install -q --disable-pip-version-check 'aiohttp>=3.9,<4'
fi

command -v openssl >/dev/null || echo "注意：没有 openssl，核不了签名，以后不会自己更新。想要就跑：sudo apt install -y openssl"
echo "== 开起来"
ps=$(command -v powershell.exe || echo /mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe)
sys32=$(dirname "$ps")/../..
started=
if [ -n "${WSL_DISTRO_NAME:-}" ] && [ -x "$ps" ]; then
  # 从 Windows 那边拉起来：开机登录就跟着开，而且 WSL 不会因为没开窗口自己睡过去
  startup=$(cd /mnt/c && "$ps" -NoProfile -Command '[Console]::OutputEncoding=[Text.Encoding]::UTF8; [Environment]::GetFolderPath("Startup")' | tr -d '\r\n') || startup=
  if [ -n "$startup" ] && vbs="$(wslpath -u "$startup")/xiaohei.vbs" \
     && printf 'CreateObject("WScript.Shell").Run "wsl.exe -d %s -u %s --exec %s", 0, False\r\n' "$WSL_DISTRO_NAME" "$(id -un)" "$to/run.sh" > "$vbs"; then
    "$to/run.sh" stop >/dev/null || true   # 装的这会儿，下面那个计划任务可能把旧的拉起来了
    (cd /mnt/c && "$sys32/wscript.exe" "$(wslpath -w "$vbs")") && started=1 && echo "开机自启放在：$startup\\xiaohei.vbs"
    # 登录着的时候每 5 分钟再看一眼，没开就拉起来（有锁，重复跑没事）。用电池也跑，不要管理员
    (cd /mnt/c && "$ps" -NoProfile -Command '$ErrorActionPreference = "Stop"
      $v = [Environment]::GetFolderPath("Startup") + "\xiaohei.vbs"
      Register-ScheduledTask -TaskName xiaohei -Force -Action (New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\wscript.exe" -Argument "//B //Nologo `"$v`"") -Trigger (New-ScheduledTaskTrigger -Once -At (Get-Date).Date -RepetitionInterval (New-TimeSpan -Minutes 5)) -Settings (New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 1) -Priority 5) | Out-Null') \
      && echo "每 5 分钟看一眼的计划任务：xiaohei" || echo "计划任务没建成，只剩登录时那一下"
  fi
fi
[ -n "$started" ] || { echo "没放成开机自启（不在 WSL 里，或者被杀毒软件拦了），先只在这儿开着"; (setsid "$to/run.sh" >/dev/null 2>&1 &); }

ok=
for _ in $(seq 60); do
  "$to/venv/bin/python" - "$port" <<'P' && ok=1 && break
import json, sys, urllib.request
try:
    get = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
    sys.exit(not json.load(get(f"http://127.0.0.1:{sys.argv[1]}/status", timeout=2))["brain"])
except OSError:
    sys.exit(1)
P
  sleep 0.5
done
[ -n "$ok" ] || { echo "没连上小黑的大脑，最后几行日志："; tail -8 "$to/data/log.txt"; exit 1; }
echo "连上小黑的大脑了"
if [ -n "$started" ]; then  # 微信机器人在 Windows 那边，得从那边访问得到才行
  (cd /mnt/c && "$sys32/curl.exe" -s --noproxy '*' -m 5 "http://127.0.0.1:$port/status") | grep -q true && echo "从 Windows 那边访问得到" \
    || echo "注意：从 Windows 那边访问不到 127.0.0.1:$port，看 %UserProfile%\\.wslconfig 里 localhostForwarding 是不是关了"
fi
"$to/xiaohei" 在吗 || true
echo "微信端可选连接 http://127.0.0.1:$port/v1 。key_file 指向 $to/data/微信钥匙.txt，勿公开此文件。"
