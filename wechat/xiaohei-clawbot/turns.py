"""官方私聊的队首回合。共享规则判断边界；这里管原始编号、先后、等图和落盘。"""
import re
import time
from datetime import datetime

import agent_tasks
import job_asks
import pass_on
import relay
from wx_common import batch_size

WAIT_IMAGE, MAX_WAIT, LIMIT = 1.4, 3.0, 10
ANSWERS = job_asks.YES | job_asks.NO | job_asks.ALWAYS | relay.YES | {"确认", "同意执行", "继续", "允许", "批准", "可以了", "没问题", "是", "是的", "嗯", "yes", "no"}
COMMAND = re.compile(r"^(?:[/／!！#]|(?:小黑[，, ]*)?(?:请|帮我|麻烦)?(?:派活|派给|接着派|叫停|停止|取消|撤销|重来|换个|另外|另一个|新任务|新问题|再问|准 |不准 ))"
                     r"|提醒|闹钟|待办|记住|忘掉|确认发送|点头|权限申请|艾特全体|(?:今天|明天|后天).{0,6}(?:天气|几度|下雨)")


def confirm(text):
    word = agent_tasks.bare(text).lower()
    return (word in ANSWERS or word.isdecimal() or word.startswith(("同意", "确认", "准许", "批准", "允许", "都准", "都可以"))
            or bool(re.fullmatch(r"(?:可以|行|好|好的|对|没问题|嗯|准了?)(?:了|吧|啊|的|你|就|去|接着|继续|照常|按原计划|做|办|执行|上线|删|发|转账|付款|操作|跑|干)+", word)))


def classify(row, words):
    """只看本人实际说的段落，不用引用、图片名或拼起来的多条作确认。"""
    for kind, text in words:
        if kind not in ("text", "voice"):
            continue
        if kind == "voice":
            text = text.removeprefix("[语音：").removesuffix("]")
        text = text.strip()
        pieces = [text, *re.split(r"[\n；;。！？!?，,]+", text)]
        if (kind == "voice" or row.get("things") or not row.get("single") or "\n" in text) and any(confirm(s) for s in pieces):
            row["mixed_confirm"] = True
        if any(relay.parse(s) or s.strip() == "确认发送" for s in pieces):
            row["note"] = True
        elif "群" in text and pass_on.parse(text):
            row["note"] = row["forward"] = True
        if row.get("mixed_confirm") or confirm(text) or COMMAND.search(text) or row.get("note"):
            row["standalone"] = True
    if len(words) != 1 or not row.get("single"):
        row["standalone"] = True


def size(rows, busy):
    """inbox 已按账号分开。含待听语音时，先判到它为止，不越过中间的命令。"""
    return batch_size([dict(m, group=(m.get("session", ""), m.get("pending"))) for m in rows], busy=busy, limit=LIMIT)


class Turn:
    def __init__(self, chat):
        self.chat, self.rows = chat, []
        self.user, self.first = chat.d["user"], chat.d["inbox"][0]

    def active(self):
        c = self.chat
        return self.user == c.d["user"] and bool(c.d["inbox"]) and c.d["inbox"][0] is self.first

    def gather(self, wait=False):
        """只在原队首往后接。已交给模型的那段不重新入队；返回新接的条数。"""
        chat, before = self.chat, len(self.rows)
        end = time.monotonic() + MAX_WAIT
        while True:
            with chat.lock:
                if not self.active() or not chat.d["inbox"]:
                    return 0
                pending = chat.d["inbox"][:LIMIT]
                busy = bool(before or pending[0].get("busy"))
                check = [dict(m, started=False) if i < before else m for i, m in enumerate(pending)]
                n = size(check, busy)
                # 语音没字时还不能判断是说明还是点头。只听队首，或可能接进这回合的第一条。
                voice = next((m for m in pending[:n] if m.get("unheard")), None)
                if not voice and n < len(pending) and pending[n].get("unheard") and busy:
                    guess = dict(pending[n], own="[语音：补充]")
                    if size([*check[:n], guess], True) > n:
                        voice = pending[n]
                if not voice:
                    last = pending[n-1]
                    left = min(end - time.monotonic(), WAIT_IMAGE - (datetime.now() - datetime.fromisoformat(last["got"])).total_seconds())
                    if (not wait or n < len(pending) or n == LIMIT or last["kind"] != "image" or left <= 0
                            or last.get("standalone") or last["quote"] or chat.hub.stop.is_set()):
                        if n <= before:
                            return 0
                        self.rows = pending[:n]
                        for row in self.rows[before:]:
                            row.update(started=True, turn=self.rows[0]["id"])
                        chat.save()
                        return n - before
                    chat.wake.clear()
            if voice:
                chat.hear(voice)             # 不能拿着收件锁等云上听写
            else:
                chat.wake.wait(left)

    def dressed(self):
        return [self.chat.dress(r) for m in self.rows for r in self.chat.expand(m)]

    def message(self, start=0):
        rows = self.rows[start:]
        if len(rows) == 1:
            return rows[0]
        return {**rows[0], "time": rows[-1]["time"], "merged": True,
                "own": "\n".join(m["own"] for m in rows), "text": "\n".join(m["text"] for m in rows),
                "things": [item for m in rows for item in m["things"]]}
