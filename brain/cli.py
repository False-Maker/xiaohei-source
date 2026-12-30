"""怎么把 claude 跑起来：用哪个程序、带哪套地址和 Key。大脑和电脑助手都用。"""
import json
import os
import pwd
import shutil
import subprocess
from pathlib import Path


def login_env():
    """WSL 里的助手是 Windows 拉起来的，没走登录那套，PATH、代理、Key 都可能不全。去登录的 shell 里取一份。"""
    shell = pwd.getpwuid(os.getuid()).pw_shell or "/bin/bash"
    try:
        out = subprocess.run([shell, "-lic", r"printf '\0==\0'; env -0"], capture_output=True, stdin=subprocess.DEVNULL, start_new_session=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        out = b""
    got = dict(x.split("=", 1) for x in out.partition(b"\0==\0")[2].decode(errors="replace").split("\0") if "=" in x)
    return with_keys(got or dict(os.environ))


def with_keys(env):
    """带上 Claude Code 设置里的地址和 Key：带 --restricted 的 claude 不会自己去读设置。"""
    try:
        saved = json.loads((Path.home() / ".claude" / "settings.json").read_text(encoding="utf-8")).get("env", {})
    except (OSError, ValueError):
        saved = {}
    saved = {k: str(v) for k, v in saved.items() if k.startswith("ANTHROPIC_")}
    if "ANTHROPIC_AUTH_TOKEN" in saved or "ANTHROPIC_API_KEY" in saved:
        env = {k: v for k, v in env.items() if not k.startswith("ANTHROPIC_")} | saved  # 整套换，不混着用
    return env


def claude_env(proxy=""):
    """地址和 Key 以 Claude Code 自己的设置为准，你在那边换了中转，小黑下次启动 claude 就跟着换。

    不能用启动小黑的那个终端里的：那可能是另一套。小黑的 claude 带 --restricted，不会自己去读设置，所以在这里放进子进程，不落盘。
    """
    env = with_keys({k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")})
    if proxy:
        for k in ("HTTP_PROXY", "HTTPS_PROXY"):
            env.setdefault(k, proxy)
        env.setdefault("NO_PROXY", "localhost,127.0.0.1")
    return env


def find_claude(path=None):
    """先按 PATH 找；不是从终端启动时 PATH 里可能没有，再去 fnm 装 node 的地方找最新的。"""
    exe = shutil.which("claude", path=path)
    if exe:
        return exe
    found = Path.home().glob(".local/share/fnm/node-versions/*/installation/bin/claude")
    return str(max(found, key=lambda p: p.stat().st_mtime, default="")) or None
