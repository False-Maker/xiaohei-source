# -*- coding: utf-8 -*-
"""一镇子假的群：真的监听线程、真的主程序、真的排队和限速，微信和模型是假的，钟快 SPEED 倍。不碰微信、不联网。

    t = Town(目录, 设置)            # 设置跟 agent.json 一样
    t.say(3, "甲群", "u1", "小黑 在吗")      # 第 3 秒说的
    t.run()                       # 演到都答完、都发完
    t.sent                        # [Sent(at 第几秒, who 哪个会话, text)]

模型怎么答由 brain(哪一种, 他是谁, 他那句, 能用的工具) 定：返回要说的话，或者 (工具, 参数)。哪一种：答、合。
"""
import contextlib
import json
import os
import random
import sqlite3
import re
import sys
import threading
import time as real_time
from collections import namedtuple
from datetime import datetime as real_datetime, timedelta
from types import SimpleNamespace as NS
from unittest import mock

SPEED = 60
Sent = namedtuple("Sent", "at who text")
QUOTE = "<msg><appmsg><title>{}</title><type>57</type><refermsg><type>1</type><displayname>{}</displayname><chatusr>{}</chatusr><content>{}</content></refermsg></appmsg></msg>"


class Clock:
    """样子跟 time 模块一样。"""

    def __init__(self, start):
        self.zero, self.real = start.timestamp(), real_time.monotonic()

    def time(self):
        return self.zero + (real_time.monotonic() - self.real) * SPEED

    monotonic = time

    @staticmethod
    def sleep(s):
        real_time.sleep(max(s, 0) / SPEED)

    def __getattr__(self, name):
        return getattr(real_time, name)


class Condition(threading.Condition):
    def wait(self, timeout=None):
        return super().wait(None if timeout is None else timeout / SPEED)


class Town:
    THINK, OPEN = 8, 1.5           # 秒：想一句多久，点开一个会话多久
    owner = "boss"                 # 每个群的群主是谁

    def __init__(self, folder, agent, start=real_datetime(2026, 12, 26, 14, 0), brain=None, private=None, seed=1, atme="@小黑"):
        import agent_core as A
        import agent_glue as G
        import agent_tasks as T
        import group_make as K
        import group_route
        from pathlib import Path
        import group_talk
        import job_asks
        import send_turn as S
        import wxauto_compat as X
        import wxbot_core as W
        from wechatauto.db import Listener
        self.undo, self.lines, self.sent, self.logs, self.asked, self.given, self.peers = [], [], [], [], [], [], {}
        self.patch(group_route, "BOX", Path(folder) / "群交件")
        self.start, self.clock, self.names, self.brain, self.lock = start, Clock(start), agent["names"], brain or self.plain, threading.Lock()
        self.rows, self.n, self.opened, self.private, self.thinking = {}, 0, "", private or {}, threading.Semaphore(2)
        clock = self.clock
        now = type("Now", (real_datetime,), {"now": classmethod(lambda c, tz=None: real_datetime.fromtimestamp(clock.time(), tz))})
        for m in (A, G, T, K, group_talk, job_asks, S, X, W, X.rhythm):
            for name, new in (("time", clock), ("datetime", now), ("log", lambda level="INFO", message="", *a, **k: self.logs.append((self.at(), level, str(message))))):
                if hasattr(m, name):
                    self.patch(m, name, new)
        self.patch(S, "threading", NS(Condition=Condition, local=threading.local))
        for name, new in (("_rng", random.Random(seed)), ("_save_locked", lambda: None), ("_loaded", True), ("_stamps", []), ("_last_write", 0.0)):
            self.patch(X.rhythm, name, new)
        self.patch(S, "LINE", S.Line(X.rhythm))
        if hasattr(S, "private"):
            self.patch(S, "private", S.private)             # 建主程序时会换掉，演完换回来
        self.patch(A, "ask_brain", lambda cfg, said, who, stickers=(): clock.sleep(6) or (f"私聊回：{said}", [], None))
        self.patch(A, "_brain", mock.Mock(side_effect=OSError("假的，没有小助手")))

        w = self.w = X.WeChat.__new__(X.WeChat)
        w._members = {}
        w.nickname, w._self_wxid, w._name2user, w._user2name, w._listen_users, w._callbacks, w._first = "小黑", "me", {}, {}, set(), {}, {}
        w.media, w._keepalive = None, NS(on=lambda cold: contextlib.nullcontext())
        db = w._db = NS(get_messages=lambda user, limit: list(reversed(self.rows.get(user, [])[-limit:])), search_contact=lambda name: [{"username": u, "nick_name": n} for u, n in self.names.items() if n == name], get_nickname=lambda u: self.names.get(u, u), _contact_conn=self.contacts,
                        get_new_messages=lambda user, since_seq: [dict(m) for m in self.rows.get(user, []) if m["sort_seq"] > since_seq])
        box = NS(SetFocus=lambda: None, SendKeys=lambda k, waitTime=0: k == "{Enter}" and self.enter(), text="")
        uia = NS(open_chat=self.open, current_chat=lambda: self.opened, _chat_input=lambda: box, ensure_window=lambda: True, _paste_into=lambda b, text: setattr(b, "text", text),
                 _read_edit_value=lambda b: b.text, _paste_landed=lambda b, text: (b.text == text, b.text, 1.0))
        self.box = box
        w._gui = NS(is_alive=lambda: True, _get_uia=lambda: uia, _uia_has_draft=lambda b: True, copy_files_to_clipboard=lambda p: True)
        w._rep = NS(SendMsg=lambda msg, who, at=None: (self.open(who), self.type(msg)) and X._RepResponse.success("ok"))
        self.listener = w._listener = Listener(db, interval=0.5 / SPEED, watermark_file="")

        here = os.getcwd()
        A.write_json(os.path.join(folder, "bot", "config", "agent.json"), {k: v for k, v in agent.items() if k != "names"})
        os.chdir(os.path.join(folder, "bot"))
        try:
            b = self.b = W.WXBot.__new__(W.WXBot)
            b._init_agent()
        finally:
            os.chdir(here)
        groups = [r["name"] for r in agent["rooms"].values()]
        b.config = mock.MagicMock(group=groups, group_switch=True, listen_list=[], cmd="文件传输助手", AtMe=atme, AllListen_switch=False, group_keyword_switch=False, group_reply_at=True,
                                  group_listen_only=False, custom_forward_switch=False, memory_switch=False, merge_reply_switch=False, group_split_reply_switch=False, group_reply_at_msg=False,
                                  group_reply_quote=False, group_image_recognition_switch=False, clean_ai_reply_switch=False)
        b.config.split_long_text = lambda t, n=1500: [t[i:i + n] for i in range(0, len(t), n)]
        b.wx, b.reply_count_store, b.msg_received_count, b.msg_replied_count, b.memory_manager = w, W.ReplyCountStore.__new__(W.ReplyCountStore), 0, 0, None
        self.errors, b._private = [], self.private
        b.is_err = lambda *a: self.errors.append(a)
        b._get_group_prompt = lambda g: "人设"
        b._call_api_with_fallback = lambda *a, **k: self.errors.append(("退回普通问答了",)) or "普通问答"
        b.tasks._call, b.stickers = self.peer, NS(fill=lambda rows: rows)
        b.agent.answer_api = b.agent.api = lambda: (NS(responses=NS(create=self.create)), "m", "")
        b.agent.history = lambda group, hours: []
        for name in groups:
            b._add_listen_chat_once(name, "群组")
        for name in self.private.values():
            w._name2user[name] = self.room(name)
            w._user2name[self.room(name)] = name
            w.AddListenChat(name, b.message_handle_callback)

    def patch(self, *a):
        p = mock.patch.object(*a)
        p.start()
        self.undo.append(p.stop)

    def close(self):
        self.listener.stop()
        for f in reversed(self.undo):
            f()

    def at(self):
        return round(self.clock.time() - self.clock.zero, 1)

    def room(self, name):
        """会话的编号：群是 名字@chatroom，私聊就是那个人的编号。"""
        return next((u for u, n in self.names.items() if n == name), f"{name}@chatroom")

    # ---- 假的微信 ----
    def put(self, user, wxid, text, kind="文本"):
        with self.lock:
            self.n += 1
            self.rows.setdefault(user, []).append({"local_id": self.n, "shard": "0", "sort_seq": self.n, "type": kind, "content": text, "sender_username": wxid, "sender_id": 1, "create_time": self.clock.time(),
                                                 "at": ("me",) if "@小黑" in text or "@Lyra" in text else ()})

    def open(self, who):
        self.clock.sleep(self.OPEN)
        self.opened = who
        return True

    def enter(self):
        text, self.box.text = self.box.text, ""
        return self.land("文本", text) if text else self.land("图片", "[图片]")

    def type(self, text):
        sys.modules["wechatauto.rhythm"].gate("send")
        return self.land("文本", text)

    def land(self, kind, text):
        self.sent.append(Sent(self.at(), self.opened, text))
        self.put(self.room(self.opened), "me", text, kind)
        return True

    # ---- 假的模型、假的小助手 ----
    @staticmethod
    def plain(how, who, said, tools):
        return f"答{who}：{said}"

    def create(self, input, tools=(), **k):
        """按提示里的样子认是哪一种问法。回一句要想 THINK 秒，同时最多想两句，跟小助手一样。"""
        text, can = str(input[-1].get("content") or ""), {t.get("name") or t["type"] for t in tools}
        if "只回答一个字" in str(input[0].get("content")):
            self.clock.sleep(2)
            return NS(output=[], output_text="是" if self.brain("听", "", text.split("要判断的这句：\n")[-1], can) else "否")
        with self.thinking:
            self.clock.sleep(self.THINK)
        line = re.compile(r"\[\d\d-\d\d \d\d:\d\d\] (.*?)(?:#\d+)?(?:〔(.*?)〕)?: (.*)")
        if "攒了下面几句" in text:
            out = []
            for m in re.finditer(r"^【(\d+)】(（能派活）)?(\[.*)$", text, re.M):
                who, _, said = line.fullmatch(m[3]).groups()
                got = self.brain("合", who, said, {"assign_task"} if m[2] else set())
                out.append(f"【{m[1]}】" + (got if isinstance(got, str) else "单独"))
            self.asked.append(("合", len(out), can))
            return NS(output=[], output_text="\n".join(out))
        if input[-1].get("type") == "function_call_output":              # 工具没接下，把原因说给他听
            return NS(output=[], output_text=input[-1]["output"])
        current = [line.fullmatch(part).groups() for part in text.split("现在要你回的是这一句：\n")[-1].splitlines()]
        who, said = current[0][0], '；'.join(one[2] for one in current)
        self.asked.append(("答", said, can))
        got = self.brain("答", who, said, can)
        if isinstance(got, str):
            return NS(output=[], output_text=got)
        call = NS(type="function_call", name=got[0], arguments=json.dumps(got[1]), call_id="c")
        call.model_dump = lambda **_: {"type": "function_call", "name": call.name}
        return NS(output=[call], output_text="")

    def peer(self, do, timeout=0, **a):
        if do == "give":
            self.given.append(a)
            return {"id": f"j{len(self.given)}", "state": "在干"}
        if do == "jobs":
            return []
        return [{"name": "Win小黑", "me": True, "online": True, "projects": ["示例项目甲", "杂事"]}]

    def contacts(self):
        """假的通讯录：names 里的人哪个群都在，群主都是 owner。"""
        conn = sqlite3.connect(":memory:")
        conn.executescript("CREATE TABLE chat_room(id INTEGER PRIMARY KEY, username TEXT, ext_buffer BLOB, owner TEXT); CREATE TABLE chatroom_member(room_id, member_id); CREATE TABLE contact(id INTEGER PRIMARY KEY, username, remark, nick_name);")
        conn.executemany("INSERT INTO contact VALUES (?, ?, '', ?)", [(n, w, name) for n, (w, name) in enumerate([("me", "小黑"), *self.names.items()])])
        conn.executemany("INSERT INTO chat_room VALUES (?, ?, NULL, ?)", [(n, room, self.owner) for n, room in enumerate([*self.rows, *self.b.agent_set.data["rooms"]])])
        conn.execute("INSERT INTO chatroom_member SELECT chat_room.id, contact.id FROM chat_room, contact")
        return conn

    # ---- 演 ----
    def say(self, at, where, wxid, text, kind="文本", quote=None):
        """quote：(谁的编号, 他那句)。"""
        if quote:
            text, kind = QUOTE.format(text, self.names.get(quote[0], "小黑"), *quote), "引用"
        self.lines.append((at, self.room(where), wxid, text, kind))

    def do(self, at, what):
        """第 at 秒另开一条线程干点别的。"""
        self.lines.append((at, what, "", "", ""))

    def run(self, seconds=20):
        """seconds：真的钟最多等多久。"""
        self.listener.start()
        end, busy = real_time.monotonic() + seconds, []
        self.clock.real = real_time.monotonic()
        for at, user, wxid, text, kind in sorted(self.lines, key=lambda x: x[0]):
            self.clock.sleep(at - (self.clock.time() - self.clock.zero))
            if callable(user):
                busy.append(threading.Thread(target=user, daemon=True, name="make"))
                busy[-1].start()
            else:
                self.put(user, wxid, text, kind)
        quiet = 0
        while quiet < 5:
            if real_time.monotonic() > end:
                raise TimeoutError(f"演了 {seconds} 秒还没完")
            real_time.sleep(0.01)
            done = all(self.listener.watermark.get(u, 0) >= rows[-1]["sort_seq"] for u, rows in list(self.rows.items()) if rows)
            quiet = quiet + 1 if done and not any(t.name in ("make", "deliver") for t in threading.enumerate()) else 0
        return self.sent

    def to(self, who):
        return [s for s in self.sent if s.who == who]

    def first(self, who, words):
        """带着这几个字的头一条是第几秒发出去的。"""
        return next((s.at for s in self.to(who) if words in s.text), None)
