# -*- coding: utf-8 -*-
"""接着往同一个群发，不重搜群名；可是粘贴前、回车前都核对开着的是谁，认不准就不按回车。假的微信窗口，发送层是真代码。"""
import contextlib
import os
import sys
import unittest
from types import SimpleNamespace as NS
from unittest import mock

sys.path[:0] = [os.path.dirname(os.path.dirname(os.path.abspath(__file__))), os.path.dirname(os.path.abspath(__file__))]
import wxauto_compat as X
from test_mention import Window

ROOMS = {"甲群": "a@chatroom", "甲群2": "b@chatroom", "乙": "c@chatroom"}


class Win(Window):
    """cold：歇过几秒，手里的窗口清掉了，接回来以前读不出开着的是谁，跟真的一样。"""

    def __init__(self):
        super().__init__([])
        self.opened, self.cold, self.found, self.other_page, self.on_paste, self.blind = [], False, None, False, None, False

    def ensure_window(self):
        self.cold = False
        return True

    def current_chat(self):
        return None if self.cold or self.blind else self.chat

    def open_chat(self, name):
        self.ensure_window()
        self.opened.append(name)
        self.chat, self.other_page = self.found or name, False
        return self.found in (None, name)

    def press(self, keys, waitTime=0):
        if self.other_page and keys != "{Enter}":            # 停在朋友圈那页：群名照样读得出来，字粘不进去
            return
        if keys.endswith("{Ctrl}v") and self.on_paste:
            self.on_paste, go = None, self.on_paste
            go()
        super().press(keys, waitTime)


class Same(unittest.TestCase):
    def setUp(self):
        self.win, self.logs, self.names = Win(), [], {**ROOMS, "DemoA": "boss"}
        w = self.w = X.WeChat.__new__(X.WeChat)
        w._self_wxid, w._name2user, w._user2name, w._listen_users, w._keepalive = "me", dict(self.names), {}, set(self.names.values()), NS(on=self.awake)
        w._db = NS(get_nickname=lambda u: next(n for n, x in self.names.items() if x == u), search_contact=lambda n: [{"username": u, "nick_name": x} for x, u in self.names.items() if x == n],
                   get_messages=lambda user, limit: [{"sender_username": "me", "local_id": n, "shard": "0", "type": "文本"} for n, one in enumerate(self.win.sent) if self.names.get(one[0]) == user])
        w._gui = NS(is_alive=lambda: True, _get_uia=lambda: self.win, _last_input_box=None)
        w._rep = NS(SendMsg=mock.Mock(side_effect=AssertionError("群里不该再走会靠截图猜的那条路")))
        for p in (mock.patch.object(X, "log", lambda level="INFO", message="", *a, **k: self.logs.append(message)), mock.patch.object(X, "LANDED_SECONDS", 0.05), mock.patch.object(X.rhythm, "nap", lambda s: None),
                  mock.patch.object(X.rhythm, "gate", lambda kind: self.win.on_gate and self.win.on_gate()), mock.patch.object(X.send_turn, "LINE", NS(turn=lambda who: contextlib.nullcontext()))):
            p.start()
            self.addCleanup(p.stop)

    def awake(self, cold):
        self.win.cold = True
        return contextlib.nullcontext()

    def went(self):
        """(搜过哪几次, 发到哪儿了什么)，看完清零。"""
        got = list(self.win.opened), [(chat, text) for chat, text, _ in self.win.sent]
        self.win.opened.clear()
        self.win.sent.clear()
        return got

    def test_接着发同一个群_歇过几秒也不重搜(self):
        for send in (self.w.SendMsg, self.w.send_private):
            self.win.chat = "乙"
            self.assertTrue(send("一", "甲群"))
            self.assertEqual(self.went(), (["甲群"], [("甲群", "一")]))              # 刚从别的群切过来，要搜
            for text in "二三":
                self.assertTrue(send(text, "甲群"))
            self.assertEqual(self.went(), ([], [("甲群", "二"), ("甲群", "三")]))
            self.assertTrue(send("四", "乙"))
            self.assertTrue(send("五", "甲群"))
            self.assertEqual(self.went(), (["乙", "甲群"], [("乙", "四"), ("甲群", "五")]))

    def test_两个群名字像_整个一样才算(self):
        for now, want in (("甲群2", "甲群"), ("甲群", "甲群2"), ("甲", "甲群"), ("甲群 (3)", "甲群")):
            self.win.chat = now
            self.assertTrue(self.w.SendMsg("在", want))
            self.assertEqual(self.went(), ([want], [(want, "在")]), now)

    def test_一模一样的名字_分不清就不发(self):
        self.names = {**self.names, "丙": "d@chatroom"}
        self.w._db.search_contact = lambda n: [{"username": "a@chatroom", "nick_name": n}, {"username": "d@chatroom", "nick_name": n}]
        self.win.chat = "甲群"
        self.assertFalse(self.w.SendMsg("在", "甲群"))
        self.assertEqual((self.went(), self.win.keys), (([], []), []))

    def test_发之前被人切走了_重搜回来再发(self):
        self.win.chat = "乙"
        self.assertTrue(self.w.SendMsg("在", "甲群"))
        self.assertEqual(self.went(), (["甲群"], [("甲群", "在")]))

    def test_粘完等着的时候被切走_不回车_重搜回来再发(self):
        def moved():
            self.win.on_gate, self.win.chat, self.win.value = None, "乙", "他自己写了一半的"
        self.win.chat, self.win.on_gate = "甲群", moved
        self.assertTrue(self.w.SendMsg("在", "甲群"))
        self.assertEqual(self.went(), (["甲群"], [("甲群", "在")]))
        self.assertEqual(self.win.keys.count("{Enter}"), 1)
        self.assertTrue([m for m in self.logs if "开着的是「乙」了，没按回车" in m])

    def test_粘贴那一下被切走_字落进别的群_清掉_不留在人家框里(self):
        seen = []
        self.win.chat, self.win.on_paste = "甲群", lambda: setattr(self.win, "chat", "乙")
        real = self.win.open_chat
        self.win.open_chat = lambda name: seen.append(self.win.value) or real(name)
        self.assertTrue(self.w.SendMsg("在", "甲群"))
        self.assertEqual((seen, self.went()), ([""], (["甲群"], [("甲群", "在")])))

    def test_每回都被切走_一条都不发(self):
        self.win.chat, self.win.on_gate = "甲群", lambda: setattr(self.win, "chat", "乙")
        self.assertFalse(self.w.SendMsg("在", "甲群"))
        self.assertEqual((self.went()[1], "{Enter}" in self.win.keys), ([], False))

    def test_读不出开着的是谁_重搜_还读不出就不发(self):
        self.win.chat, self.win.blind = "甲群", True
        self.assertFalse(self.w.SendMsg("在", "甲群"))
        self.assertEqual((self.went(), self.win.keys), ((["甲群"], []), []))

    def test_读不出输入框里是什么_不回车(self):
        self.win.chat = "甲群"
        self.win.box.GetValuePattern = self.win.box.GetLegacyIAccessiblePattern = lambda: None
        self.assertFalse(self.w.SendMsg("在", "甲群"))
        self.assertNotIn("{Enter}", self.win.keys)

    def test_搜出来点错了群_不发(self):
        self.win.chat, self.win.found = "乙", "甲群2"
        self.assertFalse(self.w.SendMsg("在", "甲群"))
        self.assertEqual((self.went()[1], self.win.keys), ([], []))

    def test_停在朋友圈那页_粘不进去_重搜就回来了(self):
        self.win.chat, self.win.other_page = "甲群", True
        self.assertTrue(self.w.SendMsg("在", "甲群"))
        self.assertEqual(self.went(), (["甲群"], [("甲群", "在")]))

    def test_没进库的_补发时重搜(self):
        self.win.chat, self.win.enters = "甲群", 1                    # 头一下回车没反应
        self.assertTrue(self.w.SendMsg("在", "甲群"))
        self.assertEqual(self.went(), (["甲群"], [("甲群", "在")]))
        self.assertTrue(self.w.SendMsg("又", "甲群"))                  # 发成了，下一条又不用搜
        self.assertEqual(self.went(), ([], [("甲群", "又")]))

    def test_回车报错但其实发了_不发第二遍(self):
        press = self.win.press

        def bad(keys, waitTime=0):
            press(keys)
            if keys == "{Enter}":
                raise OSError("断了")
        self.win.box.SendKeys = bad
        for send, who in ((self.w.SendMsg, "甲群"), (self.w.send_private, "甲群"), (self.w.send_private, "DemoA")):
            self.win.chat = who
            self.assertTrue(send("在", who))
            self.assertEqual(self.went()[1], [(who, "在")])

    def test_私聊照旧每次重搜(self):
        self.win.chat = "DemoA"
        for _ in range(2):
            self.assertTrue(self.w.send_private("在", "DemoA"))
        self.assertEqual(self.went(), (["DemoA"] * 2, [("DemoA", "在")] * 2))


if __name__ == "__main__":
    unittest.main()
