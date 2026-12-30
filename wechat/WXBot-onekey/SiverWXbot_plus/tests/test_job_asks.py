# -*- coding: utf-8 -*-
"""他俩以外的人派的活停下来要点头，在群里问派活的本人。"""
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
os.chdir(ROOT)
import agent_core as A
import agent_glue as G
import job_asks as J
import table
import wxauto_compat as X

FOG, MEMBER_D, MEMBER_C, SECONDARY = "白组", "demo_d", "demo_c", "demo_b"
JOB = {"id": "j1", "group": FOG, "by": MEMBER_D, "by_name": "Demo", "project": "示例项目甲", "state": "在干"}
JOB.update(room=FOG + "@chatroom", to="Win小黑", giver={"who": "群里的人", "name": "Demo", "place": FOG})
OTHER = JOB | {"id": "j2", "by": MEMBER_C, "by_name": "高"}


def q(id="q1", job="j1", at=1, what="把测试环境的旧日志删掉\nrm -rf /srv/logs/old", why="删东西"):
    return {"id": id, "job": job, "at": at, "what": what, "why": why, "by": dict(JOB["giver"])}


class Words(unittest.TestCase):
    def setUp(self):
        self.a, self.sent = J.Asks(), []
        self.send = lambda *a: self.sent.append(a) or True

    def ask(self, one=None, by=MEMBER_D):
        self.a.asked(FOG, by, one or q())

    def test_一个人一回只问一件_答完问下一件(self):
        items = [q("q2", at=2), q("q1", at=1), q("q3", "j2", 3), q("q9", "没记过的")]
        self.assertEqual([(w, one["id"]) for _, w, one, _ in self.a.fresh(items, [JOB, OTHER])], [(MEMBER_D, "q1"), (MEMBER_C, "q3")])
        self.ask(q("q1"))
        self.ask(q("q3", "j2"), MEMBER_C)
        self.assertEqual(self.a.fresh(items, [JOB, OTHER]), [])
        self.assertEqual(self.a.answer(FOG, MEMBER_D, "yes", "可以", self.send), J.DONE["yes"])
        self.assertEqual(self.sent, [("q1", True, False, "")])
        self.assertEqual([one["id"] for _, _, one, _ in self.a.fresh(items, [JOB, OTHER])], ["q2"])      # q1 那头还没收走，也不再问
        self.assertEqual(self.a.fresh([], []), [])
        self.assertIsNone(self.a.heard(FOG, MEMBER_C, "可以"))                 # 那头不等了

    def test_只认本人_本群(self):
        self.ask()
        self.assertEqual(self.a.heard(FOG, MEMBER_D, "可以"), "yes")
        for group, wxid in ((FOG, MEMBER_C), ("别的群", MEMBER_D), (FOG, "")):
            self.assertIsNone(self.a.heard(group, wxid, "可以"))

    def test_怎么算答(self):
        self.ask()
        for said, want in (("可以", "yes"), ("可以。", "yes"), ("准", "yes"), ("OK", "yes"), ("都可以", "always"), ("不行", "no"), ("别做", "no"),
                           ("可以吗", None), ("可以，不过等我先看一眼", None), ("不行啊这个客户", None), ("明天可以", None), ("", None)):
            self.assertEqual(self.a.heard(FOG, MEMBER_D, said), want, said)
        for said, want in (("小黑 可以", "yes"), ("小黑 可以，不过等我先看一眼", "more"), ("小黑 不行，先备份", "no"), ("小黑 今天天气怎么样", None)):
            self.assertEqual(self.a.heard(FOG, MEMBER_D, said, named=True), want, said)

    def test_过一会儿要喊小黑或引用_问之前说的不算(self):
        self.ask()
        self.assertIsNone(self.a.heard(FOG, MEMBER_D, "可以", at=datetime.now() - timedelta(minutes=1)))
        self.assertEqual(self.a.heard(FOG, MEMBER_D, "可以", at=datetime.now()), "yes")
        self.a.now[(FOG, MEMBER_D)]["time"] -= timedelta(seconds=J.JUST + 1)
        self.assertIsNone(self.a.heard(FOG, MEMBER_D, "可以"))
        self.assertEqual(self.a.heard(FOG, MEMBER_D, "可以", named=True), "yes")

    def test_不行后面的话带过去_同意里夹着话的不敢算(self):
        self.ask()
        self.assertEqual(self.a.answer(FOG, MEMBER_D, "more", "可以，不过", self.send), J.MORE)
        self.a.answer(FOG, MEMBER_D, "no", "小黑 不行，先备份", self.send)
        self.assertEqual(self.sent, [("q1", False, False, "小黑 不行，先备份")])

    def test_没送到就留着_那头不等了就说一声(self):
        self.ask()
        def broken(*a):
            raise OSError("断了")
        self.assertEqual(self.a.answer(FOG, MEMBER_D, "yes", "可以", broken), J.LOST)
        self.assertEqual(self.a.heard(FOG, MEMBER_D, "可以"), "yes")
        self.assertEqual(self.a.answer(FOG, MEMBER_D, "yes", "可以", lambda *a: False), J.GONE)
        self.assertEqual(self.a.answer(FOG, MEMBER_D, "yes", "可以", self.send), J.GONE)

    def test_怎么问(self):
        text = J.question(q(what="把旧日志删掉\nmysql -u root\n password: NOT_A_REAL_VALUE " + "x" * 900), JOB)
        self.assertTrue(text.startswith("「示例项目甲」那件我停下来了，要你点头（删东西）：\n把旧日志删掉\n要跑的是：mysql"))
        self.assertNotIn("NOT_A_REAL_VALUE", text)
        self.assertIn("回“可以”就做", text)
        self.assertLess(len(text), 500)


class Fake(unittest.TestCase):
    def setUp(self):
        b = self.b = G.AgentMixin.__new__(G.AgentMixin)
        b.agent_set = table.settings((FOG,), {"demo_a": table.BOSS, SECONDARY: table.AUNT, MEMBER_D: table.HAND, MEMBER_C: table.HAND})
        b.tasks = NS(jobs=lambda: [JOB, OTHER | {"state": "干完"}])
        b.config, b._private, b._hey_at = NS(group=[FOG], group_switch=True, AtMe="@小黑"), {"主角色": "DemoA"}, {}
        self.wrote, self.ats, self.private, self.ok, self.items, self.back = [], [], [], True, [q()], []
        b._title = lambda g: g
        b._write = lambda g, t, where="", key="", at=None: self.ats.append(at) or self.wrote.append((g, t)) or self.ok
        b._say_private = lambda w, t, media=(), key="": self.private.append(t) or True
        for p in (mock.patch.object(G, "log"), mock.patch.object(A, "asks", lambda cfg: self.items),
                  mock.patch.object(A, "asks_answer", lambda cfg, *a: self.back.append(a) or True),
                  mock.patch.object(G.threading, "Thread", lambda target, args=(), **k: NS(start=lambda: target(*args)))):
            p.start()
            self.addCleanup(p.stop)

    def poll(self):
        self.b._asks_at = 0
        self.b._check_asks()

    def say(self, text, wxid=MEMBER_D, type="text", **more):
        m = NS(sender="x", sender_wxid=wxid, content=text, own_text=text, type=type, **more)
        return self.b._called(NS(who=FOG), m) and self.b._agent_reply(NS(who=FOG), m, text)


class Bot(Fake):
    def test_问一遍_本人答了送回去(self):
        self.b._to_me = lambda *a: False
        self.poll()
        self.poll()
        self.assertEqual(([g for g, _ in self.wrote], self.ats), ([FOG], [(MEMBER_D, "Demo")]))
        self.assertFalse(self.say("可以", MEMBER_C))
        self.assertFalse(self.say("可以", "路人"))
        self.assertEqual(self.back, [])
        self.assertEqual(self.say("可以"), J.DONE["yes"])
        self.assertEqual(self.back, [("q1", True, False, "")])
        self.assertFalse(self.say("可以"))
        self.assertEqual(self.private, [])

    def test_他俩派的_干完了的_都不去看(self):
        self.b.tasks.jobs = lambda: [JOB | {"by": "demo_a"}, JOB | {"by": SECONDARY}, JOB | {"state": "干完"}]
        with mock.patch.object(A, "asks", side_effect=AssertionError):
            self.poll()
        self.assertEqual(self.wrote, [])

    def test_出错不闹(self):
        with mock.patch.object(A, "asks", side_effect=OSError("断了")):
            self.poll()
        self.assertFalse(self.b._asks_busy)
        self.assertGreater(self.b._asks_at, time.monotonic())

    def test_群里老发不出去_不刷屏不改问别人(self):
        self.ok = False
        for _ in range(6):
            self.poll()
        self.assertEqual((len(self.wrote), self.private, self.b.job_asks.now), (J.TRIES, [], {}))
        self.b._to_me = lambda *a: False
        self.assertFalse(self.say("可以"))
        self.assertEqual(self.back, [])

    def test_同一人官方任务和群任务不能串(self):
        private = q() | {"by": JOB["giver"] | {"place": "跟Demo的私聊"}}
        for items in ([private], [q(job="官方任务")], [q() | {"wxid": MEMBER_C}], [q() | {"room": "别群@chatroom"}],
                      [q() | {"by": None}], [q() | {"by": JOB["giver"] | {"name": "别人"}}], [q(), private]):
            self.items = items
            self.poll()
            self.assertFalse(self.wrote)
        self.items = [q(), private | {"id": "私聊", "job": "私活"}]
        self.poll()
        self.assertEqual(len(self.wrote), 1)
        self.items = [private]  # 看到问题后身份变化，答前必须重查
        self.assertEqual(self.say("可以"), J.GONE)
        self.assertFalse(self.back)

    def test_问题号复用不代答_引用其他人也不算(self):
        self.b._to_me = lambda *a: False
        self.poll()
        self.assertFalse(self.say('行', type='quote', quotes_me=False))
        self.items = [q(at=2, what='改成另一个问题')]
        self.assertEqual(self.say('可以'), J.GONE)
        self.assertFalse(self.back)

    def test_旧群名仍按派活当时的身份_换群或撤权不代答(self):
        self.b._title = lambda g: "刚改过群名"
        self.poll()
        self.assertEqual(len(self.wrote), 1)
        self.b.tasks.jobs = lambda: [JOB | {"room": "冒名@chatroom"}]
        self.assertEqual(self.say("可以"), J.GONE)
        self.assertFalse(self.back)


class Restart(Fake):
    """正问着的时候机器人重启了（2026-12-26 06:34 模拟确认消息未及时处理）。"""

    def setUp(self):
        super().setUp()
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path, self.rows = os.path.join(d.name, "asks.json"), []
        self.b._to_me, self.b.wx = lambda *a: False, NS(missed=lambda g, n: self.rows)
        self.b.job_asks = J.Asks(self.path)
        self.poll()
        self.assertEqual(len(self.wrote), 1)

    def heard(self, own, wxid=MEMBER_D, after=1, text="", kind="text"):
        self.rows.append({"wxid": wxid, "own": own, "text": text or own, "kind": kind, "time": (datetime.now() + timedelta(seconds=after)).replace(microsecond=0)})

    def restart(self):
        self.b.job_asks = J.Asks(self.path)
        self.poll()
        self.poll()

    def test_起来以后回的_认得_不重问(self):
        self.restart()
        self.assertEqual((len(self.wrote), self.back), (1, []))
        self.assertEqual(self.say("可以"), J.DONE["yes"])
        self.assertEqual(self.back, [("q1", True, False, "")])
        self.restart()
        self.assertEqual(len(self.back), 1)

    def test_停着的时候回的_补送一次_说一声(self):
        self.heard("可以", MEMBER_C)
        self.heard("可以", after=-60)                           # 问之前说的
        self.heard("[图片]", kind="image")
        self.restart()
        self.assertEqual(self.back, [])
        self.heard("可以")
        self.restart()
        self.assertEqual((self.back, self.wrote[1:]), ([("q1", True, False, "")], [(FOG, J.DONE["yes"])]))

    def test_改口的听最后那句(self):
        self.heard("可以", after=1)
        self.heard("不行，先备份", after=2, text="不行，先备份 [引用 小黑: 停下来了]", kind="quote")
        self.restart()
        self.assertEqual(self.back, [("q1", False, False, "不行，先备份")])

    def test_那头已经不等了_不吭声(self):
        self.heard("可以")
        self.items = []
        self.restart()
        self.assertEqual((len(self.wrote), self.back, J.Asks(self.path).now), (1, [], {}))

    def test_重启后不认复用问题号的私聊(self):
        self.heard('可以')
        self.items = [q() | {'by': JOB['giver'] | {'place': '跟Demo的私聊'}}]
        self.restart()
        self.assertEqual((self.back, self.b.job_asks.now), ([], {}))

    def test_盘上写坏了当没有_会再问一遍(self):
        with open(self.path, "w") as f:
            f.write("{坏")
        self.restart()
        self.assertEqual(len(self.wrote), 2)


class Missed(unittest.TestCase):
    def test_接上之前的才算漏掉的_后来的归监听(self):
        rows = [{"sort_seq": n, "sender_username": MEMBER_D, "type": "文本", "content": f"第{n}句", "create_time": 1790000000 + n, "local_id": n} for n in range(1, 4)]
        w = X.WeChat.__new__(X.WeChat)
        w._members, w._self_wxid, w.nickname, w._name2user, w._user2name, w._callbacks, w._listen_users, w._first = {}, "me", "小黑", {FOG: "g"}, {}, {}, set(), {}
        w._db = NS(get_messages=lambda user, limit: rows[::-1][:limit], search_contact=lambda name: [], get_nickname=lambda u: u)
        w._listener = NS(_watermark={}, add_listener=lambda user, cb: None)
        w.AddListenChat(FOG, print)
        rows.append(rows[0] | {"sort_seq": 4, "content": "第4句"})
        self.assertEqual([m["own"] for m in w.missed(FOG, 3)], ["第2句", "第3句"])
        w.AddListenChat(FOG, print)                             # 半路重新接的，不把听过的又算成漏掉的
        self.assertEqual([m["own"] for m in w.missed(FOG, 3)], ["第2句", "第3句"])


class Wire(unittest.TestCase):
    def test_认得的才留_出错抛出来(self):
        with mock.patch.object(A, "_brain", side_effect=A.requests.HTTPError()), self.assertRaises(A.requests.HTTPError):
            A.asks({})
        with mock.patch.object(A, "_brain", return_value={"items": [q(), {"id": "没有活"}]}):
            self.assertEqual([one["id"] for one in A.asks({})], ["q1"])
        with mock.patch.object(A, "_brain", return_value={"ok": False}):
            self.assertFalse(A.asks_answer({}, "q1", True))


if __name__ == "__main__":
    unittest.main()
