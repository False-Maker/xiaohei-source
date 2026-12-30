"""两种微信私聊共享长任务筛选。发送仍走本入口，不用通知队列。"""
import logging
import re
from datetime import datetime
from uuid import uuid4

import agent_core
import friend_relay
import relay
import smalltalk

log = logging.getLogger("private-updates")


def progress_card(item, now):
    """只收约定的五项。用派活时间核实有效期，不能仅凭分钟数发送。"""
    if (not isinstance(item, dict) or set(item) != {"id", "at", "project", "minutes", "step"}
            or type(item["minutes"]) is not int or not 2 <= item["minutes"] < 10
            or not all(isinstance(item[k], str) and 0 < len(item[k]) <= 200 for k in ("id", "at", "project", "step"))
            or not re.fullmatch(r"[0-9a-f]{6}", item["id"])):
        return
    try:
        at = datetime.fromisoformat(item["at"])
        started = (at if at.tzinfo else at.replace(tzinfo=smalltalk.BJ)).timestamp()
    except (ValueError, OverflowError, OSError):
        return
    if not 120 <= now - started < 600:
        return
    project, step = agent_core.outside(item["project"]), agent_core.outside(item["step"])
    if not all(v.isprintable() and friend_relay._clean(v) and not friend_relay.control(v) for v in (project, step)):
        return
    text = f"【任务进度】{project} · 已用 {item['minutes']} 分钟\n{step}"
    if len(text) <= 200:
        return item["id"], text, started + 600


def check_progress(self, time):
    """长任务只给本人一条实时进展。忙时让路，发不成不占通知队列、不重试。"""
    chat = next((c for c in self.bosses if c.who == agent_core.OWNER), None)
    if not chat or not (login := chat.login()):
        return

    def ready():
        cfg = self.set.data["brain"]
        return (chat.card_after <= time.monotonic() < chat.card_until and not self.stop.is_set()
                and cfg["enabled"] and cfg["notify"] and chat.login() == login
                and relay.allowed(self.set, chat.wxid) and self.set.who(chat.wxid) == agent_core.OWNER
                and chat.progress_ready() and not any(chat.d[k] for k in ("inbox", "out", "drawing")))

    with chat.lock:
        if not ready() or chat.sending.locked():
            return
        last = chat.d["rows"][-1:]   # 查的工夫要是送了结果就丢掉这次快照
    start, created = time.monotonic(), time.time()
    try:
        got = self.tasks._call("jobs", timeout=10, private_progress=True)
    except Exception as exc:
        log.warning("进度暂时不可用 %s", type(exc).__name__)
        return
    if (not isinstance(got, dict) or set(got) != {"active", "cards"}
            or type(got["active"]) is not bool or not isinstance(got["cards"], list)
            or time.monotonic() - start >= 10):
        return
    if not chat.sending.acquire(False):
        return
    try:
        with chat.lock:
            if not ready() or chat.d["rows"][-1:] != last:
                return
            if not got["active"]:
                chat.card_until = 0
                return
            tried = chat.d.get("progress_cards", [])
            for item in got["cards"]:
                card = progress_card(item, time.time())
                if not card or card[0] in tried:
                    continue
                key, text, expires = card
                expires = min(expires, created + 20, created + chat.card_until - start)
                chat.d["progress_cards"] = [*tried, key][-24:]
                chat.save()  # 先记试过哪件。结果不明也不重发
                break
            else:
                return
        try:
            self.port.send(chat.wxid, dict(kind="progress", id="progress-" + uuid4().hex,
                                           text=text, created=created, expires=expires))
        finally:
            with chat.lock:
                chat.card_after = time.monotonic() + 120
    finally:
        chat.sending.release()
