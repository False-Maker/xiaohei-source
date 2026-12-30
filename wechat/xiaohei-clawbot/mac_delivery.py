# -*- coding: utf-8 -*-
"""官方私聊收 Mac 成品。只在本机派活的回执里认交件码，不从对话、引用、任务摘要里取。"""
import json
import os
import re
import stat
import time
from contextlib import contextmanager
from pathlib import Path

import agent_tasks
import chat_files

MAC = "Mac小黑"
BOX = Path.home() / "xiaohei-misc" / "微信交件"
CODE = re.compile(r"[0-9a-f]{6}-[0-9a-f]{32}")
HEADER = re.compile(rf"Mac交件：({CODE.pattern})")
INTERNAL = re.compile(rf"Mac交件\s*[:：]|[/\\]微信交件(?:[/\\]|$)|[/\\]\.xiaohei-clawbot[/\\]|{CODE.pattern}", re.I)


class Invalid(ValueError):
    """只有这里主动写的原因才能回给人看，系统异常可能含路径。"""


def headers(result):
    """原样从第一个字起认，不能先 strip、删路径行、去引用符或截细账。"""
    codes = {}
    for line in result.replace("\r\n", "\n").split("\n"):
        if not (m := HEADER.fullmatch(line)):
            break
        codes[m[1]] = None
    return list(codes)


def public(text, mac=False):
    """标志（包括错的、落在正文里的）、中转路径和 Mac 写的本地发文件指令，都不给人或模型看。"""
    lines = []
    for line in text.split("\n"):
        if INTERNAL.search(line) or mac and re.search(r"发文件[ \t*_]*[:：]", line):
            if agent_tasks.DETAIL.match(line):     # 删掉同一行的路径时，不能连细账分隔符一起删了
                lines.append("细账：")
        else:
            lines.append(line)
    return "\n".join(lines)


def reserved(path):
    """普通 Windows 活不能从交件箱或它的别名拿文件，也不能在失败说明里报出交件码。"""
    return bool(INTERNAL.search(path)) or any(Path(p).is_relative_to(BOX) for p in (os.path.normpath(path), os.path.realpath(path)))


@contextmanager
def directory(name, parent=None):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise Invalid("交件目录不对")
        yield fd
    finally:
        os.close(fd)


@contextmanager
def parcel(code):
    """目录、文件逐层打开并锁定所指对象。只读这一个文件，清理也只用同一个目录句柄。"""
    if not CODE.fullmatch(code) or BOX.parent.resolve(strict=True) != BOX.parent:
        raise Invalid("交件编号或目录不对")
    with directory(BOX.parent) as parent, directory(BOX.name, parent) as root, directory(code, root) as folder:
        if stat.S_IMODE(os.fstat(root).st_mode) != 0o700:
            raise Invalid("交件目录权限不对")
        names = os.listdir(folder)
        if len(names) != 1:
            raise Invalid("没收到文件" if not names else "收到的不止一个文件，没法核对")
        name = names[0]
        if name != chat_files.tidy(name) or name.startswith(".") or INTERNAL.search(name) or "xwechat_files" in name.lower():
            raise Invalid("文件名不合适")
        info = os.stat(name, dir_fd=folder, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise Invalid("不是独立的普通文件")
        yield root, folder, name, info


def identity(folder, info):
    d = os.fstat(folder)
    return [d.st_dev, d.st_ino, d.st_ctime_ns, info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size]


def receive(code, since, check, receipts):
    """校验和读取用同一个文件描述符。只有实际验过的副本才留清理凭据，不能光靠目录名删。"""
    with parcel(code) as (_, folder, name, info):
        stamp = identity(folder, info)
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        with os.fdopen(fd, "rb") as f:
            if stamp != identity(folder, os.fstat(fd)):
                raise Invalid("文件变了")
            if why := check(name, info, f, since):
                raise Invalid(why)
            f.seek(0)
            data = f.read(info.st_size + 1)
            if len(data) != info.st_size or stamp != identity(folder, os.fstat(fd)):
                raise Invalid("文件没收全或已经变了")
        agent_tasks.write_json(receipts / f"{code}.json", stamp)
        return name, data


def tidy(receipts, keep):
    """只清过期且目录和文件都没被换过的那一份，绝不递归删目录。"""
    for receipt in receipts.glob("*.json"):
        try:
            if not CODE.fullmatch(receipt.stem) or receipt.is_symlink() or time.time() - receipt.stat().st_mtime <= keep:
                continue
            stamp = json.loads(receipt.read_text(encoding="utf-8"))
            with parcel(receipt.stem) as (root, folder, name, info):
                if stamp != identity(folder, info) or time.time() - info.st_mtime <= keep:
                    continue
                os.unlink(name, dir_fd=folder)
                os.rmdir(receipt.stem, dir_fd=root)
            receipt.unlink()
        except (OSError, ValueError):
            continue


class Tasks(agent_tasks.Tasks):
    """通用派活账只有微信编号，没有当时扫码的账号。只在官方窗口另记绑定；交件码不进供 my_tasks 查的正文。"""
    def __init__(self, hub, *args):
        super().__init__(*args)
        self.hub = hub

    def _call(self, do, timeout=20, **args):
        # give 的 by 由 Hub 按本机窗口填，不能取模型写的称呼。发出前记住用户，等回执时可能已经换绑。
        if do == "jobs" and len(args) == 1 and args.get("private_progress") is True:
            got = super()._call(do, timeout, **args)
            return got if isinstance(got, dict) else None
        if do == "jobs" and not args.get("id"):
            return []  # 不查询跨入口整本账
        if do == "give" and args.get("to") in (MAC, "Win小黑"):
            by = args.get("by") or {}
            chat = self.hub.groups.get(f"私聊-{by.get('name')}")
            user = chat.d["user"] if chat and by == self.by({"by_name": chat.name, "group": chat.group}) else ""
            if not user or (self.hub.login(chat.name) or {}).get("user") != user:
                raise agent_tasks.Refuse("派活的私聊绑定已变")
            got = super()._call(do, timeout, **args)
            if got.get("state") == "并进去了":
                linked = [j for j in self.jobs() if j["id"] == got.get("joined")]
                if (len(linked) != 1 or linked[0]["state"] != "在干" or self.recipient(linked[0]) is not chat
                        or args.get("after") != linked[0]["id"] or linked[0]["project"] != args["project"] or linked[0]["to"] != args["to"]):
                    raise agent_tasks.Refuse("并入的任务跟原私聊对不上，不能认领")
            if got.get("state") == "在干":  # 并入老活不能换收件人
                if any(j["id"] == got.get("id") for j in self.jobs()):
                    raise agent_tasks.Refuse("任务编号重复，不能更换收件人")
                with chat.lock:
                    records = chat.d.setdefault("mac_jobs" if args["to"] == MAC else "win_jobs", {})
                    records[got["id"]] = {"user": user, "by": chat.wxid, "project": args["project"]}
                    for old in list(records)[:-agent_tasks.KEEP]:
                        if not any(o["key"] == f"活 {old}" for o in chat.d["out"]):
                            del records[old]
                    chat.save()
            return got

        got = super()._call(do, timeout, **args)
        if do != "jobs" or not got:
            return got
        # 通用 finished 只留 state 和 result，故在这里核对原回执。
        id, row = args["id"], got[0]
        if row["state"] == "在干":
            return got
        local = [j for j in self.jobs() if j["id"] == id]
        wrong = [{"state": "没成", "result": "回来的结果跟原来的活对不上，没发。"}]
        if len(local) != 1 or len(got) != 1 or row.get("id") != id:
            return wrong
        j, raw = local[0], str(row.get("result") or "")
        mac = j["to"] == MAC
        expected = {"to": j["to"], "project": j["project"], "by": self.by(j)}
        if (row.get("room") or row.get("group_id") or row.get("group", j["group"]) != j["group"]
                or any(k in row and row[k] != v for k, v in expected.items())):
            return wrong
        if mac:
            if j["state"] == "在干" and row["state"] == "干完" and (receipt := self.receipt(j)):
                chat = self.hub.chats[j["by"]]
                with chat.lock:
                    receipt["codes"] = headers(raw)
                    chat.save()
        return [row | {"result": public(raw, mac)}]

    def matches(self, chat, login, saved, to=MAC):
        return (login and login.get("user") and login["user"] == chat.d["user"] == saved["user"]
                and login.get("bot") and login["bot"] == chat.d["bot"] and saved["by"] == chat.wxid
                and self.can(chat.wxid, "assign") and self.can(chat.wxid, f"{to}/{saved['project']}"))

    def may_send(self, chat, login, part):
        """旧队列的正文不带任务号。按当初排队的唯一消息 ID 反查，不按正文、引用或文件名猜。"""
        with chat.lock:
            for o in chat.d["out"]:
                if o["key"].startswith("活 ") and o["parts"][o["n"]]["id"] == part.get("id"):
                    job = o["key"][2:]
                    for to, key in ((MAC, "mac_jobs"), ("Win小黑", "win_jobs")):
                        if saved := chat.d.get(key, {}).get(job):
                            return self.matches(chat, login, saved, to)
        return True

    def receipt(self, j):
        """本次扫码仍是派这件活的人，原项目现在也能派，才准进这个私聊的队列。"""
        chat = self.hub.chats.get(j["by"])
        if not (chat and self.hub.groups.get(j["group"]) is chat and j["group"] == f"私聊-{chat.name}"
                and j["by_name"] == chat.name and j.get("to") == MAC and j.get("project")):
            return None
        with chat.lock:
            saved = chat.d.get("mac_jobs", {}).get(j["id"])
            if saved and saved["project"] == j["project"] and self.matches(chat, self.hub.login(chat.name), saved):
                return saved

    def recipient(self, j):
        """点头和结果只回这份私聊账上原来那个人。旧 Win 账没有绑定记录，换过人就不再认。"""
        chat = self.hub.chats.get(j.get("by"))
        if j.get("room") or j.get("group_id") or not (chat and self.hub.groups.get(j.get("group")) is chat and chat.name == j.get("by_name")):
            return None
        if j.get("to") == MAC:
            return chat if self.receipt(j) else None
        if j.get("to") == "Win小黑" and j.get("project"):
            saved = chat.d.get("win_jobs", {}).get(j["id"])
            if not saved and not chat.d.get("rebound"):
                saved = {"by": chat.wxid, "user": chat.d["user"], "project": j["project"]}
            if saved and saved["project"] == j["project"] and self.matches(chat, self.hub.login(chat.name), saved, j["to"]):
                return chat

    def talks(self, group, wxid):
        chat = self.hub.chats.get(wxid)
        if not chat or group != chat.group:
            return []
        return [t for t in super().talks(group, wxid) if all(self.recipient(j) is chat for j in t)]
