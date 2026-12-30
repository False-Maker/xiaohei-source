# -*- coding: utf-8 -*-
"""发微信排队：一次只发一条，几条都等着时，先发要紧的。

底层有个限速（wechatauto/rhythm.py）：120 秒里发满 6 条就停几十秒，防的是微信风控。原来停的时候占着界面，谁先撞上谁先发，
一句“在画”也能把别人等着的回答堵在后面。这里把那一停挪到抢界面之前：数照它的，停多久也照它的；停的工夫谁都能排进来，停完先放要紧的。

谁要紧由发的那条线程自己说：``with rank(MORE): ...``，不说就当是在回答别人。一样要紧的，最久没发过的那个会话先发，刷屏的群只拖慢自己；
同一个会话里的还是先来先发。

6 条里给主角色和乙号的私聊留一两条：群里快到了先停，私聊这时候还能发。总数和停的时间都没放宽：私聊发过，群里就从那一条重新停起；真满 6 条，谁都得停。
"""
import inspect
import threading
import time
from contextlib import contextmanager
from functools import wraps

from logger import log

ANSWER, MORE, OWN = 0, 1, 2        # 回答别人的；补充的（图、语音、补一句）；主动的（提醒、报信、欢迎、随机消息）
SPARE = 2                          # 离发满只剩这么几条，就算紧
LOOK = 5                           # 秒，等的时候最多隔多久自己再看一眼
KEEP, KEEP_TALKING = 1, 2          # 给私聊留几条：平时，和私聊正说着的时候
TALKING = 300                      # 秒，私聊里回过话这么久以内，算正说着
private = lambda: ()               # 主角色、乙号的私聊叫什么，agent_glue 接上时换掉；没接上就不留
_here = threading.local()


@contextmanager
def rank(n):
    """这条线程接下来发的有多要紧。也能当装饰器用。"""
    old, _here.rank = getattr(_here, "rank", ANSWER), n
    try:
        yield
    finally:
        _here.rank = old


class Line:
    """rhythm：底层那个限速，只读它的数；停完了照它的规矩从头数。"""

    def __init__(self, rhythm):
        self.rhythm, self._cv, self._waiting, self._busy, self._n = rhythm, threading.Condition(), [], False, 0
        self._since = self._until = None         # 正停着：从什么时候起，到什么时候为止
        self._soft, self._cool = False, 0        # 没真满，只是群里先停；这一停一共多少秒
        self._last, self._talked, self._used = {}, None, set()      # {会话: 上回发完是第几个}；私聊里上回回话的时刻，它用掉的是哪几条

    @contextmanager
    def turn(self, who=None):
        """轮到了才往下走。who：发给哪个会话。"""
        if getattr(_here, "sending", False):     # 已经轮到了，里面又套着发的，不用再排
            yield
            return
        with self._cv:
            self._n += 1
            level = getattr(_here, "rank", ANSWER)
            me = (level, who, self._n, level != OWN and who in private())
            self._waiting.append(me)
            try:
                while wait := self._wait(me):
                    self._cv.wait(wait)
                self._busy = True
            finally:
                self._waiting.remove(me)
                self._cv.notify_all()
        _here.sending, before = True, self.rhythm._last_write
        try:
            yield
        finally:
            _here.sending = False
            with self._cv:
                self._n += 1
                self._busy, self._last[who] = False, self._n
                if me[3] and self.rhythm._last_write != before:
                    self._talked, self._used = time.monotonic(), {s for s in self._used if s in self.rhythm._stamps} | {self.rhythm._last_write}
                self._cv.notify_all()

    def _wait(self, me):
        """me 最多再等多少秒该看一眼，轮到了就是 0。"""
        if self._busy:
            return LOOK
        left = {ours: self._left(ours) for ours in {w[3] for w in self._waiting}}
        ready = [w for w in self._waiting if not left[w[3]]]
        if ready and me == min(ready, key=lambda w: (w[0], self._last.get(w[1], 0), w[2])):
            return 0
        return min(left[me[3]] or LOOK, LOOK)

    def stopped(self):
        """现在往群里发是不是得干等。发满了还没停的，从这会儿起开始停：本来这一句就要撞上。"""
        with self._cv:
            return self._until is not None if self._busy else self._left() > 0

    def tight(self):
        """快发满了，或者已经在停：可说可不说的就别说了，省给要紧的。"""
        return self._full(SPARE + self._keep()) or self._until is not None

    def _full(self, spare=0):
        r = self.rhythm
        if not r._loaded:                        # 头一回：把上次停机前发过的也算上
            r.snapshot()
        p, now = r.profile(), time.time()
        return p.burst > 0 and sum(0 <= now - s <= p.window for s in list(r._stamps)) >= p.burst - spare

    def _keep(self):
        """这会儿还要给私聊留几条，它用掉的不再留。"""
        if not private():
            return 0
        keep = KEEP_TALKING if self._talked is not None and time.monotonic() - self._talked < TALKING else KEEP
        return max(keep - sum(s in self._used and time.time() - s <= self.rhythm.profile().window for s in list(self.rhythm._stamps)), 0)

    def _left(self, ours=False):
        """还要停多少秒，不用停就是 0。ours：主角色、乙号的私聊，留着的那几条它能用。只在没人正发着的时候问。"""
        r, full = self.rhythm, self._full()
        crowded = full or self._full(self._keep())
        if self._until is None or full and self._soft:       # 还没停；或者只是群里先停着，这会儿真满了，照老规矩从头停
            if not (full if ours else crowded):
                return 0
            p = r.profile()
            gap = r.spread(*p.gap) - (time.time() - r._last_write)          # 底层是先等够两条之间的空，再停
            self._soft, self._cool = not full, max(gap, 0) + r.spread(*p.cooloff)
            self._since, self._until = time.time(), time.monotonic() + self._cool
            log("INFO", f"发得太密，停 {self._cool:.0f} 秒再发，先发回答别人的" if full else f"发得太密，群里先停 {self._cool:.0f} 秒，给私聊留着")
        elif r._last_write > self._since:                    # 停的当口私聊发了一条：中间没断过才叫停，从那一条重新算
            self._since, self._until = r._last_write, time.monotonic() + self._cool - max(time.time() - r._last_write, 0)
        left = self._until - time.monotonic()
        if left > 0 and (not self._soft or crowded and not ours):
            return left
        if left <= 0:
            with r._lock:
                r._stamps = [s for s in r._stamps if s > self._since]
        if left <= 0 or not crowded:             # 停够了；或者没停够，但早先那几条已经过了两分钟，本来就不用停
            self._until, self._soft = None, False
        return 0


LINE = None                        # wxauto_compat 接上微信时建


def stopped():
    return bool(LINE and LINE.stopped())


def tight():
    return bool(LINE and LINE.tight())


def in_turn(func):
    """往微信里发东西的都要排队。要写在 @uilock 外面，等的时候才不占着界面。func 发给谁，看它叫 who 的那个参数。"""
    call = inspect.signature(func)

    @wraps(func)
    def go(*args, **kwargs):
        with LINE.turn(call.bind(*args, **kwargs).arguments.get("who")):
            return func(*args, **kwargs)
    return go
