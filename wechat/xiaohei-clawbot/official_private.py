"""微信官方私聊。临时消息只发给已核实的本人，用本人的上下文，绝不排队补发。"""
import logging
import re
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import datetime

import agent_core
import friend_relay
import ilink
import relay
import smalltalk

log = logging.getLogger("clawbot")
FORWARDED = ("forward", "forwarded", "is_forward", "record", "merge", "model", "generated", "note",
             "record_item", "chat_record", "record_info", "forward_info", "forward_item")
MIXED = ("ref_msg", "quote", "quoted", *FORWARDED)


PREVIEW_UNKNOWN = "未能核实完整预览的送达回执，这次不能确认。没有向好友发送，刚才的确认码无效。"
HIDDEN = "（好友带话预览已隐藏）"


def number(value):
    return type(value) in (int, str) and re.fullmatch(r"[1-9][0-9]{0,19}", str(value)) is not None


def verified(c):
    # 只核对已经由交接流程写入的原身份。重绑再换回也要重新复核。
    return (not c.d.get("private_revoked") and c.d.get("private_bound") == identity(c)
            and all(identity(c)) and c.hub.chats.get(c.wxid) is c and c.wxid in c.hub.set.people
            and all(other.get("user") != c.d["user"] and other.get("bot") != c.d["bot"]
                    for t in c.hub.chats.values() if t is not c
                    for other in (t.d, c.hub.login(t.name) or {})))


def source(m, login):
    return (number(m.get("message_id")) and type(m.get("message_type")) is int and m["message_type"] == 1
            and m.get("from_user_id") == login["user"] and not m.get("group_id")
            and m.get("to_user_id", login["bot"]) == login["bot"]
            and m.get("message_state", 2) == 2 and ("seq" not in m or number(m["seq"]))
            and isinstance(m.get("context_token"), str) and bool(m["context_token"].strip())
            and type(m.get("create_time_ms")) is int and 0 < m["create_time_ms"] < 253402300800000)


def direct(m, row, login):
    """按服务端的本条消息判独立原文。缺来源、同条还带别的、引用或转发都不算。"""
    if (not row["single"] or row["kind"] != "text" or row.get("late") or row.get("quote")
            or row.get("things") or row.get("mixed_confirm") or not m.get("context_token")
            or not source(m, login)):
        return False
    item = m["item_list"][0]
    raw = item.get("text_item")
    return (isinstance(raw, dict) and raw.get("text") == row["own"]
            and all(obj.get("is_completed", True) is True for obj in (m, item, raw))
            and not any(k in item for k in ("voice_item", "image_item", "file_item", "video_item"))
            and not any(k in obj for obj in (m, item, raw) for k in MIXED)
            and 0 <= time.time() - m["create_time_ms"] / 1000 < relay.SECONDS)


def protected(row):
    return (any(friend_relay.protected(row.get(k)) for k in ("text", "own", "quote"))
            or any(k in row["text"] for k in (HIDDEN, "还没发。收件人是「", "发送原文：", "两分钟内，下一条单独回"))
            or bool(re.search(r"(?<![0-9])[0-9]{6}(?![0-9])", row["text"]) and
                    (row.get("quote") or row["kind"] != "text" or not row.get("single")
                     or re.fullmatch(r"[\W_]*[0-9]{6}[\W_]*", row["own"])
                     or re.search(r"确认|验证码|单独回|带话|发给|好友|口令|回码|六位码", row["text"]))))


def preference(chat, row, now):
    """停止看本人说的部分，单独一句拒绝也生效。疑义只停问候，不能据此恢复。"""
    if row.get("forwarded"):
        return
    if "smalltalk" not in chat.d:
        smalltalk.state(chat, now)["stopped"] = True
    state = chat.d["smalltalk"]
    own = row["own"].removeprefix("[语音：").removesuffix("]")
    # 只在判断意愿时补齐口语表达，保留实际交谈原文。
    words = re.sub(r"(你|小黑)(?:今天|最近|这几天|这两天|现在)", r"\1", own).replace("闲聊", "聊天")
    stop = any(smalltalk.intent(t, state["waiting"]) == "stop" for t in (own, words, *words.splitlines()))
    unknown = (row.get("unheard") and row["late"]) or (row.get("kind") == "voice" and
               not row.get("unheard") and "语音，没听清" in own)
    if stop or unknown:
        if stop:
            row.update(standalone=True, talk_hint="乙号不想被打扰，主动闲聊已关闭。简单接住，正常办事。")
        state.update(stopped=True, stopped_at=max(now, state.get("stopped_at", 0)), waiting=False)
        return
    if row.get("note") or row.get("mixed_confirm") or row.get("unheard"):
        return
    if not row.get("direct") or datetime.fromisoformat(row["time"]).timestamp() < chat.card_since:
        if smalltalk.intent(own, state["waiting"]) == "busy":
            state["due"] = max(state["due"], smalltalk.schedule(now, 8))
        return
    smalltalk.hear(chat, row, now)
    if row.get("talk_hint"):
        row["standalone"] = True


def mark(chat, row, msg=None):
    """收件及语音转写后均在收件锁内处理。转述、引用和旧消息不能解除停聊。"""
    now = time.time()
    if msg:
        # 转写可能晚到，始终保留这条语音原先的来源标记。
        items = [i for i in msg.get("item_list") or [] if isinstance(i, dict)]
        fields = [msg, *items, *(v for i in items for v in i.values() if isinstance(v, dict))]
        if any(k in obj for obj in fields for k in FORWARDED):
            row["forwarded"] = True
    if chat.friend_pending and time.monotonic() >= chat.friend_pending.expires:
        chat.friend_pending = None
    if (protected(row) or any(friend_relay.END in row.get(k, "") for k in ("quote", "own"))
            or (chat.who == agent_core.OWNER and any(code in row["text"] for code in chat.friend_codes))
            or (chat.friend_pending and
            (friend_relay.CODE.search(row["own"]) or row["own"].strip() in friend_relay.ANSWERS
             or relay.EDIT.fullmatch(row["own"]) or relay.CHANGE.fullmatch(row["own"])))):
        row.update(friend_note=True, note=True, standalone=True)
    if chat.who == agent_core.AUNT and smalltalk.aunt(chat.hub.set, chat.wxid) and verified(chat):
        preference(chat, row, now)
    if row.get("note") or row.get("mixed_confirm"):
        return
    if (chat.who == agent_core.OWNER and msg and relay.allowed(chat.hub.set, chat.wxid)
            and source(msg, chat._session) and not row.get("late")
            and not row.get("forwarded") and not row.get("quote")):
        sent = msg["create_time_ms"] / 1000
        if chat.card_since <= sent <= now and now - sent < 120:
            tick = time.monotonic()
            if tick >= chat.card_until:
                chat.card_after = tick + 120
            chat.card_until = tick + 600 - (now - sent)


def online(c, reserve=0):
    """主会话继续使用正规发送队列。临时消息须有近期轮询成功的原绑定和余量。"""
    s, login = c.d, c._session
    return bool(login and verified(c) and not c.hub.stop.is_set() and c.state == "通着" and 0 <= time.time() - c.heard < 90
                and c.hub.login(c.name) == login and c.dead != login["token"] and s["user"] and s["bot"]
                and (s["user"], s["bot"]) == (login["user"], login["bot"])
                and s["context"] and not s["closed"] and s.get("used", 0) < c.limit - reserve
                and time.monotonic() >= c.again and not s["out"] and not s["drawing"])


def send_once(c, text, login, context, *, preview=False, check=None):
    """调用者持有发送锁。回执不明的临时消息不补，保守计一次，不消耗新来信的额度。"""
    try:
        with c.lock:
            if ((check is not None and not check()) or not online(c)
                    or c._session != login or c.d["context"] != context):
                return "retry"
        receipt = c.hub.net.send(login, context, ilink.text_item(text), "xh-" + uuid.uuid4().hex)
        result = "sent" if number(receipt) else "uncertain"
    except ilink.Refused:
        with c.lock:
            if c.d["context"] == context and c._session == login:
                c.d["closed"] = True
                c.save()
        return "retry"
    except Exception as ex:
        log.warning("临时私聊回执不明，不重发 %s", type(ex).__name__)
        result = "uncertain"
    with c.lock:
        if c._session != login or c.hub.login(c.name) != login:
            return "uncertain"
        c._used(context)
        if preview and result == "sent":
            c.d["friend_previews"] = [*c.d.get("friend_previews", []), str(receipt)][-80:]
        c.save()
    return result


def identity(c):
    return [c.wxid, c.d["user"], c.d["bot"]]


class OfficialPort:
    """供原有的问候与任务进度定时器使用。调用方已经先保存尝试记录并持有发送锁。"""
    def __init__(self, hub):
        self.hub = hub

    def greet(self):
        c = next((c for c in self.hub.bosses if c.who == agent_core.AUNT), None)
        if c and verified(c) and "smalltalk" in c.d:
            smalltalk.tick(self.hub, "小黑")

    def send(self, uid, part):
        c = self.hub.chats[uid]
        with c.lock:
            login, context = c._session, c.d["context"]
        return send_once(c, part["text"], login, context, check=lambda: self._current(c, part))

    def _current(self, c, part):
        uid, text = c.wxid, part["text"]
        with c.lock:
            cfg = self.hub.set.data["brain"]
            if (not c.sending.locked() or not online(c, reserve=2) or c.d["inbox"]
                    or not cfg["enabled"] or not cfg["notify"] or not relay.allowed(self.hub.set, uid)
                    or self.hub.set.who(uid) != c.who):
                return False
            now = time.time()
            if part["kind"] == "smalltalk":
                state = c.d.get("smalltalk", {})
                if (c.who != agent_core.AUNT or text not in smalltalk.LINES or state.get("stopped", True)
                        or not 0 <= now - part["created"] < 30
                        or not state.get("waiting") or state.get("last") != part["created"]
                        or c.d.get("private_bound") != identity(c) or not smalltalk.enabled(self.hub.home)
                        or not smalltalk.daytime(now) or not smalltalk.eligible(c, now)):
                    return False
            elif part["kind"] == "progress":
                if (c.who != agent_core.OWNER or not c.progress_ready() or not now < part["expires"]
                        or not text.startswith("【任务进度】") or friend_relay.control(text)):
                    return False
            else:
                return False
            return True


UNBOUND = "没发。官方微信只能给已绑定、已开口的人带话。请用对方在名单里的完整称呼。"
UNAVAILABLE = "没发。对方的官方会话暂时不能收，等对方再开口后再试。我不会自动补发。"


@dataclass(frozen=True, repr=False)
class Pending:
    first: str
    server_seq: int
    sequence: int
    start: float
    expires: float
    owner: dict
    target: dict
    uid: str
    hint: str
    body: str
    code: str


def recipient(c, hint):
    hub = c.hub
    # 只认启动时的实名单，不从聊天、模型或通讯录临时添加。重名时一个也不发。
    matches = [t for t in hub.chats.values() if hint in (t.name, hub.set.person(t.wxid).get("name"))]
    if len(matches) != 1:
        return
    target = matches[0]
    if (target is not c and target.wxid in hub.set.people and target.name and friend_relay._name(target.name)
            and not target.wxid.endswith("@chatroom") and target.wxid != "filehelper"
            and verified(target)):
        return target


def ready(c, m):
    at = datetime.fromisoformat(m["time"]).timestamp()
    return (m.get("direct") and c.who == agent_core.OWNER and c.hub.set.who(c.wxid) == c.who
            and relay.allowed(c.hub.set, c.wxid) and c.d.get("private_bound") == identity(c)
            and c.sequence == m.get("sequence") and len(c.d["inbox"]) == 1 and c.d["inbox"][0] is m
            and c.d["context"] == c.signal_context and online(c)
            and c.card_since <= at and 0 <= time.time() - at < relay.SECONDS)


def available(t):
    return online(t) and not t.d["inbox"] and not t.live_notices


def allowed(c, body):
    return (friend_relay._clean(body) and not friend_relay.control(body)
            and relay.permitted_friend(c.hub, c.who, body))


def preview(c, m, hint, body):
    t = recipient(c, hint)
    if not t:
        return UNBOUND
    with t.lock:
        if not available(t):
            return UNAVAILABLE
        target = t._session
    for _ in range(8):
        code = f"{secrets.randbelow(1_000_000):06d}"
        if code not in c.friend_codes:
            c.friend_codes.add(code)
            break
    else:
        return friend_relay.NO
    shown = (f"还没发。收件人是「{t.name}」的官方私聊。\n发送原文：\n{body}\n{friend_relay.END}\n"
             f"两分钟内，下一条单独回“{code}”才发。回“取消”就不发。")
    if len(shown.encode("utf-16-le")) > 3000 or not allowed(c, body):
        return relay.UNSAFE
    with c.sending:
        with c.lock:
            if not ready(c, m) or recipient(c, hint) is not t or t._session != target:
                return friend_relay.NO
            login, context = c._session, c.d["context"]
        def current():
            return (ready(c, m) and recipient(c, hint) is t and t._session == target and available(t))

        result = send_once(c, shown, login, context, preview=True, check=current)
        with c.lock:
            if result == "sent" and current() and c._session == login:
                c.friend_pending = Pending(m["id"], m.get("server_seq", 0), c.sequence, time.time(),
                                           time.monotonic() + relay.SECONDS, login, target, t.wxid, hint, body, code)
                return
            if c.hub.login(c.name) == login:
                return PREVIEW_UNKNOWN if result != "sent" else friend_relay.NO


def confirm(c, m, old):
    def same():
        return (ready(c, m) and c._session == old.owner and m["id"] != old.first
                and (not old.server_seq or m.get("server_seq", 0) > old.server_seq)
                and m["sequence"] == old.sequence + 1 and time.monotonic() < old.expires
                and 0 <= datetime.fromisoformat(m["time"]).timestamp() - old.start < relay.SECONDS)

    t = recipient(c, old.hint)
    if not t or t.wxid != old.uid or old.code not in c.friend_codes or not same() or not allowed(c, old.body):
        return friend_relay.NO
    if not t.sending.acquire(blocking=False):
        return UNAVAILABLE
    try:
        with c.lock, t.lock:
            if (not same() or old.target != t._session or not available(t)
                    or recipient(c, old.hint) is not t):
                return friend_relay.NO
            context = t.d["context"]
        status = send_once(t, old.body, old.target, context,
                           check=lambda: same() and recipient(c, old.hint) is t and available(t))
        if status == "sent":
            return "已发到这位好友的官方私聊。"
        return UNAVAILABLE if status == "retry" else friend_relay.UNSURE
    finally:
        t.sending.release()


def handle(c, m):
    # 只在当前进程保留一次确认。插话、过期、重启、换绑或异常即失效。
    with c.lock:
        old, c.friend_pending = c.friend_pending, None
    if not m.get("friend_note"):
        return False
    try:
        if c.who != agent_core.OWNER or not relay.allowed(c.hub.set, c.wxid):
            result = friend_relay.DENIED
        elif not ready(c, m):
            result = friend_relay.NO
        elif old and m["own"] == old.code:
            result = confirm(c, m, old)
        elif m["own"] in ("取消", friend_relay.CANCEL):
            result = friend_relay.CLOSED
        elif parsed := friend_relay.parse(m["own"]):
            result = preview(c, m, *parsed)
        else:
            result = friend_relay.NO
    except Exception as exc:
        log.warning("官方好友带话未核实，不补发 %s", type(exc).__name__)
        result = friend_relay.UNSURE
    if result:
        c.note(m, result)
    return True
