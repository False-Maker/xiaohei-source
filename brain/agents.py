"""替主人管 Claude Code：给空着的窗口派活，看他是不是正看着哪个窗口。只认 Orca 里的终端。"""
import asyncio
import json
import os
import re
import shutil

ORCA = shutil.which("orca") or "/Applications/Orca.app/Contents/Resources/bin/orca"


def squash(s):
    return re.sub(r"[\s│|]+", "", s or "")


# 派出去的每句话后面都带上这句：这些窗口多半开着“不用问我直接干”，听错一个字也会照做
SPOKEN = "（这句是我用嘴跟小黑说的，语音转成的字，复述给我听过，还是可能有错。看不懂或者拿不准就先问我。）"
WROTE = "（这句是用户本人在手机上打的字，小黑原样转来的。）"
TAILS = (SPOKEN, WROTE)


def prompt_box(lines):
    """Claude Code 的输入框现在什么样：idle 空着、busy 在干活、draft 里面有没发出去的字；空串是没看懂。"""
    rows = [l.rstrip() for l in lines]
    while rows and not rows[-1]:
        rows.pop()
    rules = [i for i, l in enumerate(rows) if l.startswith("───")]
    if len(rules) < 2:
        return ""
    a, b = rules[-2:]
    foot, box = " ".join(rows[b + 1:]), rows[a + 1:b]
    if not re.search(r"⏵⏵|shift\+tab|\? for shortcuts", foot) or not box or not box[0].startswith("❯"):
        return ""
    if "esc to interrupt" in foot or any(re.match(r"[^\w\s❯※⎿●•>-] \S+…", l) for l in rows[max(0, a - 8):a]):  # 窗口窄时底下那行会被截掉，再看转圈那行
        return "busy"
    typed = " ".join(box)[1:].strip()
    return "idle" if not typed or re.fullmatch(r'Try ".*"', typed) else "draft"  # Try "…" 是新窗口自带的灰色提示，不是主人打的


async def windows(mine):
    """某个项目开着的 Claude Code 窗口：[{handle, title, state, at 最近什么时候动过}]。mine 判断一个目录是不是这个项目的。"""
    terms = [t for t in (await orca("list"))["terminals"] if t.get("agentIdentity") == "claude"
             and t.get("connected") and t.get("writable") and mine(t.get("worktreePath") or "")]
    pages = await asyncio.gather(*(screen(t["handle"]) for t in terms), return_exceptions=True)
    return [{"handle": t["handle"], "title": " ".join((t.get("title") or "没名字").split())[:40],
             "state": prompt_box(p) if isinstance(p, list) else "", "at": t.get("lastOutputAt") or 0} for t, p in zip(terms, pages)]


async def give(handle, text, tail=SPOKEN):
    """把一句话发给这个窗口。发之前再看一眼它是不是还空着。"""
    text = " ".join(text.split())
    if text[:1] in tuple("/!#@&"):   # 这几个字打头，Claude Code 会当成命令
        text = "：" + text
    state = prompt_box(await screen(handle))
    if state != "idle":
        return "没发：" + {"busy": "它刚刚又忙起来了。", "draft": "输入框里有你没发完的字，怕混在一起。"}.get(state, "看不懂它现在的画面，请去电脑上看一眼。")
    await orca("send", "--terminal", handle, "--text", text + tail, "--enter", "--wait-submit", "6", timeout=15)
    for _ in range(10):
        state = prompt_box(await screen(handle))
        if state == "busy":
            return "发过去了，它已经开始干了。"
        await asyncio.sleep(0.4)
    return "字打进去了，但没发出去，请去电脑上按一下回车。" if state == "draft" else "发过去了，但没看到它动起来，你去电脑上看一眼。"


async def open_tab(cwd, title, command):
    """在 Orca 里这个项目下面开一个标签页跑命令，不抢主人正在看的那页。"""
    where = roost((await orca("ps", group="worktree"))["worktrees"], cwd)
    await orca("create", "--worktree", f"id:{where}", "--title", title, "--command", command, timeout=15)


def roost(trees, cwd):
    """开在哪个工作区：这个目录的里面挑最近用过的；没有就挑最近用过的随便哪个，总之要让主人看得见。"""
    live = [t for t in trees if t.get("path") and not t.get("isArchived")]
    mine = owner([t["path"] for t in live], cwd)
    return max([t for t in live if t["path"] == mine] or live, key=lambda t: t.get("lastActivityAt") or 0)["worktreeId"]


async def orca(*args, group="terminal", timeout=8):
    p = await asyncio.create_subprocess_exec(ORCA, group, *args, "--json", stdout=asyncio.subprocess.PIPE,
                                             stderr=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(p.communicate(), timeout)
    except asyncio.TimeoutError:
        p.kill()
        raise RuntimeError("Orca 没反应")
    d = json.loads(out or b"{}")
    if not d.get("ok"):
        raise RuntimeError("Orca 没做成")
    return d["result"]


async def screen(handle):
    t = (await orca("read", "--terminal", handle, "--screen"))["terminal"]
    if t.get("source") != "screen":
        return []
    return [x if isinstance(x, str) else str(x.get("text", "")) for x in t["tail"]]


async def _out(*cmd):
    p = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    out, _ = await asyncio.wait_for(p.communicate(), 5)
    return out.decode(errors="replace")


def owner(paths, cwd):
    """cwd 属于哪个工作区：包含它的里面最具体的那个。"""
    cwd = os.path.realpath(cwd)
    hits = [p for p in paths if cwd == os.path.realpath(p) or cwd.startswith(os.path.realpath(p) + os.sep)]
    return max(hits, key=len, default="")


async def idle():
    """多少秒没碰过键盘鼠标了，查不出来算 0。"""
    ns = re.search(r'"HIDIdleTime"\s*=\s*(\d+)', await _out("ioreg", "-rd1", "-c", "IOHIDSystem"))
    return int(ns[1]) / 1e9 if ns else 0


async def watching(cwd, away=120):
    """主人是不是正看着这个项目的窗口：Orca 在最前面、停在这个项目、两分钟内碰过键盘鼠标。查不出来就当没看着。"""
    try:
        front, still, trees = await asyncio.gather(
            _out("/bin/sh", "-c", 'lsappinfo info -only name "$(lsappinfo front)"'),
            idle(), orca("ps", group="worktree"))
        if '"Orca"' not in front or not still or still > away:
            return False
        trees = trees["worktrees"]
        mine = owner([t["path"] for t in trees if t.get("path")], cwd)
        return bool(mine) and any(t.get("isActive") and t.get("path") == mine for t in trees)
    except Exception:
        return False
