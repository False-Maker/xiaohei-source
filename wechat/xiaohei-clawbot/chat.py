# -*- coding: utf-8 -*-
"""一个人的窗口：收他的话、一句句答、发出去，没送到的留着补。

这个人的事都在 状态/<名字>.json 一份里，每走一步存一次盘，重启接得上：
    buf      收到哪了；seen 收过的编号，同一条不收两遍
    inbox    收下还没答完的。started 是动过手的：重启后不再答一遍（可能已经派了活），只说一声没答完
    out      要发还没送到的，一份一份排着；told 是送到了的编号，同一份不发两遍
    context  他最近一句带的 context_token，主动说话得带着；closed 是那头不收了，等他下回开口
    drawing  正画着的图。重启了画不完，说一声
    rows     最近 80 句，跟微信库读出来的一个样子；带图、文件、视频的，things 里是协议里那一样原样，取东西凭它
"""
import hashlib
import json
import logging
import threading
import time
import uuid
from datetime import datetime

import ilink
import official_private
import friend_relay
import relay
import reply_progress
import turns
import voices
from agent_core import write_json
from plain_text import plain
from wx_common import selected_quote, notice_text, SHORT_REPLY

NAME = "小黑"
ROWS, SEEN, TOLD = 80, 500, 300
PART = 1500                  # 一条最多多少字
LATE = 600                   # 秒：收到时已经是这么久以前说的，不一句句回，只说一声看到了；没送到的拖过这么久再补，写明是几点的
AGAIN = 30                   # 秒：没连上，隔多久再发
ROUNDS = 3                   # 图和文件没传上去，隔 AGAIN 秒再来，一共几轮；不挡别的话
REFUSED = 2                  # 传上去了可那头不收，他开口两回都这样，就改说一句
STALE_AGAIN = 3600           # 秒：登录过期了，隔多久再试一回；重新扫了码马上接上
REPLY = "回 "                # 答他的话排在主动说的前面
MOST = 10                    # 他开口一次，那头只收这么多条，再发就回 ret=-2，此处保守限流
NEARLY = "\n\n（微信只让我连着发十条，快满了。随便回一句，后面的才发得出去。）"
KIND = {ilink.TEXT: "text", ilink.IMAGE: "image", ilink.VOICE: "voice", ilink.FILE: "file", ilink.VIDEO: "video"}
LABEL = {"image": "[图片]", "voice": "[语音，没听清]", "file": "[文件]", "video": "[视频]"}
log = logging.getLogger("clawbot")


def said(item):
    """收件线程只取已有文字，没字的语音在答复线程里听。"""
    kind = KIND.get(item.get("type")) if type(item.get("type")) is int else None
    data = item.get(f"{kind}_item")
    data = data if isinstance(data, dict) else {}
    if kind == "text":
        return str(data.get("text") or "")
    if kind == "voice":
        text = voices.tidy(data.get("text"))
        return f"[语音：{text}]" if text else LABEL["voice"]
    if kind == "file":
        return f"[文件] {data.get('file_name') or ''}".strip()
    return LABEL.get(kind, "")


class Chat:
    limit = MOST

    def progress_ready(self):
        return (self.polled is not None and 0 <= time.monotonic() - self.polled < 60
                and official_private.online(self, reserve=2) and not self.live_notices
                and self.signal_context == self.d["context"] and not self.friend_pending)

    def __init__(self, hub, wxid, name):
        self.hub, self.wxid, self.name, self.who, self.group = hub, wxid, name, hub.set.who(wxid), f"私聊-{name}"
        self.file = hub.home / "状态" / f"{name}.json"
        self.lock, self.sending, self.wake = threading.RLock(), threading.Lock(), threading.Event()
        self.d = {"bot": "", "user": "", "buf": "", "context": "", "closed": False, "seen": [], "inbox": [], "out": [], "told": [], "drawing": [], "rows": []} | self._read()
        self.dead, self.again, self.state, self.heard = "", 0, "没绑", 0
        self.activity = reply_progress.Activity(self)
        self.card_since, self.card_after, self.card_until = time.time(), 0, 0
        self.live_notices, self.polled = set(), None
        self.friend_pending = None
        self.friend_codes = set()
        self.live_questions = set()
        self.sequence = 0
        self.last_long = 0
        self._session, self.signal_context = None, ""   # 临时状态不重放落盘的旧上下文
        self.acknowledging = set()     # 只记正在交的回执，重启后靠盘上待确认记录和助手当前列表核对
        for row in self.d["inbox"]:
            if not row.get("started") and "single" not in row:
                row["standalone"] = True
                if row.get("kind") == "voice":
                    turns.classify(row, [("voice", row["own"])])

    def _read(self):
        try:
            return json.loads(self.file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}

    def save(self):
        write_json(self.file, self.d)

    # ---- 收 ----
    def login(self):
        """扫完码存下的那份。重新扫过的，收到哪、context_token 都从头来；换了个微信的，给原来那个微信的话也不要了。"""
        with self.lock:
            got = self.hub.login(self.name)
            if got and ((got["bot"], got["user"]) != (self.d["bot"], self.d["user"]) or self._session and self._session != got):
                if ("private_bound" in self.d and
                        (got["bot"], got["user"]) != (self.d["bot"], self.d["user"])):
                    self.d["private_revoked"] = True  # 保留原三元组，须重新核实才可恢复
                self.heard = 0
                if self.d["user"] not in ("", got["user"]):
                    for o in self.d["out"]:
                        if o["key"].startswith("通知 "):
                            self.d.setdefault("notice_users", {})[o["key"]] = self.d["user"]
                    self.live_questions.clear()
                    self.d.update(inbox=[], out=[], drawing=[], rows=[], seen=[], rebound=True)
                    self.d["told"] = [k for k in self.d["told"] if not k.startswith((REPLY, "图 "))]
                self.signal_context = ""
                self.card_until = 0
                self.friend_pending = None
                self.d.update(bot=got["bot"], user=got["user"], buf="", context="", closed=False)
                self.again = 0
                self.save()
            if got:
                self._session = got
            return got

    def _local(self, item):
        """缓存按本地身份和官方账号隔开；只给盘上的副本加记号，不改给微信的 item。"""
        identity = f"{self.wxid}\0{self.d['user']}"
        owner = hashlib.sha256(identity.encode()).hexdigest()[:20]
        return {**{k: v for k, v in item.items() if k != "ref_msg"}, "_scope": owner}

    def listen(self):
        """一直收。没绑就等着，断了隔一会儿再来，过期了等重新扫码。日志只在变样的时候写。"""
        stop, hello, tries = self.hub.stop, "", 0
        while not stop.is_set():
            login = self.login()
            if not login:
                self.state, self.dead = "没绑", ""
                stop.wait(2)
                continue
            if self.dead == login["token"] and time.monotonic() < self.again:
                stop.wait(2)
                continue
            start = time.monotonic()
            try:
                if hello != login["token"]:
                    self._hello(login)
                    hello = login["token"]
                got = self.hub.net.updates(login, self.d["buf"])
                if self.hub.login(self.name) != login:
                    continue
                if not got:  # Net.updates 读超时返回空字典，不算收到官方回包
                    self.state = "等待轮询回包"
                    stop.wait(1)
                    continue
            except ilink.Stale:
                self.expired(login)
            except Exception as ex:                             # 没料到的错也别让这条线程断了
                tries += 1
                if tries == 1:
                    log.warning("%s：收不了，%s，隔一会儿再试", self.name, ex if isinstance(ex, (ilink.Offline, ilink.Refused)) else type(ex).__name__)
                self.state = "没连上"
                stop.wait(min(2 ** tries, 60))
            else:
                if tries or self.state != "通着":
                    log.info("%s：通了", self.name)
                self.state, tries, self.dead, self.heard = "通着", 0, "", time.time()
                if self.hub.login(self.name) == login:          # 挂着等的工夫退了、换了的，这一批不要
                    self.take(got, login)
                if not got.get("msgs") and time.monotonic() - start < 1:
                    stop.wait(1)                                # 那头没挂着等，别一直打

    def _hello(self, login):
        try:
            self.hub.net.post(login, "ilink/bot/msg/notifystart", {})
        except ilink.Stale:
            raise
        except ilink.Refused as ex:
            log.warning("%s：打招呼那头没收，接着收话：%s", self.name, ex)

    def expired(self, login):
        self.state, self.again = "登录过期了，要重新扫码", time.monotonic() + STALE_AGAIN
        if self.dead != login["token"]:
            self.dead = login["token"]
            log.error("%s：登录过期了，要重新扫码", self.name)
            self.hub.lapsed(self, login)

    def take(self, got, login):
        """收下一批，先存盘再答。只认绑定的那个人，别人的、群里的都不理。"""
        with self.lock:
            if (login["bot"], login["user"]) != (self.d["bot"], self.d["user"]) or self.hub.login(self.name) != login:
                return
            fresh, things = 0, []
            busy = any(row.get("started") for row in self.d["inbox"])
            for m in got.get("msgs") or []:
                if not isinstance(m, dict) or m.get("message_type", 1) != 1:  # 只认本人，不回机器人或系统消息
                    continue
                if not login["user"] or m.get("from_user_id") != login["user"] or m.get("group_id"):
                    log.warning("%s：来了一句不是绑定的人说的，没理", self.name)
                    continue
                id = str(m.get("message_id") or m.get("client_id") or f"{m.get('create_time_ms')}-{m.get('seq')}")
                if id in self.d["seen"]:
                    continue
                self.d["seen"] = [*self.d["seen"], id][-SEEN:]
                self.sequence += 1
                # 后续消息在预览回执前就到了、带未知类型或多发一条，旧确认都不能再用。
                if self.friend_pending and self.sequence != self.friend_pending.sequence + 1:
                    self.friend_pending = None
                if ((m.get("to_user_id") and m["to_user_id"] != login["bot"]) or m.get("message_state", 2) != 2
                        or m.get("is_completed", True) is False
                        or any(isinstance(i, dict) and i.get("is_completed", True) is False
                               for i in (m.get("item_list") or []))):
                    self.friend_pending = None
                    continue
                if row := self._row(m, id):
                    row["sequence"] = self.sequence
                    row["direct"] = official_private.direct(m, row, login)
                    if row["direct"] and "seq" in m:
                        row["server_seq"] = int(m["seq"])
                    official_private.mark(self, row, m)
                    if not row["direct"]:
                        self.friend_pending = None
                    self.signal_context = "" if row["late"] else m.get("context_token") or ""
                    if self.signal_context:
                        self.d["context"], self.d["closed"], self.again = m["context_token"], False, 0
                        self.d.update(used=0, nearly=False)
                    elif not self.d["context"] and m.get("context_token"):
                        self.d["context"] = m["context_token"]
                    if busy:
                        row["busy"] = True
                    self.d["inbox"].append(row)
                    for one in self.expand(row):
                        self._keep(one)
                    things += row["things"]
                    fresh += 1
                else:
                    self.friend_pending = None
            self.d["buf"] = got.get("get_updates_buf") or self.d["buf"]
            self.save()
        if fresh:
            log.info("%s：收到 %d 句%s", self.name, fresh, f"，带着 {len(things)} 样图或者文件" if things else "")
            self.hub.media.early(things)
            self.wake.set()

    def _row(self, m, id):
        items = [i for i in m.get("item_list") or [] if isinstance(i, dict) and type(i.get("type")) is int and i["type"] in KIND]
        now = datetime.now()
        words = [(KIND[i["type"]], said(i)) for i in items]
        own = "\n".join(text for _, text in words if text).strip()
        record = any(isinstance(i, dict) and any(k in i for k in ("record_item", "chat_record", "record_info"))
                     for i in m.get("item_list") or [])
        if record:
            own = "[合并聊天记录]"
        if not own:
            return None
        ref = next((i["ref_msg"] for i in items if i.get("ref_msg")), {})
        if not isinstance(ref, dict):
            ref = {"title": "（引用的那句没取到）"}
        if not isinstance(ref.get("message_item"), dict):
            ref = {**ref, "message_item": {}} if ref else {}
        quote, old = self._quote(ref) if ref else ("", None)
        things = [self._local(i) for i in items if ilink.thing(i)]
        try:
            at = datetime.fromtimestamp(int(m["create_time_ms"]) / 1000) if m.get("create_time_ms") else now
        except (OSError, OverflowError, ValueError, TypeError):
            at = datetime.min   # 时钟坏了不能当刚发的命令执行
        row = {"id": id, "time": at.isoformat(), "got": now.isoformat(), "late": (now - at).total_seconds() > LATE, "sender": self.name, "wxid": self.wxid,
               "own": own, "text": f"{own} [引用 {quote}]" if quote else own, "quote": quote, "me": False,
               "kind": KIND[things[0]["type"]] if things else next((k for k, _ in words if k != "text"), "quote" if quote else "text"),
               "single": len(m["item_list"]) == 1, "things": things, "session": m.get("session_id") or ""}
        if not self.who:
            pending = self.hub.asks.now.get((self.group, self.wxid))
            row["pending"] = pending["id"] if pending else ""
        if ref:
            row["ref_id"] = str(ref.get("svr_id") or (ref.get("message_item") or {}).get("msg_id") or "")
        if record:
            row.update(kind="record", note=True, record=True, standalone=True, things=[], single=False)
            return row
        if old and all(ilink.thing(old) != ilink.thing(i) for i in things):
            things.append(old)
            row["quoted"] = True
        turns.classify(row, words)
        if any(k in ("image", "file", "video") and not ilink.thing(i) for (k, _), i in zip(words, items)):
            row["missing"] = True
            row["standalone"] = True
        if any(k == "voice" for k, _ in words):
            row["voice"] = True
            if any(k == "voice" and text == LABEL["voice"] for k, text in words):
                row["unheard"] = [{k: v for k, v in i.items() if k != "ref_msg"} for i in items]
        return row

    def hear(self, row):
        items = row["unheard"]
        words = []
        for item in items:
            kind, text = KIND[item["type"]], said(item)
            if kind == "voice":
                heard = voices.tidy(self.hub.media.voice(item))
                text = f"[语音：{heard}]" if heard else LABEL["voice"]
            words.append((kind, text))
        with self.lock:
            if not any(m is row for m in self.d["inbox"]):
                return
            own = "\n".join(text for _, text in words if text).strip()
            row.update(own=own, text=f"{own} [引用 {row['quote']}]" if row["quote"] else own)
            del row["unheard"]
            turns.classify(row, words)
            official_private.mark(self, row)
            updated = {r["id"]: r for r in self.expand(row)}
            for old in self.d["rows"]:
                if old["id"] in updated and not old["me"]:
                    new = updated[old["id"]]
                    if row.get("friend_note"):
                        old.update(own="（好友带话）", text="（好友带话）", note=True, things=[], quote="")
                    else:
                        old.update(own=new["own"], text=new["text"], note=bool(row.get("note")), mixed_confirm=bool(row.get("mixed_confirm")))
            self.save()

    @staticmethod
    def expand(row):
        """同条多附件按发送顺序编号，引用的那样放最后；不可覆盖本次新附件。"""
        yield {**row, "things": row["things"][:1]}
        for n, item in enumerate(row["things"][1:], 1):
            quoted = row.get("quoted") and n == len(row["things"]) - 1
            text = ("引用的" if quoted else "") + said(item)
            yield {**row, "id": f"{row['id']}-{n}", "own": text, "text": text, "quote": "", "kind": KIND[item["type"]], "things": [item]}

    def _quote(self, ref):
        """他引用的那句：(“谁: 原话”, 里头的图或者文件)。只给了编号的，到自己存的里头找。"""
        inner = ref.get("message_item") or {}
        id, text = str(ref.get("svr_id") or inner.get("msg_id") or ""), " ".join(filter(None, (str(ref.get("title") or "").strip(), said(inner)))).strip()
        if id and id in self.d.get("friend_previews", ()):
            return official_private.HIDDEN, None
        rows = self.d["rows"][::-1]
        row = next((r for r in rows if id and r["id"] == id), None)
        if not id and text:
            same = [r for r in rows if r["own"].startswith(text.rstrip("…")[:40])]
            row = same[0] if len(same) == 1 else None
        if row and (row.get("note") or row.get("mixed_confirm")):
            return "前面那句: （带话或确认内容不转述）", None
        full = (row or {}).get("own") or said(inner) or text
        text = selected_quote(full, ref.get("partial_text")) or text or full or "（引用的那句没取到）"
        old = next(iter((row or {}).get("things") or ()), None) or (self._local(inner) if ilink.thing(inner) else None)
        if not old and inner.get("type") in (ilink.IMAGE, ilink.FILE, ilink.VIDEO):
            text += "（引用的附件没取到，请重发）"
        return f"{(row or {}).get('sender') or '前面那句'}: {text[:PART]}", old

    def _keep(self, row):
        if type(self) is Chat and str(row["id"]).startswith("smalltalk-") and not official_private.verified(self):
            return
        if row.get("friend_note"):
            row = dict(row, own="（好友带话）", text="（好友带话）", quote="", things=[])
        self.d["rows"] = [*self.d["rows"], {k: v for k, v in row.items() if k not in ("got", "late", "started", "busy", "unheard", "turn", "session", "direct", "sequence", "server_seq", "talk_hint")}][-ROWS:]

    def rows(self, until=None):
        """最近的话，旧的在前。until：到哪条为止，不带它。"""
        with self.lock:
            rows = [dict(r) for r in self.d["rows"]]
        at = next((i for i, r in enumerate(rows) if r["id"] == until), len(rows)) if until else len(rows)
        return [self.dress(r) for r in rows[:at] if not r.get("note") and not r.get("mixed_confirm")]  # 带话、混合确认不进后续模型和派活前文

    def after_note(self, m):
        with self.lock:
            rows = self.d["rows"]
            at = next((i for i, r in enumerate(rows) if r["id"] == m["id"]), len(rows))
            return any(r.get("note") for r in rows[max(0, at - 3):at])

    @staticmethod
    def dress(row):
        """存盘的一行，换成跟微信库读出来的一样：时间，和能打开看的那样的编号。"""
        return {**row, "time": datetime.fromisoformat(row["time"]), "thing": ilink.thing(row["things"][0]) if row.get("things") else ""}

    # ---- 答 ----
    def work(self):
        """一句句答。停的时候手上这句答完再停。"""
        self.login()                     # 换绑先隔离，不能把旧账号中断的话排给新账号
        self._leftover()
        while not self.hub.stop.is_set():
            delay = min(1, max(0, self.last_long - time.monotonic())) if self.last_long and self.d["out"] else 1
            if not self.wake.wait(delay):
                if self.last_long and self.d["out"] and time.monotonic() >= self.last_long:
                    self.last_long = 0
                    self.flush()
                continue
            self.wake.clear()
            while not self.hub.stop.is_set() and self.step():
                pass

    def _leftover(self):
        """上回停的时候答到一半的：不重来，免得一件活派两遍。已经有回话的不用说，没有的说一声。"""
        with self.lock:
            half, drawing = [m for m in self.d["inbox"] if m.get("started")], self.d["drawing"]
            self.d |= {"inbox": [m for m in self.d["inbox"] if not m.get("started")], "drawing": []}
            self.save()
        for m in half:
            if m.get("turn", m["id"]) != m["id"] or m.get("note") or relay.parse(m["own"]) or m["own"] == "确认发送":
                continue                 # 不重放，也不把带话片段排进补发
            if not self.has(REPLY + m["id"]):
                short = " ".join(m["own"].split())
                self.say(f"我刚重启了一下，“{short[:20]}{'…' if len(short) > 20 else ''}”这句没答完。还要的话再说一遍。", REPLY + m["id"])
        for key in drawing:
            self.say("我刚重启了一下，你要的那张图没画完，还要就再喊我一次。", key)
        if self.d["inbox"] or self.d["out"]:
            self.wake.set()

    def step(self):
        """一个窗口始终只有一个答复线程；先原子认领一整回合，再做有副作用的事。"""
        self.flush()
        with self.lock:
            if not self.login() or not self.d["inbox"]:
                return False
            turn, m = turns.Turn(self), self.d["inbox"][0]
            for row in self.d["inbox"]:
                if not row["late"] or self.hub.nodding(self, row):
                    break
                row.update(started=True, turn=m["id"])
                turn.rows.append(row)
            if turn.rows:
                self.save()
        try:
            if turn.rows:
                n = sum(not r.get("note") and not r.get("mixed_confirm") for r in turn.rows)
                if not n:
                    return True
                self.say(f"刚才没连上，这会儿才看到你前面说的{f' {n} 句' if n > 1 else '那句'}，隔得久了就没一句句回。还要办的再跟我说一声。", REPLY + m["id"], user=turn.user)
            else:
                with self.activity.reply() as run:
                    if turn.gather(wait=True) and turn.active():
                        run.turn = turn
                        self.hub.answer(self, turn.message())
        except Exception as ex:
            if m.get("note") or m["own"] in relay.YES:
                log.warning("私聊说明没送成，不补发：%s", type(ex).__name__)
            else:
                log.warning("%s：这句没答成，%s", self.name, type(ex).__name__)
                self.say("我这会儿没弄成，过一会儿再发我一遍。", REPLY + m["id"], user=turn.user)
        finally:
            with self.lock:
                if turn.active():
                    del self.d["inbox"][:len(turn.rows) or 1]
                    self.save()
        return True

    def draws(self, key, on=True):
        """记下正画着一张，画完划掉。"""
        with self.lock:
            self.d["drawing"] = [k for k in self.d["drawing"] if k != key] + [key] * on
            self.save()

    # ---- 发 ----
    def has(self, key):
        """这一份发过了，或者排着呢。"""
        with self.lock:
            return key in self.d["told"] or key in self.d.get("notice_receipts", {}) or any(o["key"] == key for o in self.d["out"])

    def told(self, key):
        with self.lock:
            return key in self.d["told"]

    def note(self, m, text):
        """没有群通道时只回本人一次。原文不转格式，不进 out，不留给下次登录补发。"""
        key = REPLY + m["id"]
        with self.sending:
            with self.lock:
                login, context = self.hub.login(self.name), self.d["context"]
                if (not login or not context or self.d["closed"] or self.has(key) or self.hub.stop.is_set()
                        or not login["user"] or (login["user"], login["bot"]) != (self.d["user"], self.d["bot"])
                        or m["wxid"] != self.wxid or m["me"] or not any(r is m for r in self.d["inbox"])):
                    return
            try:
                for i in range(0, len(text), PART):
                    if self.hub.login(self.name) != login or self.d.get("used", 0) >= MOST:
                        return
                    part = {"text": text[i:i + PART]}
                    local = "xh-" + uuid.uuid4().hex
                    sent = self.hub.net.send(login, context, self.hub.item(self, login, part), local)
                    with self.lock:
                        if (self.d["user"], self.d["bot"]) != (login["user"], login["bot"]):
                            return
                        self._used(context)
                        self._keep({"id": sent or local, "time": datetime.now().isoformat(), "sender": NAME, "wxid": "", "own": part["text"],
                                    "text": part["text"], "quote": "", "me": True, "kind": "text", "things": [], "note": True})
                with self.lock:
                    self.d["told"] = [*self.d["told"], key][-TOLD:]
                    self.save()
            except Exception as ex:
                log.warning("带话的私聊说明没送成，不补发：%s", type(ex).__name__)

    def _text_parts(self, text, key):
        # 同一条内分短段，排版不会多占十条里的名额，不重排已经入队的消息。
        if type(self) is Chat and key.startswith((REPLY, "活 ", "通知 ")):
            text = notice_text(text, PART)
        return [text[i:i + PART] for i in range(0, len(text), PART)]

    def say(self, text, key, more=(), *, user=None, run=None):
        """说一份话。key 是这一份的编号，同一份只说一遍。先存盘再发，没送到的留着。

        more：跟在后面的几样。话是 {"text"}；图和文件是 {"path", "kind", "label", "lost"}：里头是什么就传什么，lost 是到底没传上去时改说的话，空的就略过，rounds 是一共来几轮。
        """
        text = plain(str(text or "")).strip()
        if friend_relay.control(text):
            text = friend_relay.REDACTED
        if not self.who:
            text = text.replace("示例全名乙", "乙号")               # 乙号不在的窗口不说大名
        parts = [{"text": part} for part in self._text_parts(text, key)] + list(more)
        run = run or reply_progress.current()
        if run and run.chat is self:
            user = run.user
            if (len(text) > SHORT_REPLY and key.startswith(REPLY) and getattr(run, "turn", None)
                    and run.turn.rows and self.hub.chat_class is Chat):
                # 只按剩余时间稍候，读文件和思考花掉的时间也算。等待只占本人的回复线程。
                got = datetime.fromisoformat(run.turn.rows[0]["got"]).timestamp()
                wait = min(6, 1 + len(text) / 100) - max(0, time.time() - got)
                if wait > 0:
                    self.hub.stop.wait(wait)
        with self.lock:
            if user is not None and user != self.d["user"]:
                for part in more:
                    self.hub.media.drop(part)
                return
            if not parts or self.has(key):
                return
            entry = {"key": key, "at": time.time(), "n": 0, "no": 0, "parts": [{**p, "id": "xh-" + uuid.uuid4().hex} for p in parts]}
            self.d["out"].append(entry)
            self.save()
        self.flush()

    def withdraw(self, kind, live):
        """不用再说了的划掉，发了一半的照发完。live：还要说的那些编号。"""
        with self.lock:
            if kind == "点头":
                self.live_questions = set(live)
            keep = [o for o in self.d["out"] if (o["n"] and kind != "点头") or not o["key"].startswith(kind) or o["key"] in live]
            if len(keep) != len(self.d["out"]):
                self.d["out"] = keep
                self.save()

    def flush(self):
        """排着的往外发。那头不收就停下，等他下回开口；没连上就隔一会儿再来。"""
        with self.sending:
            while self._one():
                pass

    def _one(self):
        with self.lock:
            login, context = self.login(), self.d["context"]
            if not (self.d["out"] and login and context) or self.d["closed"] or time.monotonic() < self.again:
                return False
            again = lambda o: o["no"] > (0 if o["parts"][o["n"]].get("path") else 2)      # 被拒过的图和文件、老是被拒的话，再拒一回又得等他开口：先把他问的答了再试
            left = MOST - self.d.get("used", 0)
            if left <= 0:
                return False

            def notice_waits(o):
                # 满十条不再上传。补发会占完剩下的条数时，先答他刚问的那句。
                return (self.d["inbox"] and not o["key"].startswith(REPLY)
                        and len(o["parts"]) - o["n"] >= left)

            ready = [o for o in self.d["out"] if not notice_waits(o)
                     and o.get("after", 0) <= time.time() and not (self.d["inbox"] and again(o))
                     and (not o["key"].startswith("点头 ") or o["key"] in self.live_questions)]
            if not ready:
                return False
            o = min(ready, key=lambda o: (o["no"] > 2, not o["key"].startswith(REPLY)))      # 老是不收的排最后，别堵着后面的
            part = o["parts"][o["n"]]
            if part.get("text") and not o["n"] and time.time() - o["at"] > LATE:
                part = {**part, "text": f"（{datetime.fromtimestamp(o['at']):%m-%d %H:%M} 要跟你说的，那会儿没送到）\n{part['text']}"}
            words = part.get("text")
            long_message = bool(words and len(words) > SHORT_REPLY and o["key"].startswith((REPLY, "活 ", "通知 ")))
            if long_message and time.monotonic() < self.last_long:
                return False
            nearly = (bool(words) and self.d.get("used", 0) >= MOST - 2 and not self.d.get("nearly")
                      and len(words) + len(NEARLY) <= PART)
            if nearly:
                part = {**part, "text": words + NEARLY}
        try:
            item = self.hub.item(self, login, part)
            with self.lock:
                if self.hub.login(self.name) != login or not any(row is o for row in self.d["out"]):
                    return False
                context = self.d["context"]
            run = reply_progress.current()
            same = run and run.chat is self and run.visible and run.context == context and o["key"] == REPLY + run.turn.rows[0]["id"]
            id = self.hub.net.send(login, context, item, part["id"], **({"run_id": run.id} if same else {}))
        except ilink.Stale:
            self.expired(login)
            return False
        except ilink.NotSent as ex:
            return self._stuck(o, part, ex)
        except ilink.Refused as ex:
            if part.get("kind") == "sticker":                   # 表情包没发成就算了：等他下回开口再补，就过时了，还挡着要答的话
                return self._stuck(o, part, ex)
            with self.lock:
                o["no"] += 1
                if self.d["context"] == context:                # 正发着他又开口了，就接着用新的
                    self.d["closed"] = True
                self.save()
            log.warning("%s：有话没送到，%s，等他下回开口再补", self.name, ex)
            if part.get("path") and o["no"] >= REFUSED:         # 换了新的 context 还拒，拒的是这样东西
                self._stuck(o, part, ex, last=True)
            return not self.d["closed"]
        except ilink.Offline as ex:
            self.again = time.monotonic() + AGAIN
            log.warning("%s：有话没发出去，%s，%d 秒后再来", self.name, ex, AGAIN)
            return False
        with self.lock:
            if self.d["user"] != login["user"] or not any(row is o for row in self.d["out"]):
                return False
            if part.get("path"):
                item = self._local(item)
                self.hub.media.sent(item, part)
            self._used(context, nearly)
            if long_message:
                # 一次只显示一段长文。每个会话自己等，让开收件和其他人的发送。
                self.last_long = time.monotonic() + min(8, 2 + len(words) / 150)
            own = words or part.get("label") or ""
            question = {"question": o["key"][3:]} if o["key"].startswith("点头 ") else {}
            self._keep({"id": id or part["id"], "time": datetime.now().isoformat(), "sender": NAME, "wxid": "", "own": own, "text": own, "quote": "", "me": True, "kind": part.get("kind") or "text", "things": [item] if ilink.thing(item) else [], **question})
        self._next(o)
        return True

    def _used(self, context, nearly=False):
        """他开口以后发出去几条了，快满时说过没有。正发着他又开口的，那条不算这一回的。"""
        if self.d["context"] == context:
            self.d.update(used=self.d.get("used", 0) + 1, nearly=self.d.get("nearly", False) or nearly)

    def _next(self, o):
        """这一份的下一样；都发完了就划掉。"""
        with self.lock:
            if not any(row is o for row in self.d["out"]):  # 发出时已换绑或撤回，不给新窗口记账
                return
            o["n"], o["no"] = o["n"] + 1, 0
            o.pop("round", None), o.pop("after", None)
            done = o["n"] >= len(o["parts"])
            if done:
                self.d["out"] = [one for one in self.d["out"] if one is not o]
                self.d["told"] = [*self.d["told"], o["key"]][-TOLD:]
                if o["key"].startswith("通知 "):
                    # 和发完出队一起落盘，不拿普通 told（也含旧版已确认的）猜还欠谁回执。
                    now = time.time()
                    receipts = self.d.setdefault("notice_receipts", {})
                    receipts[o["key"]] = {"user": self.d["user"], "at": now, "done": False}
                    # 助手最多保留一天；这里多留一天，不因普通聊天刷掉待确认编号。
                    self.d["notice_receipts"] = {k: r for k, r in receipts.items() if r["at"] >= now - 2 * 86400 or k in self.acknowledging}
            self.save()
        if done:
            log.info("%s：说了一份，%d 条", self.name, len(o["parts"]))
            self.hub.delivered(self, o["key"])

    def _stuck(self, o, part, ex, last=False):
        """一样图或者文件没传上去：隔一会儿再来，先发别的。几轮都不成就换成一句话，没有话说的略过。"""
        with self.lock:
            o["round"] = o.get("round", 0) + 1
            again = not last and o["round"] < part.get("rounds", ROUNDS)
            if again:
                o["after"] = time.time() + AGAIN
            self.save()
        log.warning("%s：有样图或者文件没传上去，%s，%s", self.name, ex, f"{AGAIN} 秒后再来" if again else "不传了")
        if again:
            return True
        self.hub.lost(self, o["key"], part)
        if part.get("lost"):
            with self.lock:
                o["parts"][o["n"]] = {"text": part["lost"], "id": part["id"]}
                o.pop("round", None)
                self.save()
        else:
            self._next(o)
        return True
