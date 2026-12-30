# -*- coding: utf-8 -*-
"""群里接话要记着的几样，只在内存里，重启就忘，不要紧：自己占着的时候、上一句跟谁说了什么、跟谁说过“在画”。

按 (群, 微信编号) 记，所以别人替他答应不算。
"""
import re
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

DRAWING_SECONDS = 300        # 同一个人这么久以内接着要图，不再说“在画”
SAID_SECONDS = 600           # 小黑问完他，多久以内的“是的”还算在答
JUDGES = 3                   # 排着队的几句，一起问模型是不是在跟小黑说
JOIN = 3                     # 秒，两次占着之间空这么点，当成一直占着
ACK = re.compile(r"[^?？\n]{0,24}")          # 再长就不光是说在画了，还答了别的
ABOUT = re.compile(r"画|图|绘|稍等")


class Talk:
    def __init__(self):
        self._busy, self._said, self._drawing = deque(maxlen=50), {}, {}
        self._judged, self._pool, self._lock = {}, None, threading.Lock()

    # ---- 自己耽误了多久 ----
    def busy(self, start, end):
        """这一段一直在处理消息（想、发、等限速），后面的只能排着。"""
        if self._busy and (start - self._busy[-1][1]).total_seconds() < JOIN:
            start = self._busy.pop()[0]
        self._busy.append((start, end))

    def late(self, at, now=None):
        """这句话晾了多少秒，自己耽误的不算。"""
        now = now or datetime.now()
        mine = sum((min(e, now) - max(s, at)).total_seconds() for s, e in self._busy if e > at and s < now)
        return (now - at).total_seconds() - mine

    # ---- 上一句跟他说的 ----
    def said(self, group, wxid, text):
        self._said[group, wxid] = (time.monotonic(), text)

    def last(self, group, wxid):
        at, text = self._said.get((group, wxid), (0, ""))
        return text if text and time.monotonic() - at < SAID_SECONDS else ""

    # ---- “在画”说一次就够 ----
    def drawing(self, group, wxid, text, tight):
        """要回的这句能不能省：只是说一声在画，而他刚听过，或者快要限速了（省一条给要紧的，图好了自己会到）。"""
        now, before = time.monotonic(), self._drawing.get((group, wxid))
        only = bool(ACK.fullmatch(text) and ABOUT.search(text))
        self._drawing[group, wxid] = now
        return only and (tight or (before is not None and now - before < DRAWING_SECONDS))

    # ---- 排着的几句一起判断 ----
    def judge(self, ask, this, later):
        """ask(一句) 说是不是在跟小黑说。later：后面已经排着的，顺手一起问，免得轮到时一句一句等。"""
        with self._lock:
            self._pool = self._pool or ThreadPoolExecutor(JUDGES, thread_name_prefix="judge")
            if len(self._judged) > 200:
                self._judged = {k: f for k, f in self._judged.items() if not f.done()}
            mine = self._judged.pop(key(this), None)
            for one in later:
                if key(one) not in self._judged:
                    self._judged[key(one)] = self._pool.submit(ask, one)
        return mine.result() if mine else ask(this)


def key(m):
    return m.get("group"), m.get("wxid") or "", m["time"], m["text"]
