# -*- coding: utf-8 -*-
"""离线测试：发微信排队，同级里最久没发的会话先发，给他俩的私聊留一两条。假的限速，停的时间缩短。
在 SiverWXbot_plus 目录下跑 python -m unittest tests.test_turns"""
import os
import sys
import threading
import time
import unittest
from contextlib import contextmanager
from types import SimpleNamespace as NS
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import send_turn as S


class Rhythm:
    """假的限速：数跟 rhythm.py 的 natural 档一样，停的时间缩短。"""
    COOL = 0.4

    def __init__(self):
        self._lock, self._stamps, self._last_write, self._loaded, self.over = threading.RLock(), [], 0.0, True, 0

    def profile(self):
        return NS(burst=6, window=120.0, gap=(0, 0), cooloff=(self.COOL, self.COOL))

    spread = staticmethod(lambda lo, hi: lo)

    def gate(self):
        self.over += len(self._stamps) >= 6
        self._last_write = time.time()
        self._stamps.append(self._last_write)


class Turns(unittest.TestCase):
    """同级里最久没发的先发；给私聊留一两条。"""

    def setUp(self):
        self.r, self.out = Rhythm(), []
        self.line = S.Line(self.r)
        for p in (mock.patch.object(S, "log"), mock.patch.object(S, "private", lambda: ["DemoA"])):
            p.start()
            self.addCleanup(p.stop)

    def send(self, who, words="", rank=S.ANSWER):
        with S.rank(rank), self.line.turn(who):
            time.sleep(0.02)                 # Windows 的钟十几毫秒才走一格
            self.r.gate()
            self.out.append((who, words, time.monotonic()))

    @contextmanager
    def held(self):
        """占着不放，好让后面的都排上。"""
        with self.line.turn("占着"):
            yield
            time.sleep(0.05)

    def queue(self, *jobs):
        ts = []
        for j in jobs:
            ts.append(threading.Thread(target=self.send, args=j, daemon=True))
            ts[-1].start()
            time.sleep(0.02)
        return ts

    def said(self):
        return [(w, t) for w, t, _ in self.out]

    def test_最久没发的会话先发_同一个会话里不乱(self):
        self.send("乙群")
        self.send("甲群")
        self.out.clear()
        with self.held():
            ts = self.queue(("甲群", 1), ("甲群", 2), ("乙群", 1), ("丙群", 1))
        [t.join(5) for t in ts]
        self.assertEqual(self.said(), [("丙群", 1), ("乙群", 1), ("甲群", 1), ("甲群", 2)])

    def test_回答补充主动的先后没变_轮着来只在同级里(self):
        self.send("甲群")
        self.out.clear()
        with self.held():
            ts = self.queue(("丙群", "主动", S.OWN), ("乙群", "图", S.MORE), ("甲群", "回答"))
        [t.join(5) for t in ts]
        self.assertEqual([t for _, t in self.said()], ["回答", "图", "主动"])

    def test_长结果分几条_别人插得进来_自己不乱(self):
        def long():
            for n in range(3):
                self.send("白组", n)
        with self.held():
            ts = [threading.Thread(target=long, daemon=True)]
            ts[0].start()
            time.sleep(0.02)
            ts += self.queue(("乙群", "x"))
        [t.join(5) for t in ts]
        self.assertEqual(self.said(), [("白组", 0), ("乙群", "x"), ("白组", 1), ("白组", 2)])

    def test_群里发到第五条就停_私聊还能发_发完群里从头停(self):
        for i in range(5):
            self.send("甲群", i)
        start = time.monotonic()
        ts = self.queue(("甲群", 5))
        time.sleep(0.2)
        self.assertTrue(self.line.stopped())
        self.send("DemoA", "在")
        mid = time.monotonic()
        self.assertLess(mid - start, Rhythm.COOL)
        [t.join(5) for t in ts]
        self.assertEqual(self.said()[5:], [("DemoA", "在"), ("甲群", 5)])
        self.assertGreaterEqual(self.out[-1][2] - mid, Rhythm.COOL - 0.02)                        # 私聊那条以后，还是停够了一整段
        self.assertEqual(self.r.over, 0)

    def test_正聊着_群里第四条就停_私聊说一句群里从那句重新停(self):
        self.line._talked = time.monotonic()
        for i in range(4):
            self.send("甲群", i)
        ts = self.queue(("甲群", 4))
        time.sleep(0.2)
        self.send("DemoA", "在")                                                                  # 这才第五条，没满
        mid = time.monotonic()
        [t.join(5) for t in ts]
        self.assertGreaterEqual(self.out[-1][2] - mid, Rhythm.COOL - 0.02)
        self.assertEqual(self.said()[-1], ("甲群", 4))

    def test_真满六条_私聊也得停(self):
        for i in range(5):
            self.send("甲群", i)
        self.send("DemoA", 0)
        start = time.monotonic()
        self.send("DemoA", 1)
        self.assertGreaterEqual(time.monotonic() - start, Rhythm.COOL - 0.02)
        self.assertEqual(self.r.over, 0)

    def test_正聊着多留一条_用掉的不再留_主动的不占(self):
        self.assertEqual(self.line._keep(), S.KEEP)
        self.send("DemoA", "主动的", S.OWN)
        self.assertEqual(self.line._keep(), S.KEEP)
        self.send("DemoA", "回答")
        self.assertEqual(self.line._keep(), S.KEEP_TALKING - 1)
        self.send("DemoA", "回答")
        self.assertEqual(self.line._keep(), 0)
        with mock.patch.object(S, "private", lambda: []):                                         # 没接上私聊就不留
            self.assertEqual(self.line._keep(), 0)
        self.line._talked -= S.TALKING
        self.r._stamps.clear()
        self.assertEqual(self.line._keep(), S.KEEP)

    def test_私聊隔一阵来一句_群里不会一直等(self):
        for i in range(5):
            self.send("甲群", i)
        ts = self.queue(("甲群", "等着"))
        time.sleep(0.1)
        self.r._stamps = [s - 121 for s in self.r._stamps[:4]] + self.r._stamps[4:]                 # 早先那几条过了两分钟
        self.send("DemoA", "在")
        [t.join(0.2) for t in ts]
        self.assertEqual(self.said()[-1], ("甲群", "等着"))                                          # 不满了就走，不用再等一整段

    def test_怎么发都不超过原来的规矩(self):
        """乱发一通：任何两次整段停之间最多 6 条；要停的那一段一点没少。"""
        import random
        rng, ts = random.Random(7), []
        for i in range(40):
            who = rng.choice(["甲群", "甲群", "乙群", "DemoA"])
            ts += self.queue((who, i, rng.choice([S.ANSWER, S.ANSWER, S.MORE, S.OWN])))
        [t.join(20) for t in ts]
        at = [t for *_, t in self.out]
        self.assertEqual((len(at), self.r.over), (40, 0))
        run = 1
        for a, b in zip(at, at[1:]):
            run = 1 if b - a >= Rhythm.COOL - 0.02 else run + 1
            self.assertLessEqual(run, 6)

    def test_发给谁_各种叫法都认得(self):
        got, line = [], NS(turn=lambda who: got.append(who) or mock.MagicMock())
        import wxauto_compat as X
        w = mock.MagicMock()
        with mock.patch.object(S, "LINE", line), mock.patch.object(X.WeChat.SendMsg.__wrapped__, "__wrapped__", None, create=True):
            for call in (lambda: X.WeChat.SendMsg(w, "x", "甲"), lambda: X.WeChat.SendMsg(w, msg="x", who="甲"), lambda: X.WeChat.send_private(w, "x", "甲"),
                         lambda: X.WeChat.send_private_file(w, "x", "甲", "file"), lambda: X.WeChat.send_private_voice(w, b"", 1, "甲"), lambda: X.WeChat.SendFiles(w, who="甲", filepath="x")):
                try:
                    call()
                except Exception:
                    pass
        self.assertEqual(got, ["甲"] * 6)


if __name__ == "__main__":
    unittest.main()
