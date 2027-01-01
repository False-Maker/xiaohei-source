# -*- coding: utf-8 -*-
"""Windows 群适配。通过 WeChat.for_groups 显式接入，旧模拟用例仍可独立运行。"""
from __future__ import annotations

import ctypes
import os
import re
import time
import traceback
from datetime import datetime
from functools import wraps
from typing import Optional, Dict, Callable, List

import group_adapter
import group_people
import kick
import mention
import owner_media
import owner_send
import record_media
import resend
import send_turn
import voice_bar
import wx_content
from logger import log

from wechatauto.db import Listener
from wechatauto.guia import WeChatGUI
from wechatauto import rhythm
from wechatauto.wx import WeChat as _RepWeChat
from wechatauto.param import WxParam as _RepWxParam
from wechatauto.param import WxResponse as _RepResponse
from wechatauto.logger import wxlog
from wechatauto.utils.lock import uilock


SHOWN_SECONDS = 10            # 叫微信窗口出来，最多等多久
LANDED_SECONDS = 8            # 发完最多等多久，看微信库里有没有这条（平时一秒内就有）
FILE_SECONDS = 20             # 图和文件进库慢一些，多等会儿，免得误当没发又发一遍
MEMBERS_SECONDS = 60          # 群里有谁，隔多久重新读一次
BACK_SECONDS = 600            # 停着的时候来的，多久以内的起来以后照常收。再早的不收，免得突然冒出一堆迟到的回话
KICKED_SECONDS = 60           # 从动手踢人算起，最多等多久看群名单里还有没有 TA
REFUSED_SECONDS = 10          # 图和文件进了库以后，最多等多久看服务器收没收
FILE_TYPES = {"image": "图片", "file": "文件/链接/卡片", "sticker": None, "video": None}      # 发完在微信库里是哪一种。表情包多半是“动画表情”，不会动的、视频说不准，多出一条就算
send_turn.LINE = send_turn.Line(rhythm)      # 往外发的都排一条队，撞上限速时先发要紧的
PATTED = "（拍了拍你）"        # 有人拍了拍小黑，写成这样一句


# ---- 对外兼容符号 -------------------------------------------------------------
WxParam = _RepWxParam          # bot 顶部 `from wxautox4 import WxParam`
# 补齐 bot 会读/写、但 replica 的 WxParam 没有的 wxautox4 专有参数，避免
# AttributeError。这些多为 wxautox4 的 UI 偏移参数，对 replica 无作用，仅保证
# bot 的赋值/读取不炸；SPECIAL_SESSION_NAME 则是 bot 自己会读写的特殊会话名单。
for _p, _dft in (
    ("MESSAGE_HASH", True),
    ("FORCE_MESSAGE_XBIAS", True),
    ("CHAT_WINDOW_SIZE", (1500, 6000)),
    ("DEFAULT_MESSAGE_YBIAS", 40),
    ("SPECIAL_SESSION_NAME", ["文件传输助手", "订阅号", "折叠的群聊"]),
):
    if not hasattr(WxParam, _p):
        setattr(WxParam, _p, _dft)


def check_license(*a, **k):
    # 归档副本没有可用的在线授权后端。
    return False


def authenticate(*a, **k):
    return False


def awake(fn):
    """要动微信界面的都套上这个，放在 uilock 里面。"""
    @wraps(fn)
    def run(self, *a, **k):
        self._same_window()
        return fn(self, *a, **k)
    return run


# ---- 消息对象（仿 wxautox 的 msg） -------------------------------------------
class CompatMsg:
    def __init__(self, attr, type, content, sender, sender_wxid=None, id=None,
                 own_text=None, time=None, shard=None, quotes_me=False, sticker=(), note=None, behind=list, at=None, thing='', joined=(), at_me=False):
        self.attr = attr            # 'friend' / 'self' / 'system'
        self.type = type            # 英文类型
        self.content = content      # 整理过的内容，带引用
        self.own_text = content if own_text is None else own_text   # 只有他自己说的话
        self.quotes_me = quotes_me  # 引用的是不是机器人说过的话
        self.sticker = sticker      # 发的、引用的表情：(指纹, 下载地址)
        self.thing = thing          # 发的、引用的图、语音、视频、文件、转发记录：它在微信库里的编号，拿它去 find
        self.joined = joined        # 系统消息说的是有人进群：((编号, 昵称), …)
        self.sender = sender        # 显示名（会改、会重名，认人用 sender_wxid）
        self.sender_wxid = sender_wxid
        self.at = at or {}          # 正文里 @ 了谁：{"@昵称": 编号}
        self.at_me = at_me          # 真艾特了机器人的号，按编号认的
        self.id, self.shard = id, shard     # 微信库里的编号和它在哪个分库，取图取语音要用
        self.time = time            # 对方发出的时间
        self.note = {} if note is None else note      # 记在这一条上的，排着队时记下、轮到时还在，见 agent_glue 的 _together
        self.behind = behind        # 叫一声就给出这个会话里排在它后面、还没轮到的

    def __repr__(self):
        return f"<CompatMsg attr={self.attr} type={self.type} sender={self.sender}>"


# ---- 子窗口对象（仿 wxautox 的 chat） ----------------------------------------
class CompatChat:
    def __init__(self, wx: "WeChat", who: str, chat_type: str, wxid: str = ""):
        self._wx = wx
        self.who = who              # 显示名（config 认识的名字）
        self.chat_type = chat_type  # 'group' / 'friend'
        self.wxid = wxid            # 这个会话的内部编号

    def __repr__(self):
        return f"<CompatChat who={self.who} type={self.chat_type}>"

    def SendMsg(self, msg, at=None, **kw):
        return self._wx.SendMsg(msg=msg, who=self.who, at=at, **kw)

    def SendFiles(self, filepath=None, **kw):
        if filepath is None and kw:
            filepath = kw.get("filepath")
        return self._wx.SendFiles(who=self.who, filepath=filepath)


def _locked():
    """锁着屏没有。锁着的时候，占着屏幕的那个桌面不叫 Default，或者干脆打不开。"""
    u = ctypes.WinDLL("user32")
    u.OpenInputDesktop.restype = ctypes.c_void_p
    desk, name = u.OpenInputDesktop(0, False, 1), ctypes.create_unicode_buffer(64)
    if desk:
        u.GetUserObjectInformationW(ctypes.c_void_p(desk), 2, name, ctypes.sizeof(name), None)
        u.CloseDesktop(ctypes.c_void_p(desk))
    return name.value != "Default"


def _open_window():
    """接上微信主窗口。收进托盘的认不到，叫它出来，露了面再接。接不上就说清是哪种。"""
    from wechatauto.uia_driver import WeChatUIA
    end = None
    while True:
        try:
            gui = WeChatGUI()
            break
        except RuntimeError:
            if end is None:
                if not WeChatUIA.is_running():
                    raise RuntimeError("微信没开，打开登录了再启动") from None
                if _locked():
                    raise RuntimeError("电脑锁着屏，微信窗口又收着，解了锁再启动") from None
                log("WARNING", "看不到微信的窗口，多半收进了托盘，叫它出来")
                os.startfile("weixin://")
                end = time.monotonic() + SHOWN_SECONDS
            elif time.monotonic() > end:
                raise RuntimeError(f"没找到微信主窗口，叫了 {SHOWN_SECONDS} 秒也没出来") from None
            time.sleep(0.5)
    if WeChatUIA()._login_window() is not None:          # 登录窗也叫“微信”，会被当成主窗口
        raise RuntimeError("微信没登录，扫了码再启动")
    return gui


def _text(blob):
    return blob if isinstance(blob, str) else (blob or b"").decode("utf-8", errors="replace")


def _thing(p, m):
    """这条发的、或者引用的是图、语音、视频、文件、转发记录：那一样的编号。"""
    return m.get("key") or "" if p.kind in wx_content.THINGS else p.thing


# ---- 主类（仿 wxautox 的 WeChat） -------------------------------------------
class WeChat:
    _doubt = False                   # 上一条没发成：下一条别信手里开着的，重新搜

    def __init__(self, version: str = None, **kw):
        raise RuntimeError("未接入账号，请显式调用 WeChat.for_groups 并提供获准的读取对象和群名单。")

    @staticmethod
    def for_groups(reader, *, account, rooms, allow_send=False, media=None):
        """只使用调用者现有的授权。默认只监听，不碰窗口、鼠标和剪贴板。"""
        return GroupWeChat(reader, account, rooms, allow_send=allow_send, media=media)

    # -- 昵称 / username 互转 --------------------------------------------------
    def bind(self, name: str, wxid: str) -> None:
        """把名字钉死到一个内部编号。同名的有好几个时不肯绑，免得认错人、发错人。"""
        same = self._named(name)
        if same != {wxid}:
            raise ValueError(f"通讯录里叫「{name}」的不是唯一的 {wxid}，实际是 {sorted(same)}")
        self._name2user[name] = wxid
        self._user2name[wxid] = name

    def _named(self, name):
        """通讯录里叫这个名字的都有谁，只要编号。"""
        return {h["username"] for h in self._db.search_contact(name) if name in (h.get("remark"), h.get("nick_name"))}

    def follow(self, name, room):
        """群只认编号：咱们这边一直叫它 name，微信里改成什么都是它。"""
        self._name2user[name], self._user2name[room] = room, name

    def title(self, who):
        """这个群微信里现在叫什么，按编号当场查。不是群的、没查到的，还是原来的叫法。"""
        user = self._name2user.get(who, "")
        if not user.endswith("@chatroom"):
            return who
        try:
            now = (self._db.get_nickname(user) or "").strip()
        except Exception as ex:
            log("WARNING", f"「{who}」现在叫什么没查成，先用原来的：{type(ex).__name__}")
            return who
        return who if now in ("", user) else now

    def _window_name(self, who):
        """在微信窗口里找它用的名字。别的群、别的人也叫这个的，分不清是哪个，返回空的：宁可不发，也不发错。"""
        now, user = self.title(who), self._name2user.get(who, "")
        if user.endswith("@chatroom") and self._named(now) - {user}:
            log("WARNING", f"「{who}」现在叫「{now}」，跟别的重名，分不清是哪个，没敢动")
            return ""
        return now

    def is_friend(self, wxid):
        """加没加好友。通讯录表里同群的人也在，光找得到不算；私聊里有过话的也算。"""
        conn = self._db._open(next(r for r, path, _ in self._db._db_files if os.path.basename(path) == "contact.db"))
        try:
            row = conn.execute("SELECT local_type FROM contact WHERE username = ?", (wxid,)).fetchone()
        finally:
            conn.close()
        return bool(row and row[0] == 1) or bool(self._db.get_messages(wxid, limit=1))

    def talked(self, wxid):
        """这个人跟小黑私聊过没有。加好友时微信自己写的那几行不算。"""
        return any(m.get("type") != "系统消息" for m in self._db.get_messages(wxid, limit=20))

    def _resolve_user(self, name: str) -> str:
        """显示名/昵称/username → username（监听要用）。"""
        if not name:
            return name
        if name in self._name2user:
            return self._name2user[name]
        if name.endswith("@chatroom") or name.startswith("wxid_") or name == "filehelper":
            return name
        try:
            hits = self._db.search_contact(name)
        except Exception:
            hits = []
        if hits:
            u = hits[0]["username"]
            self._name2user[name] = u
            self._user2name[u] = name
            return u
        return name  # 查不到原样返回（群名可能只在会话表里）

    def _display_name(self, user: str) -> str:
        if user in self._user2name:
            return self._user2name[user]
        try:
            n = self._db.get_nickname(user) or user
        except Exception:
            n = user
        self._user2name[user] = n
        return n

    def _in_room(self, room):
        at, got = self._members.get(room, (0, None))
        if got is None or time.monotonic() - at > MEMBERS_SECONDS:
            try:
                conn = self._db._contact_conn()
                try:
                    got = {m["wxid"]: m for m in group_people.members(conn, room, self._self_wxid)}
                finally:
                    conn.close()
            except Exception as ex:
                log("WARNING", f"群里有谁没读成，先用上回的：{type(ex).__name__}")
            self._members[room] = (time.monotonic(), got or {})
        return got or {}

    def members(self, who):
        """这个群现在都有谁，见 group_people.members。"""
        return list(self._in_room(self._resolve_user(who)).values())

    def _called(self, user, wxid):
        """这个会话里这个人现在叫什么。群里的一分钟认一次，改了名跟着变。"""
        one = self._in_room(user).get(wxid) if user.endswith("@chatroom") else None
        return one["names"][0] if one else self._display_name(wxid or user)

    def _at(self, user, p, ids):
        """正文里 @ 了谁，见 group_people.at_who。@ 的是机器人的，不管在他那儿显示成什么，正文里都换成现在的昵称，后面的才认得。"""
        at = group_people.at_who(p.text, ids, lambda one: (self._in_room(user).get(one) or {"names": ()})["names"]) if ids else {}
        for spot in [s for s, one in at.items() if one == self._self_wxid]:
            p.text = re.sub(re.escape(spot) + group_people.END, lambda _: f"@{self.nickname}", p.text)
            at[f"@{self.nickname}"] = at.pop(spot)
        return at

    # -- 状态 ------------------------------------------------------------------
    def IsOnline(self) -> bool:
        try:
            return bool(self._db.get_self_info().get("username"))
        except Exception:
            return False

    def GetMyInfo(self) -> dict:
        info = self._db.get_self_info()
        return {"id": info.get("username"), "nickname": self.nickname}

    # -- 动界面之前 --------------------------------------------------------------
    def _same_window(self):
        """微信重新登录过，窗口就换了：重新认一遍，不用重启机器人。认不到就照旧，让后面自己报没打开。"""
        if self._gui.is_alive():
            return
        try:
            self._gui = WeChatGUI()
            self._rep = _RepWeChat(gui=self._gui, db=self._db)
            log("INFO", "微信窗口换过了，已经重新接上")
        except Exception as ex:
            log("WARNING", f"微信窗口不见了，多半没登录：{type(ex).__name__}: {ex}")

    def _mine(self, user, kind=None):
        """自己在这个会话里最近发的那些条，只要编号。kind：只数这一种（库里的叫法，如 图片）。"""
        return {(m.get("shard"), m["local_id"]) for m in self._db.get_messages(user, limit=30)
                if m.get("sender_username") == self._self_wxid and kind in (None, m.get("type"))}

    def _landed(self, user, before, kind=None, wait=None):
        """微信库里多出一条自己发的，才算真发出去了。库读不了就当发了：宁可漏报，也不重发。"""
        end = time.monotonic() + (wait or LANDED_SECONDS)
        try:
            while not self._mine(user, kind) - before:
                if time.monotonic() > end:
                    return False
                time.sleep(0.4)
        except Exception as ex:
            log("WARNING", f"发完没法核对：{type(ex).__name__}: {ex}")
        return True

    def _states(self, user, since):
        """这个会话里 since（秒）以后的各条送到没有：{(shard, local_id): (状态, 服务器编号)}。送到的才有编号，没送到的状态是 5。"""
        def build(tables):
            return {(self._db._shard_label(conn), r["local_id"]): (r["status"], r["server_id"]) for conn, table in tables
                    for r in conn.execute(f"SELECT local_id, status, server_id FROM {table} WHERE create_time >= ?", (int(since),))}
        return self._db._run_msg_query(user, build) or {}

    def _refused(self, user, new):
        """图和文件进了库，可是服务器没收：刚好掉线。还在传的、读不了的，当发了。"""
        end = time.monotonic() + REFUSED_SECONDS
        try:
            while True:
                states = [s for k, s in self._states(user, time.time() - 600).items() if k in new]
                if any(s[0] == resend.FAILED and not s[1] for s in states):
                    return True
                if any(s[1] for s in states) or time.monotonic() > end:
                    return False
                time.sleep(0.4)
        except Exception as ex:
            log("WARNING", f"发完没法看送没送到：{type(ex).__name__}: {ex}")
            return False

    def resend_lost(self, names):
        """这些会话里按了发送、却没送到的话，补发一遍。返回 [(会话, 补上没有)]。微信还没登回来就先不动。"""
        todo = []
        for who in names:
            user = self._name2user.get(who)
            if user in self._listen_users:
                states = self._states(user, time.time() - resend.KEEP - 60)
                if any(s[0] == resend.FAILED and not s[1] for s in states.values()):
                    rows = [m | {"state": states.get((m["shard"], m["id"]))} for m in self.recent(who, 200)]
                    blocked = resend.Once(self._db.workdir).read() if hasattr(self._db, "workdir") else {}
                    todo += [(who, text) for text in resend.due(rows, datetime.now()) if resend.Once.key(user, text) not in blocked]
        if not todo or not self._window_back():
            return []
        return [(who, bool(self.send_private(text, who))) for who, text in todo]

    @uilock
    def _window_back(self):
        self._same_window()
        return bool(self._gui.is_alive())

    def _send_sure(self, who, send, kind=None, wait=None, tries=2):
        """底层按完回车就说成功，其实可能没发出去：到微信库里核对，没有就补发一次，再没有就报失败。

        只核对正在监听的会话，名字和编号的对应是准的；别的会话认错了人会白白重发。
        """
        user = self._name2user.get(who)
        if user not in self._listen_users:
            return send()
        try:
            before = self._mine(user, kind)
        except Exception as ex:
            log("WARNING", f"这次发了不核对，读不了微信库：{type(ex).__name__}: {ex}")
            return send()
        for n in range(tries):
            got = send()
            self._doubt = True
            if not got and "已尝试发送" not in str(got.get("message")):
                return got               # 没走到按回车那步，底层自己已经重试过了
            if self._landed(user, before, kind, wait):
                self._doubt = False
                if kind and self._refused(user, self._mine(user, kind) - before):
                    return _RepResponse.failure("微信没送到，多半是刚好掉线")
                if n:
                    log("WARNING", f"「{who}」：第一次没发出去，补发成功")
                return got or _RepResponse.success("已发送")
        return _RepResponse.failure(f"发了 {tries} 次，微信里都没有这条")

    @send_turn.in_turn
    @uilock
    @awake
    def SendMsg(self, msg, who=None, at=None, name="", **kw):
        """at：要真艾特的那个人的微信编号，name 是 TA 的名字，见 send_at。"""
        if at:
            return self.send_at(msg, who, at, name)

        def send():
            if self._is_room(who):
                return self._say(who, msg)
            # 底层连发同一会话时会跳过“当前开着的是谁”直接打字；中途有人在电脑上点开别的
            # 会话就会发错地方。清掉它记的输入框，让它每次都先核对会话名。
            self._gui._last_input_box = None
            return self._rep.SendMsg(msg=msg, who=who)
        return self._send_sure(who, send)

    @uilock
    @awake
    def show_private(self, who):
        """把这个会话打开，微信才会去下大图。"""
        uia, name = self._gui._get_uia(), self._window_name(who)
        return bool(uia and name and uia.open_chat(name) and uia.current_chat() == name)

    def _facing(self, who):
        """要在这个会话里点东西：打开它，返回窗口，没打开是空的。"""
        uia, name = self._gui._get_uia(), self._window_name(who)
        if not (uia and name and uia.ensure_window() and (uia.current_chat() == name or uia.open_chat(name)) and uia.current_chat() == name):
            return None
        self._gui._last_input_box = None         # 开着的窗口换过了，下一次发消息重新核对
        return uia

    @uilock
    @awake
    def open_record(self, who, card, title, done):
        """把那张“聊天记录”卡片点开，让微信去下里面的图。返回空的，或者没成的原因。"""
        uia = self._facing(who)
        return record_media.open_card(uia, card, title, done) if uia else "没打开这个会话"

    @uilock
    @awake
    def open_video(self, who, text, done, seconds):
        """点一下那条视频，让微信去下。text：记录里写的“[视频 13秒]”。返回空的，或者没成的原因。"""
        uia, long = self._facing(who), re.search(r"\d+", text)
        return record_media.open_video(uia, int(long[0]) if long else 0, done, seconds) if uia else "没打开这个会话"

    @send_turn.in_turn
    @uilock
    @awake
    def send_private(self, msg, who):
        """发私密内容：打字前必须亲眼看到开着的就是这个人，看不准就不发，不走截图识别兜底。"""
        return self._send_sure(who, lambda: self._say(who, msg))

    def bound(self, who, user, title):
        """带话前要求通讯录、监听和窗口名三个都指向同一编号，查不到也不行。"""
        return (self._listening and user in self._listen_users and self._name2user.get(who) == user
                and self._user2name.get(user) == who and self._named(title) == {user}
                and (not user.endswith("@chatroom") or self._db.get_nickname(user) == title))

    @staticmethod
    def _row_id(row):
        return row.get("shard"), row["local_id"]

    def account(self):
        user = self._db.get_self_info().get("username")
        return user if user == self._self_wxid else ""

    def last_incoming(self, user, key):
        rows = self._db.get_messages(user, limit=1)
        return bool(rows and self._row_id(rows[0]) == key and rows[0]["sender_username"] == user
                    and rows[0]["type"] == "文本" and rows[0].get("key") not in (None, "", "0")
                    and 0 <= time.time() - rows[0]["create_time"] <= 120)

    def next_text(self, user, key, own, receipt, preview):
        """私聊库里必须正好是已送达的预览、接着这一条纯文字。挡住排队早答、夹话、撤回和回放。"""
        rows = self._db.get_messages(user, limit=2)
        if len(rows) != 2:
            return False
        now, prev = rows
        return (self._row_id(now) == key and now["sender_username"] == user and now["type"] == "文本"
                and now["content"] == own and now["sort_seq"] > prev["sort_seq"] and now["create_time"] >= prev["create_time"]
                and now.get("key") not in (None, "", "0") and self._row_id(prev) == receipt
                and prev["sender_username"] == self._self_wxid and prev["content"].replace("\r\n", "\n") == preview
                and prev["type"] == "文本" and prev.get("key") not in (None, "", "0"))

    def after_note(self, user, key, prefix):
        """重启后只认出上句是带话提示，绝不从聊天记录恢复确认。"""
        rows = self._db.get_messages(user, limit=4)
        return any(r.get("type") == "文本" and str(r.get("content")).startswith(prefix)
                   and r["sender_username"] == self._self_wxid for r in rows if self._row_id(r) != key)

    @send_turn.in_turn
    @uilock
    @awake
    def send_once(self, msg, who, user, title, valid):
        """复用原来的窗口、限速和打字。带话不试第二次，只有新出现、本号发的原文带服务器编号才报成功。
        返回消息编号；False 确定未发，None 回车后无法确认。"""
        def ready():
            return valid() and self.bound(who, user, title)

        if not ready():
            return False
        uia, name = self._private_window(who)
        if not uia or name != title or not ready():
            return False
        before = self._mine(user, "文本")
        resend.Once(self._db.workdir).mark(user, msg)
        self._doubt = True
        got = self._type(uia, title, msg, ready)
        if got is None:
            return False
        end = time.monotonic() + LANDED_SECONDS
        while True:
            for row in self._db.get_messages(user, limit=30):
                if (row["sender_username"] == self._self_wxid and row["type"] == "文本" and self._row_id(row) not in before
                        and wx_content.strip_sender(row["content"], self._self_wxid).replace("\r\n", "\n") == msg
                        and row.get("key") not in (None, "", "0")):
                    self._doubt = False
                    return self._row_id(row)
            if time.monotonic() >= end:
                return None
            time.sleep(0.4)

    @send_turn.in_turn
    @uilock
    @awake
    def send_at(self, msg, who, wxid, name):
        """在群里真艾特这个人再说 msg，要艾特的都走这儿。认人只看编号，艾特不上就把名字写在开头照样发，为什么记进日志。

        name：群里查不到 TA 时用的名字。跟 send_private 一样，看不准开着的是这个群就不发。
        """
        room = self._name2user.get(who, "")
        if wxid not in self._in_room(room):
            self._members.pop(room, None)            # 刚进群的，手里那份名单还没有 TA
        people, done = self._in_room(room), False
        one = people.get(wxid)
        name = one["names"][0] if one else name

        def send():
            nonlocal done
            uia, title = self._private_window(who)
            if uia is None:
                return _RepResponse.failure(f"没能确认打开的是「{who}」，没发")
            try:
                why = mention.say(uia, title, one["names"], {n for w, p in people.items() if w != wxid for n in p["names"]}, msg) if one else "群里没找到这个人"
            except Exception as ex:
                why = f"出错了，{type(ex).__name__}: {ex}"
            done = not why
            if done:
                return _RepResponse.success("已发送")
            log("WARNING", f"「{who}」：没艾特上 {name}，{why}，改成把名字写在开头")
            if uia.current_chat() != title:
                return _RepResponse.failure(f"没能确认打开的是「{who}」，没发")
            if (box := uia._chat_input()) is None or not mention.clear(uia, box):
                return _RepResponse.failure(f"没能确认打开的是「{who}」的空输入框，没发")
            got = self._type(uia, title, f"{name}，{msg}")
            return self._say(who, f"{name}，{msg}", (True,)) if got is None else got
        got = self._send_sure(who, send)
        if got and done:
            log("INFO", f"「{who}」：艾特 {name}，" + ("真艾特上了" if self._was_at(room, wxid) else "发出去了，可是微信没当成真艾特"))
        return got

    @send_turn.in_turn
    @uilock
    @awake
    def send_all(self, msg, who):
        """在群里艾特全体成员再说 msg，小黑得是群主或者管理员。没艾特上就不发，也不重来：四百人的群，多响一回都嫌多。"""
        def send():
            uia, title = self._private_window(who)
            if uia is None:
                return _RepResponse.failure(f"没能确认打开的是「{who}」，没发")
            try:
                why = mention.say_all(uia, title, msg)
            except Exception as ex:
                why = f"出错了，{type(ex).__name__}: {ex}"
            if not why:
                return _RepResponse.success("已发送")
            if uia.current_chat() == title and (box := uia._chat_input()) is not None:
                mention.clear(uia, box)          # 别把半截留在输入框里
            return _RepResponse.failure(why)
        got = self._send_sure(who, send, tries=1)
        return got if not got or self._was_at(self._name2user.get(who, ""), mention.EVERYBODY) else _RepResponse.failure("话发出去了，可是微信没当成艾特全体")

    @uilock
    @awake
    def kick(self, who, wxid):
        """把这个人移出群，小黑得是群主或者管理员。认人只看编号，窗口里只能按名字找，所以跟别人重名的不动。返回空的，或者没成的原因。"""
        room = self._name2user.get(who, "")
        self._members.pop(room, None)
        people, start = self._in_room(room), time.time()
        if wxid not in people:
            return "群名单里没有 TA"
        uia = self._facing(who)
        if not uia:
            return "没打开这个群"
        if why := kick.kick(uia, people[wxid]["names"], {n for w, p in people.items() if w != wxid for n in p["names"]}):
            return why
        while time.time() - start < KICKED_SECONDS:
            self._members.pop(room, None)
            if (now := self._in_room(room)) and wxid not in now:
                return ""
            time.sleep(1)
        return "点了移出，可群名单里 TA 还在，你看一眼"

    def role(self, who):
        """小黑在这个群里是“群主”还是“管理员”，都不是就是空的。"""
        return next((m["role"] for m in self.members(who) if m["me"]), "")

    def _was_at(self, room, wxid):
        """自己刚发的那条，微信记没记着艾特了 TA。"""
        try:
            return wxid in next(m for m in self._db.get_messages(room, limit=10) if m.get("sender_username") == self._self_wxid)["at"]
        except Exception:
            return False

    def _is_room(self, who):
        return self._name2user.get(who, "").endswith("@chatroom")

    def _still_open(self, uia, who, name):
        """手里开着的就是这个群，不用重搜，一条省三四秒。歇过几秒，手里的窗口是清掉的，先接回来再看，不然读出来是空的。

        只给群用：群跟别的重名的，_window_name 已经挡掉了；私聊照旧每次重搜。
        """
        return self._is_room(who) and not self._doubt and uia.ensure_window() and uia.current_chat() == name

    def _say(self, who, msg, tries=(False, True)):
        """打开这个会话，打字，回车。没打成、也没按回车的，重新搜一遍再打一次；还不成就不发。tries：每一回是不是非重搜不可。"""
        for again in tries:
            uia, name = self._private_window(who, again)
            if uia is None:
                return _RepResponse.failure(f"没能确认打开的是「{who}」，没发")
            if (got := self._type(uia, name, msg)) is not None:       # 按过回车的，成没成都不再打第二遍，由后面到库里核对
                return got
        return _RepResponse.failure("打开了会话，但没发出去")

    def _type(self, uia, name, msg, guard=None):
        """在开着的这个会话里打字、回车。粘贴前、回车前都看一眼开着的是谁：不是它、读不出来、没粘进去，都不按回车，返回 None。"""
        box = uia._chat_input()
        if box is None or uia.current_chat() != name:
            log("WARNING", f"要往「{name}」打字，开着的已经不是它了，没打")
            return None
        uia._paste_into(box, msg)
        rhythm.gate("send")              # 可能要等上几秒，等完再看
        rhythm.nap(0.2)
        if guard is not None:             # 带话：等限速的工夫群可能改名、停用；文字要逐字相同，不能只比相似度。
            try:
                ok = guard()
            except Exception:
                ok = False
            value = uia._read_edit_value(box)
            if not ok or value is None or value.replace("\r\n", "\n") != msg or uia.current_chat() != name:
                if value and value.replace("\r\n", "\n") == msg:
                    box.SendKeys("{Ctrl}a{Delete}", waitTime=0.1)
                return None
        else:
            landed, now = uia._read_edit_value(box) is not None and uia._paste_landed(box, msg)[0], uia.current_chat()
            if not landed or now != name:
                if landed:                   # 粘贴那一下刚好被切走，贴到别的会话里了：清掉，别留在人家的输入框里
                    box.SendKeys("{Ctrl}a{Delete}", waitTime=0.1)
                log("WARNING", f"往「{name}」打的字，回车前看" + (f"开着的是「{now}」了" if now != name else "没粘进去") + "，没按回车")
                return None
        try:
            box.SendKeys("{Enter}", waitTime=0.05)
        except Exception as ex:          # 报了错也可能已经按下去了，交给后面到库里核对
            return _RepResponse.failure(f"按回车时出错，已尝试发送：{type(ex).__name__}")
        return _RepResponse.success("已发送")

    def _private_window(self, who, again=False):
        """看到开着的就是这个会话才交出 (窗口, 它现在叫什么)。开着的就是它就不重搜，again 是非重搜不可。没打开的窗口是 None，卡在哪一步写进日志。"""
        uia, name = self._gui._get_uia(), self._window_name(who)
        if not uia:
            stuck = "没拿到微信窗口"
        elif not name:
            stuck = "有重名的"
        elif not again and self._still_open(uia, who, name):
            return uia, name
        elif not uia.open_chat(name):
            stuck = f"没搜到或没点开，现在开着的是「{uia.current_chat()}」"
        elif (now := uia.current_chat()) != name:
            stuck = f"点开的是「{now}」，不是它"
        else:
            return uia, name
        log("WARNING", f"要往「{who}」发，{stuck}")
        return None, name

    @send_turn.in_turn
    @uilock
    @awake
    def send_private_file(self, path, who, kind):
        """发一张图（kind=image）、一个文件（kind=file）、一段视频（kind=video，mp4）、一张表情包（kind=sticker，GIF）到私聊或者群里，跟 send_private 一样，看不准开着的是它就不发。"""
        def send():
            uia, name = self._private_window(who)
            box = uia._chat_input() if uia else None
            if box is None:
                return _RepResponse.failure(f"没能确认打开的是「{who}」，没发")
            if not self._gui.copy_files_to_clipboard([path]):
                return _RepResponse.failure("剪贴板被占着，没粘上")
            box.SetFocus()
            box.SendKeys("{Ctrl}a{Delete}", waitTime=0.1)
            for _ in range(3):
                box.SendKeys("{Ctrl}v", waitTime=0.1)
                if self._gui._uia_has_draft(box):
                    break
            else:
                return _RepResponse.failure("粘了三次都没进输入框")
            rhythm.gate("send-file")     # 可能要等上一阵，等完再看一眼，中途有人点开别的会话就不发
            if uia.current_chat() != name:
                return _RepResponse.failure(f"回车前发现开着的不是「{who}」了，没发")
            try:
                box.SendKeys("{Enter}", waitTime=0.1)
            except Exception as ex:          # 报了错也可能已经按下去了，交给后面到库里核对
                return _RepResponse.failure(f"按回车时出错，已尝试发送：{type(ex).__name__}")
            return _RepResponse.success("已发送")
        return self._send_sure(who, send, FILE_TYPES[kind], FILE_SECONDS, tries=1 if kind == "video" else 2)      # 视频要先压再传，进库慢：没见着也不重发，免得发重

    @send_turn.in_turn
    @uilock
    @awake
    def send_private_voice(self, pcm, rate, who):
        """给主人发语音条。条件不齐就报错或报失败，由调用方改发文件。没进库也不重录，免得一句话说两遍。"""
        import sounddevice as sd
        if len(pcm) > rate * voice_bar.BAR_MAX:
            return _RepResponse.failure(f"超过 {voice_bar.BAR_MAX} 秒，语音条装不下")
        where, user = voice_bar.device(sd), self._name2user.get(who)
        before = self._mine(user, "语音")

        def send():
            uia, _ = self._private_window(who)
            if uia is None:
                return _RepResponse.failure(f"没能确认打开的是「{who}」，没发")
            voice_bar.button(uia._win)
            uia._click_ctrl(uia._chat_input())
            rhythm.gate("send-voice")
            if uia.current_chat() != who or not voice_bar.in_front(uia._win):
                return _RepResponse.failure(f"按下前发现最前面的不是「{who}」的会话，没发")
            voice_bar.record(pcm, rate, where, sd)
            return _RepResponse.success("已发送")
        got = self._send_sure(who, send, "语音", tries=1)
        if got and self._recorded_nothing(user, self._mine(user, "语音") - before):
            return _RepResponse.failure("语音条发出去了，但录进去是空的，查一下微信用的是不是 CABLE Output")
        return got

    def _recorded_nothing(self, user, new):
        """把刚发的那条从库里取回来听听。取不到就算了，不当成坏的。"""
        try:
            shard, msg_id = max(new, key=lambda n: n[1])
            pcm, _ = owner_send.sound(owner_media.voice(self.media, user, msg_id, shard))
        except owner_send.Silent:
            return True
        except Exception as ex:
            log("WARNING", f"语音条发了，但没法回听：{type(ex).__name__}: {ex}")
        return False

    # -- 翻记录 ----------------------------------------------------------------
    def history(self, who, hours=None):
        """某个会话最近几小时的消息，没说几小时就是库里的全部，旧的在前。直接读微信库，机器人停着时的也有。"""
        user, since = self._resolve_user(who), time.time() - hours * 3600 if hours else 0
        size = 200 if hours else 1 << 31
        while True:                      # 先少取，不够再翻倍，免得每次都读几千条
            rows = self._db.get_messages(user, limit=size)
            if len(rows) < size or rows[-1]["create_time"] < since:
                break
            size *= 4
        return self._tidy(user, [m for m in rows if m["create_time"] >= since])

    def rooms(self):
        """小黑现在在的群：{编号: {name 群名, count 人数}}。直接读微信库。"""
        rel = next(r for r, path, _ in self._db._db_files if os.path.basename(path) == "contact.db")
        conn = self._db._open(rel)
        try:
            rows = conn.execute("SELECT c.username, c.nick_name, COUNT(*), MAX(u.username = ?) FROM contact c JOIN chatroom_member m ON m.room_id = c.id "
                                "JOIN contact u ON u.id = m.member_id WHERE c.username LIKE '%@chatroom' GROUP BY c.id", (self._self_wxid,)).fetchall()
        finally:
            conn.close()
        return {r[0]: {"name": (r[1] or "").strip(), "count": r[2]} for r in rows if r[3]}

    def recent(self, who, count):
        """某个会话最近的 count 条，旧的在前。"""
        user = self._resolve_user(who)
        return self._tidy(user, self._db.get_messages(user, limit=count))

    def find(self, who, key):
        """按微信的编号找一条：引用的那张图、那份记录可能是好几天前的。样子跟 recent 里的一样，没有是空的。"""
        user = self._resolve_user(who)
        rows, maps = self._db._run_msg_query(user, lambda tables: (self._db._shard_rows(tables, "WHERE server_id=?", (int(key),)), self._db._shard_maps(tables))) or ((), {})
        return self._tidy(user, [self._db._msg_row_to_dict(rows[0], maps)])[0] if rows else None

    def missed(self, who, count):
        """最近 count 条里，这次起来接上之前的那些：停着的时候来的，监听不会再给。"""
        user = self._resolve_user(who)
        return self._tidy(user, [m for m in self._db.get_messages(user, limit=count) if int(m["sort_seq"]) <= self._first.get(user, float("inf"))])

    def _tidy(self, user, rows):
        out = []
        for m in sorted(rows, key=lambda m: m["sort_seq"]):
            wxid = m.get("sender_username") or ""
            p = wx_content.parse(m.get("content"), wxid, plain=m.get("type") == "文本")
            at = self._at(user, p, m.get("at"))
            who_said = "系统" if p.kind in ("system", "pat") or m.get("type") == "系统消息" else (
                self.nickname if wxid == self._self_wxid else self._called(user, wxid))
            inside = "；".join(f'{one["sender"]}：{one["text"]}' for one in p.record)       # 转发的聊天记录：里面说了什么也让小黑看得到个大概
            out.append({"time": datetime.fromtimestamp(m["create_time"]), "sender": who_said, "text": f"{p.full}｜{inside}" if inside else p.full, "own": p.text,
                        "kind": "system" if who_said == "系统" else p.kind, "me": wxid == self._self_wxid, "wxid": wxid,
                        "id": m.get("local_id"), "shard": m.get("shard"), "at": at, "at_me": self._self_wxid in (m.get("at") or ()),
                        **({"sticker": p.sticker} if p.sticker else {}), **({"thing": key} if (key := _thing(p, m)) else {}), **({"record": p.record, "card": p.card} if p.record else {}),
                        **({"md5": p.file[0], "size": p.file[1]} if p.file else {}), **({"puller": p.puller} if p.puller else {})})
        return out

    @send_turn.in_turn
    @awake
    def SendFiles(self, who=None, filepath=None, **kw):
        name = self._window_name(who)
        return self._rep.SendFiles(filepath=filepath, who=name) if name else _RepResponse.failure(f"「{who}」有重名的，没发")

    # -- 监听（回调模型） ------------------------------------------------------
    def _message(self, mdict, user, behind=list):
        cn_type = mdict.get("type")
        sender_wxid = mdict.get("sender_username") or ""
        # self 判断用 sender_username==自己wxid（可靠）；sender_id 在
        # 文件传输助手里自己发的是 1 不是 2，不能用。
        p = wx_content.parse(mdict.get("content"), sender_wxid, plain=cn_type == "文本")
        at = self._at(user, p, mdict.get("at"))
        if p.pat[1:] == (self._self_wxid,) and p.pat[0] not in ("", self._self_wxid):      # 拍的是小黑：当 TA 说了句话。拍别人的还是系统消息
            attr, sender_wxid, p.text = "friend", p.pat[0], PATTED
        elif cn_type == "系统消息" or p.kind in ("system", "pat"):
            attr = "system"
        elif sender_wxid and sender_wxid == self._self_wxid:
            attr = "self"
        else:
            attr = "friend"
        # 发送人显示名：dict 没有 sender_name，用 sender_username 还原
        if attr == "self":
            sender_disp = self.nickname
        elif sender_wxid:
            sender_disp = self._called(user, sender_wxid)
        else:
            sender_disp = self._display_name(user)
        return CompatMsg(
            attr=attr,
            type="system" if attr == "system" else p.kind,
            content=p.full,
            own_text=p.text,
            quotes_me=bool(p.quote) and (p.quote_from == self._self_wxid if p.quote_from
                                         else p.quote.startswith(f"{self.nickname}: ")),
            sticker=p.sticker,
            thing=_thing(p, mdict),
            joined=p.joined,
            sender=sender_disp,
            sender_wxid=sender_wxid,
            at=at,
            at_me=self._self_wxid in (mdict.get("at") or ()),
            id=mdict.get("local_id"),
            shard=mdict.get("shard"),
            time=datetime.fromtimestamp(mdict["create_time"]) if mdict.get("create_time") else None,
            note=mdict.setdefault("note", {}),
            behind=behind,
        )

    def _behind(self, listener, user):
        """这个会话里已经收到、还没轮到的，按先后。只看不拿，轮到时照样一条条来。"""
        q = listener._worker_queues[user]
        with q.mutex:
            waiting = [one[0] for one in q.queue if isinstance(one, tuple)]
        return [self._message(m, user) for m in waiting]

    def _make_wrapper(self, user: str, display: str):
        def wrapper(mdict: dict, _lst):
            try:
                m = self._message(mdict, user, lambda: self._behind(_lst, user))
                chat_type = "group" if user.endswith("@chatroom") else "friend"
                c = CompatChat(self, display or self._display_name(user), chat_type, wxid=user)
                cb = self._callbacks.get(user)
                if cb:
                    cb(m, c)
            except Exception as e:
                wxlog.error(f"[wxauto_compat] 回调包装出错：{e}\n{traceback.format_exc()}")
        return wrapper

    def AddListenChat(self, nickname=None, callback=None, **kw):
        user = self._resolve_user(nickname)
        self._callbacks[user] = callback
        self._listen_users.add(user)
        # 记下显示名映射（nickname 是 bot/config 认识的名字）
        if nickname:
            self._name2user[nickname] = user
            self._user2name[user] = nickname  # bot 给的名字最权威，直接覆盖
        self._listener._watermark[user] = self._start_from(user)
        self._first.setdefault(user, self._listener._watermark[user])
        self._listener.add_listener(user, self._make_wrapper(user, nickname))
        return {"status": "success", "message": ""}

    def _start_from(self, user):
        """从哪条以后开始收。上回收到哪条存着盘：停着这会儿来的、BACK_SECONDS 以内的，接着收，跟没停过一样；再早的只留在记录里。

        文件传输助手里是给机器人下的命令，头一回接的会话没有上回，都从现在开始。
        """
        rows, done = self._db.get_messages(user, limit=200), self._listener._watermark.get(user, 0)
        latest = max((int(m["sort_seq"]) for m in rows), default=0)
        if user == "filehelper" or not done:
            return max(latest, done)
        old = [int(m["sort_seq"]) for m in rows if int(m["create_time"]) < time.time() - BACK_SECONDS]
        if len(rows) == 200 and not old:                 # 停着的工夫说了太多，只收这么多
            old = [min(int(m["sort_seq"]) for m in rows)]
        return max([done, *old])

    def RemoveListenChat(self, nickname=None, **kw):
        user = self._resolve_user(nickname)
        wrapper = None
        try:
            # replica remove_listener 需要 callback 引用；没有就整体不管，靠回调里判断
            self._callbacks.pop(user, None)
            self._listen_users.discard(user)
        except Exception as e:
            wxlog.warning(f"RemoveListenChat 清理失败：{e}")
        return {"status": "success", "message": ""}

    def StartListening(self, **kw):
        if not self._listening:
            self._listener.start()
            self._listening = True

    def StopListening(self, **kw):
        if self._listening:
            self._listener.stop()
            self._listening = False

    # -- 子窗口（bot 用来校验监听是否注册成功） --------------------------------
    def GetAllSubWindow(self):
        return [CompatChat(self, self._user2name.get(u, u),
                           "group" if u.endswith("@chatroom") else "friend")
                for u in self._listen_users]

    def GetSubWindow(self, nickname=None):
        user = self._resolve_user(nickname)
        if user in self._listen_users:
            return CompatChat(self, nickname or self._display_name(user),
                              "group" if user.endswith("@chatroom") else "friend")
        return None

    # -- bot 的另一条收消息路径 / 朋友圈 / 杂项（占位，先保证不炸） -------------
    def GetListenMessage(self):
        return {}

    def GetNextNewMessage(self, filter_mute=False, callback=None, **kw):
        return {}

    def GetAllMessage(self):
        try:
            return self._rep.GetAllMessage()
        except Exception:
            return []

    def Moments(self, *a, **k):
        try:
            return self._rep.Moment
        except Exception:
            return None

    def ChatWith(self, who=None, **kw):
        return True

    def SwitchToChat(self, *a, **k):
        return True


class GroupListener(Listener):
    """保留 SDK 的逐群队列，不注册全局监听，不与其他入口共用进度文件。"""

    def __init__(self, groups):
        super().__init__(groups.db, interval=group_adapter.INTERVAL, watermark_file='', max_retries=0)
        self.groups = groups

    def _poll_once(self):
        self.groups.poll(self)


class GroupChat(CompatChat):
    """每个回调只持有本次订阅的发送资格。旧窗口不能借用重新注册后的订阅。"""

    def __init__(self, wx, sub):
        super().__init__(wx, sub.name, 'group', sub.uid)
        self._subscription = sub

    def SendMsg(self, msg, at=None, name=''):
        return self._wx.SendMsg(msg, self._subscription.name, at, name, subscription=self._subscription)

    def SendFiles(self, filepath=None):
        return self._wx.send_private_file(filepath, self._subscription.name, 'file', subscription=self._subscription)


class GroupWeChat:
    """只复用消息转换与按群查询。不继承旧客户端的私聊、转发和管理操作。"""

    _message = WeChat._message
    _behind = WeChat._behind
    _called = WeChat._called
    _at = WeChat._at
    _in_room = WeChat._in_room
    _display_name = WeChat._display_name
    _tidy = WeChat._tidy
    history = WeChat.history
    recent = WeChat.recent
    find = WeChat.find
    members = WeChat.members
    _mine = WeChat._mine

    def __init__(self, reader, account, rooms, *, allow_send=False, media=None):
        if type(allow_send) is not bool:
            raise ValueError('发送开关必须是布尔值')
        self.groups = group_adapter.Groups(reader, account, rooms)
        self._db, self.media = self.groups.db, media
        self.nickname, self._self_wxid = self.groups.nickname, account
        self._user2name = {uid: name for name, uid in self.groups.rooms.items()}
        self._members = {}
        self._listener = None
        self._window = None
        if allow_send:
            from group_window import Windows
            self._window = Windows(self, WeChatGUI())

    def IsOnline(self):
        try:
            return self.groups.online() and (not self._window or self._window.linked())
        except Exception:
            return False

    def GetMyInfo(self):
        if not self.IsOnline():
            raise RuntimeError('账号已变或群入口停用')
        return {'id': self._self_wxid, 'nickname': self.nickname}

    def _resolve_user(self, name):
        uid = self.groups.rooms.get(name, name)
        if uid not in self.groups.active or not self.groups.title(uid):
            raise ValueError('群未接入或已退出')
        return uid

    def title(self, who):
        return self.groups.title(self._resolve_user(who))

    def follow(self, name, room):
        if not room or self.groups.rooms.get(name) != room:
            raise ValueError('请按原有群编号注册')

    def StartListening(self, **kw):
        if not self.IsOnline():
            raise RuntimeError('群入口未就绪')
        if self._listener is None:
            self._listener = GroupListener(self.groups)
        self._listener.start()

    def StopListening(self, **kw):
        listener = self._listener
        if listener:
            with self.groups.lock:
                self._listener = None
                for uid in tuple(self.groups.active):
                    self.groups.drop(listener, uid)
            listener.stop()
            self._members.clear()

    def AddListenChat(self, nickname=None, callback=None, **kw):
        if not callable(callback) or nickname not in self.groups.rooms:
            raise ValueError('请提供已选群及回调')
        if self._listener is None:
            self._listener = GroupListener(self.groups)

        def deliver(row, source, sub):
            def pending():
                return self._behind(source, sub.uid) if self.groups.current(sub) else []

            msg = self._message(row, sub.uid, pending)
            if self.groups.current(sub) and msg.attr != 'self':
                callback(msg, GroupChat(self, sub))

        self.groups.subscribe(self._listener, nickname, deliver)
        return _RepResponse.success('已注册')

    def RemoveListenChat(self, nickname=None, **kw):
        uid = self.groups.rooms.get(nickname)
        if not uid or self._listener is None:
            return _RepResponse.failure('未注册该群')
        self.groups.drop(self._listener, uid)
        self._members.pop(uid, None)
        return _RepResponse.success('已停止该群')

    def GetSubWindow(self, nickname=None):
        uid = self.groups.rooms.get(nickname)
        sub = self.groups.active.get(uid)
        if sub and self.groups.title(uid) and self.groups.current(sub):
            return GroupChat(self, sub)
        return None

    def GetAllSubWindow(self):
        return [chat for name in self.groups.rooms if (chat := self.GetSubWindow(name))]

    def _send(self, who, kind, value, subscription=None):
        sub = self.groups.active.get(self.groups.rooms.get(who))
        listener = self._listener
        if subscription is not None and sub is not subscription:
            return _RepResponse.failure('订阅已失效')
        if (not self._window or not sub or not listener or not listener._thread
                or not listener._thread.is_alive() or kind not in group_adapter.KINDS or not value):
            return _RepResponse.failure('未启用发送、未在监听或内容无效')
        with send_turn.LINE.turn(who):
            result = self._window.send(sub, kind, value)
        if result is True:
            return _RepResponse.success('已确认')
        if result is False:
            return _RepResponse.failure('未确认群窗口或输入内容')
        response = _RepResponse.failure('发送结果未确认，不重发')
        response['uncertain'] = True
        return response

    def SendMsg(self, msg, who=None, at=None, name='', *, subscription=None, **kw):
        if not isinstance(msg, str) or not msg.strip():
            return _RepResponse.failure('正文为空')
        if at:
            if not name:
                return _RepResponse.failure('缺少称呼')
            msg = f'{name}，{msg}'
        return self._send(who, 'text', msg, subscription)

    send_private = SendMsg  # 兼容旧业务方法名，仍然只认已注册的群

    def send_at(self, msg, who, wxid, name):
        return self.SendMsg(msg, who, at=wxid, name=name)

    def send_private_file(self, path, who, kind, *, subscription=None):
        if (kind == 'text' or not isinstance(path, (str, os.PathLike))
                or not os.path.isfile(path) or os.path.islink(path)):
            return _RepResponse.failure('需要有效的本地附件')
        return self._send(who, kind, path, subscription)

    def SendFiles(self, who=None, filepath=None, **kw):
        return self.send_private_file(filepath, who, 'file')

    def missed(self, *args):
        return []  # 仅从本次订阅起点开始处理

    resend_lost = missed

    def show_private(self, *args):
        return False

    def open_record(self, *args):
        return '仅支持已下载的媒体'

    open_video = open_record

    def send_private_voice(self, *args, **kwargs):
        return _RepResponse.failure('群适配未开启此操作')

    send_all = kick = send_private_voice

    def role(self, *args):
        return ''
