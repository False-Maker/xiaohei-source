# -*- coding: utf-8 -*-
"""被拉进新群：先私聊问，点头才接。乙号拉的问乙号，别人拉的都问甲号，两个人谁回都算。

这里只管哪些群该问、他回的是哪个；查群、发话、真去接在 agent_glue.py。问过谁记在 config/new_rooms.json：
asked 问过了在等（chat 在哪个私聊里问的），no 他说不接，unnamed 没群名接不上、说过一声了。接上了的写进 agent.json 的 rooms，不记在这儿。
"""
import json
import re
import time
from pathlib import Path

from agent_tasks import bare, letters

EVERY = 30                   # 秒：隔多久看一眼有没有新群
JUST = 600                   # 秒：刚问完、中间没说过别的，回“好”“行”也算
DAY = 86400                  # 秒：这么久以内光回一个“接”就算，再久要带上群名
ASKING = "要接吗？"
YES, NO = {"好", "好的", "好吧", "行", "行吧", "可以", "对", "嗯", "嗯嗯", "是", "是的", "要", "ok", "OK", "同意"}, {"不", "不用", "不用了", "不要", "算了", "不行", "先不", "先不用", "别"}
SAID = re.compile(r"(?P<all>都|全都?)?(?P<no>不用|先不|先别|不|别)?接(?P<rest>.*)", re.S)
FILL = re.compile(r"(上|吧|了|它|这个|那个|群|一下)*")
INVITED = re.compile(r'"(.+?)"\s*邀请你')


def inviter(rows):
    """从群里最早那几条系统消息看是谁拉的，返回 (编号, 昵称)，看不出来是空的。有的消息里没带编号，只有昵称。"""
    return next(((r.get("puller", ""), m[1]) for r in rows if r.get("kind") == "system" and (m := INVITED.search(r["text"]))), ("", ""))


def question(name, count, by, you=""):
    """you：就是 TA 拉的，写怎么称呼；别人拉的是空的。"""
    who = f"{you}把我拉进了" if you else f"{by}把我拉进了" if by else "我进了一个新群，"
    if not name:
        return f"{who}一个没起名字的群，{count} 个人。没名字我接不上，起个名字我再来问{you or '你'}。"
    return f"{who}「{name}」，{count} 个人。{ASKING}回“接”，以后群里喊小黑我就答；回“不接”，我就不出声。"


class NewRooms:
    def __init__(self, path):
        self.path = Path(path)
        try:
            got = json.loads(self.path.read_text(encoding="utf-8"))
            self.seen = {k: v for k, v in got.items() if isinstance(v, dict) and {"name", "state", "at"} <= set(v)}
        except (OSError, ValueError, AttributeError):
            self.seen = {}

    def _save(self):
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self.seen, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def mark(self, room, name, state, chat=""):
        self.seen[room] = {"name": name, "state": state, "at": time.time(), **({"chat": chat} if chat else {})}
        self._save()

    def forget(self, room):
        if self.seen.pop(room, None):
            self._save()

    def unseen(self, rooms, ids):
        """还没接、也没问过的群。rooms：小黑在的群 {编号: {name, count}}；ids：已经接了的。"""
        return [(room, r) for room, r in rooms.items() if room not in ids
                and (room not in self.seen or self.seen[room]["state"] == "unnamed" and r["name"])]

    def heard(self, said, just=False, quote="", chat=""):
        """他在私聊里说的是不是在答这个。不相干是 None；分不清是哪个群是 (None, [在等的群名])；不然是 (接不接, [编号])。

        just：刚问完，中间没说过别的。quote：他引用的那段。chat：在哪个私聊里说的，在这儿问过的先算，没有才算别处问的。
        """
        word, waiting = bare(said), [r for r, v in self.seen.items() if v["state"] == "asked" and time.time() - v["at"] < DAY]
        if quote:
            waiting = [r for r in waiting if ASKING in quote and f"「{self.seen[r]['name']}」" in quote]
            just = bool(waiting)
        waiting = [r for r in waiting if self.seen[r].get("chat") == chat] or waiting
        if just and waiting and (word in YES or word in NO):
            yes, everyone, rest = word in YES, False, ""
        elif m := SAID.fullmatch(word):
            yes, everyone, rest = not m["no"], bool(m["all"]), m["rest"]
        else:
            return None
        if not FILL.fullmatch(rest):             # 带了群名：“接 某某群”。说过不接的、很久以前问的也行
            rest = letters(rest[FILL.match(rest).end():])
            full = [r for r, v in self.seen.items() if v["name"] and letters(v["name"]) and letters(v["name"]) in letters(word)]
            part = [r for r, v in self.seen.items() if v["name"] and len(rest) > 1 and rest in letters(v["name"])]
            hit = full or part
            return None if not hit else (yes, hit) if len(hit) == 1 else (None, [self.seen[r]["name"] for r in hit])
        if not waiting:
            return None
        return (yes, waiting) if everyone or len(waiting) == 1 else (None, [self.seen[r]["name"] for r in waiting])
