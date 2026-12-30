"""用嘴控制这台 Mac，只有四样：锁屏、打开应用、调电脑音量、跑主人登记过的快捷指令。

故意没有关机、退出应用、打字、动文件：旁边的人说话小黑也听得见，只放开做错了也没什么损失的。
"""
import asyncio
import re
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

DIRS = ["/Applications", "/Applications/Utilities", "~/Applications", "/System/Applications", "/System/Applications/Utilities"]
LOCK = ("import ctypes; ctypes.CDLL('/System/Library/PrivateFrameworks/login.framework/Versions/Current/login')"
        ".SACLockScreenImmediate()")


def _read(*cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=6, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def low_battery():
    power = _read("pmset", "-g", "batt")
    left = re.search(r"(\d+)%", power)
    return "Battery Power" in power and left is not None and int(left[1]) < 50


def offline(start, end, up):
    """只在播报时翻一次电源记录，几兆的日志不用每分钟读。"""
    boot = re.search(r"\bsec\s*=\s*(\d{1,10})\b", _read("sysctl", "-n", "kern.boottime"))
    opened = datetime.fromtimestamp(int(boot[1])) if boot else None
    late = f"，{opened:%H:%M} 才开" if opened and opened.date() == start.date() and opened > start else ""
    since = f"{end - timedelta(hours=12):%Y-%m-%d %H:%M}"
    last = ""
    for at, level, cap in re.findall(r"^(\d{4}-\d\d-\d\d \d\d:\d\d):\d\d .+?\bBatteryHealth\s+Warning level:\s*(\d+).*?\bcap:\s*(\d+)\b", _read("pmset", "-g", "log"), re.M):
        if since <= at < f"{end:%Y-%m-%d %H:%M}":   # 后来插上电也会记一行，不能只挑快没电的看
            last = f"没插电，{at[-5:]} 只剩 {int(cap)}%，没电关机了" if level == "3" and int(cap) <= 10 else ""
    if last or late:
        return (last or "Mac 关着") + late
    if not opened:
        return "Mac 那会儿没在跑"
    return "电脑助手那会儿没开着" if up > start else "Mac 睡着了"


def squash(s):
    return "".join(str(s).lower().removesuffix(".app").split())


def scan():
    """装了哪些应用：[(显示的名字, 文件名, 路径, 是不是系统自带)]。"""
    paths = [p for d in DIRS for p in sorted(Path(d).expanduser().glob("*.app"))]
    try:
        out = subprocess.run(["mdls", "-raw", "-name", "kMDItemDisplayName", *map(str, paths)],
                             capture_output=True, text=True, timeout=10).stdout.split("\0")
    except (OSError, subprocess.TimeoutExpired):
        out = []
    names = out if len(out) == len(paths) else [""] * len(paths)
    return [((n if n and n != "(null)" else p.stem).removesuffix(".app"), p.stem, str(p), str(p).startswith("/System"))
            for n, p in zip(names, paths)]


class Mac:
    def __init__(self, never=(), shortcuts=None):
        self.never = {squash(n) for n in never}
        self.shortcuts = dict(shortcuts or {})
        self.apps = scan()

    def banned(self, app):
        return squash(app[0]) in self.never or squash(app[1]) in self.never

    def names(self):
        """给模型看的应用名：主人自己装的。系统自带的它本来就认得。"""
        return [a[0] for a in self.apps if not a[3] and not self.banned(a)]

    def find(self, name):
        """返回 (应用, 找不到时的说明)。名字要么完全一样，要么只有一个沾边。"""
        want = squash(name)
        if not want:
            return None, "没说开哪个。"
        hit = [a for a in self.apps if want in (squash(a[0]), squash(a[1]))]
        hit = hit or [a for a in self.apps if want in squash(a[0]) or want in squash(a[1])]
        if not hit:
            return None, f"没找到“{name}”。装了的有：" + "、".join(self.names())
        if len(hit) > 1:
            return None, "有好几个沾边的，问清楚是哪个：" + "、".join(a[0] for a in hit)
        if self.banned(hit[0]):
            return None, f"{hit[0][0]} 主人不让用嘴开，请去电脑上开。"
        return hit[0], ""

    async def notify(self, text):
        """电脑右上角弹一条通知：小黑不在线时的备用。"""
        await self.run("osascript", "-e", "on run a", "-e", 'display notification (item 1 of a) with title "小黑"', "-e", "end run", text)

    async def run(self, *cmd, timeout=10):
        p = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(p.communicate(), timeout)
        except asyncio.TimeoutError:
            p.kill()
            raise RuntimeError("电脑没反应")
        if p.returncode:
            raise RuntimeError(err.decode(errors="replace").strip()[:200] or "电脑没做成")
        return out.decode(errors="replace").strip()

    async def open(self, name):
        app, no = self.find(name)
        if no:
            self.apps = await asyncio.to_thread(scan)  # 可能是刚装的，重新找一遍
            app, no = self.find(name)
        if no:
            return no
        await self.run("open", "-a", app[2])
        return f"打开了 {app[0]}。"

    async def lock(self):
        await self.run("/usr/bin/python3", "-I", "-c", LOCK)
        return "锁屏了。解锁要主人自己来。"

    async def volume(self, change=None, level=None, mute=None):
        now, muted = (await self.run("osascript", "-e", "set v to get volume settings",
                                     "-e", '(output volume of v as text) & " " & (output muted of v as text)')).split()
        if now == "missing":
            return "现在接的音响不让电脑调音量。"
        old = int(now)
        new = old if change is None and level is None else max(0, min(100, int(level if level is not None else old + int(change))))
        # 说了要调音量，多半是想听见，顺手取消静音；只说静音就不动音量
        quiet = bool(mute) if mute is not None else (muted == "true" and new <= old)
        await self.run("osascript", "-e", f"set volume output volume {new} output muted {str(quiet).lower()}")
        return f"电脑音量从 {old} 到 {new}，{'静音' if quiet else '没静音'}。"

    async def shortcut(self, name):
        real = self.shortcuts.get(name)
        if not real:
            return "登记过的快捷指令有：" + ("、".join(self.shortcuts) or "还没有")
        await self.run("shortcuts", "run", real, timeout=30)
        return f"跑完了 {name}。"
