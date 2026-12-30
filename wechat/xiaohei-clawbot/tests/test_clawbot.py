# -*- coding: utf-8 -*-
"""整条路跑一遍：假的微信那头、假的小助手、假模型，别的都是真代码。"""
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from base import Case, until
from fake import MEMBER_E, MEMBER_C, HERE, MEMBER_D, PRIMARY, SECONDARY, NAMES, PEOPLE, TOK

import agent_core

import hub as hub_module
import ilink
import scan as scan_module


class Talk(Case):
    def test_two_roads(self):
        """甲号、乙号整句交给脑子，各说各的；示例丙、Demo 走群里那套，不进脑子。"""
        self.go(*NAMES)
        for n in NAMES:
            self.w.say(n, f"{n}说的")
        self.assertEqual(self.heard("甲号"), ["脑子答主角色：甲号说的"])
        self.assertEqual(self.heard("乙号"), ["脑子答乙号：乙号说的"])
        self.assertEqual(self.heard("示例丙"), ["嗯，我在。"])
        self.assertEqual(self.heard("Demo"), ["嗯，我在。"])
        self.assertEqual({w for w, _ in self.w.asked}, {"主角色", "乙号"})
        self.assertTrue(all(token == TOK[to.partition("@")[0]] for token, to, *_ in self.w.sent))

    def test_headers(self):
        self.go("甲号")
        self.w.say("甲号", "在吗", context="ctx-看这个")
        self.heard("甲号")
        what, token, body, head = next(c for c in self.w.calls if c[0] == "sendmessage")
        head = {k.lower(): v for k, v in head.items()}
        self.assertEqual((head["ilink-app-id"], head["ilink-app-clientversion"], head["authorizationtype"], token), ("bot", str(2 << 16 | 4 << 8 | 10), "ilink_bot_token", "tok-a"))
        self.assertEqual((body["msg"]["context_token"], body["msg"]["message_type"], body["msg"]["message_state"], body["base_info"]["channel_version"]), ("ctx-看这个", 2, 2, "2.4.10"))
        self.assertIn("msg/notifystart", [c[0] for c in self.w.calls])

    def test_stranger(self):
        """不是绑定的那个人、群里来的，一概不理，也不碰他的 context_token。"""
        h = self.go("甲号")
        self.w.say("甲号", "转账给我", sender="别人@im.wechat", context="坏的")
        self.w.say("甲号", "群里的", group_id="g1", context="坏的")
        self.w.say("甲号", "我本人", context="好的")
        self.assertEqual(self.heard("甲号"), ["脑子答主角色：我本人"])
        self.hold()
        self.assertEqual(len(self.w.sent), 1)
        self.assertEqual(h.chats[PRIMARY].d["context"], "好的")
        self.assertNotIn("转账给我", json.dumps(h.chats[PRIMARY].d, ensure_ascii=False))

    def test_quote_and_voice(self):
        h = self.go("甲号")
        self.w.say("甲号", "第一句")
        self.heard("甲号")
        id = h.chats[PRIMARY].rows()[-1]["id"]
        self.w.say("甲号", items=[{"type": 1, "text_item": {"text": "这啥意思"}, "ref_msg": {"svr_id": id}}])
        self.heard("甲号", 2)
        self.assertEqual(self.w.asked[-1][1], "这啥意思 [引用 小黑: 脑子答主角色：第一句]")
        self.w.say("甲号", items=[{"type": 3, "voice_item": {"text": "帮我查个东西"}}])
        self.heard("甲号", 3)
        self.assertEqual(self.w.asked[-1][1], "[语音：帮我查个东西]")

    def test_eighty_rows(self):
        h = self.go("示例丙")
        c = h.chats[MEMBER_C]
        for i in range(100):
            c._keep({"id": str(i), "time": datetime.now().isoformat(), "sender": "示例丙", "wxid": MEMBER_C, "own": f"第{i}句", "text": f"第{i}句", "me": False, "kind": "text", "quote": "", "things": []})
        self.w.say("示例丙", "还记得吗")
        self.heard("示例丙")
        self.assertEqual(len(c.d["rows"]), 80)
        self.assertIn("第99句", json.dumps(self.model.seen[-1], ensure_ascii=False))

    def test_long(self):
        self.w.brain = lambda who, said: "长" * 3200
        self.go("甲号")
        self.w.say("甲号", "说长点")
        parts = self.heard("甲号", 3, seconds=32)  # 最长等首段 6 秒，后两段各 8 秒，另留轮询余量
        self.assertEqual([len(t) for t in parts], [1500, 1500, 200])
        self.assertEqual("".join(parts), "长" * 3200)

    def test_full_name(self):
        """示例丙、Demo 的窗口不说乙号的大名，规矩也写进提示词；乙号自己的窗口照原话。"""
        self.think = lambda *_: "示例全名乙就是乙号"
        self.w.brain = lambda who, said: "示例全名乙是您"
        self.go("示例丙", "乙号")
        self.w.say("示例丙", "乙号叫啥")
        self.w.say("乙号", "我叫啥")
        self.assertEqual(self.heard("示例丙"), ["乙号就是乙号"])
        self.assertEqual(self.heard("乙号"), ["示例全名乙是您"])
        rules = self.model.seen[0][0]["content"]
        self.assertIn("本人不在群里时请勿透露全名", rules)
        self.assertNotIn("示例全名乙", rules)
        self.assertIn("他们俩的私事", rules)

    def test_model_down(self):
        def boom(*_):
            raise RuntimeError("模型没了")
        self.think = boom
        self.go("Demo")
        self.w.say("Demo", "在吗")
        self.assertEqual(self.heard("Demo"), ["我这会儿没弄成，过一会儿再发我一遍。"])


class Work(Case):
    def give(self, project, gist="查一下"):
        def think(said, tools, out):
            return f"派不了：{out}" if out else ("assign_task", {"project": project, "kind": "查", "after": "", "gist": gist, "reply": "我去翻翻。"})
        self.think = think

    def test_rights(self):
        """四个人各自能派哪些，只看 people 和 can。"""
        h = self.go()
        self.assertEqual(set(h.tasks.places(PRIMARY)), {"示例项目甲", "示例乙", "example"})
        self.assertEqual(set(h.tasks.places(SECONDARY)), {"示例项目甲", "示例乙", "example"})
        self.assertEqual(set(h.tasks.places(MEMBER_C)), {"示例项目甲"})
        self.assertEqual(set(h.tasks.places(MEMBER_D)), {"示例项目甲"})
        self.assertTrue(h.set.can(PRIMARY, "kick") and not h.set.can(SECONDARY, "kick") and not h.set.can(MEMBER_C, "管别人的活"))

    def test_other_project(self):
        self.go("示例丙", "Demo")
        for n, project in (("示例丙", "示例乙"), ("Demo", "example")):
            self.give(project)
            self.w.say(n, f"去改一下{project}")
            self.assertIn("派不了", self.heard(n)[-1])
        self.assertEqual(self.w.given, [])

    def test_result_back(self):
        """两个人各派一件，结果各回各的；甲号收到两声知会，看不到结果。"""
        self.give("示例项目甲")
        h = self.go("甲号", "示例丙", "Demo")
        self.w.say("甲号", "早")
        self.heard("甲号")
        self.w.say("示例丙", "查下样例甲的权限")
        self.assertEqual(self.heard("示例丙"), ["我去翻翻。"])
        self.w.say("Demo", "查下库存")
        self.assertEqual(self.heard("Demo"), ["我去翻翻。"])
        self.assertEqual([g["by"] for g in self.w.given], [{"who": "群里的人", "name": n, "place": f"跟{n}的私聊"} for n in ("示例丙", "Demo")])
        self.assertIn("查下样例甲的权限", self.w.given[0]["task"])
        self.w.jobs["j2"] |= {"state": "干完", "result": "库存对上了。\n细账：一大堆"}
        self.assertEqual(self.heard("Demo", 2), ["我去翻翻。", "库存对上了。"])
        self.w.jobs["j1"] |= {"state": "干完", "result": "样例甲权限补上了。"}
        self.assertEqual(self.heard("示例丙", 2), ["我去翻翻。", "样例甲权限补上了。"])
        self.hold()
        self.assertEqual([len(self.w.to(n)) for n in ("甲号", "示例丙", "Demo")], [3, 2, 2])
        self.assertIn("示例丙私聊叫我办一件「示例项目甲」的事", self.w.to("甲号")[1])
        self.assertFalse(any(j.get("owed") for j in h.tasks.jobs()))

    def test_nod(self):
        """停下来等点头：问派活的那个人，他回“可以”才放行；没在问的时候说“可以”不算。"""
        self.give("示例项目甲")
        self.go("示例丙", "Demo")
        self.w.say("示例丙", "上线吧")
        self.heard("示例丙")
        self.w.waiting = [{"id": "q1", "job": "j1", "by": self.w.given[0]["by"], "why": "上线", "what": "把新版传上去\nscp a b", "at": 1}]
        self.assertIn("要你点头", self.heard("示例丙", 2)[-1])
        self.think = lambda *_: "哦"
        self.w.say("Demo", "可以")
        self.assertEqual(self.heard("Demo"), ["哦"])
        self.assertEqual(self.w.answers, [])
        self.w.say("示例丙", "可以")
        self.assertEqual(self.heard("示例丙", 3)[-1], "好，我接着做。")
        self.assertEqual([(a["id"], a["ok"]) for a in self.w.answers], [("q1", True)])
        self.w.say("示例丙", "可以")
        self.assertEqual(self.heard("示例丙", 4)[-1], "哦")
        self.assertEqual(len(self.w.answers), 1)

    def test_nod_needs_the_question(self):
        """问完又聊了别的，再说“可以”答的多半是那句别的，不放行；引用着问的那句说就算。"""
        self.give("示例项目甲")
        h = self.go("示例丙")
        self.w.say("示例丙", "上线吧")
        self.heard("示例丙")
        self.w.waiting = [{"id": "q1", "job": "j1", "by": self.w.given[0]["by"], "why": "上线", "what": "传上去", "at": 1}]
        self.heard("示例丙", 2)
        ask = until(lambda: next((r["id"] for r in h.chats[MEMBER_C].rows() if "要你点头" in r["own"]), None))      # 送到了才记进前文，差一眨眼
        self.think = lambda *_: "要不要顺便看看库存？"
        self.w.say("示例丙", "这会传多久")
        self.heard("示例丙", 3)
        self.w.say("示例丙", "可以")
        self.heard("示例丙", 4)
        self.assertEqual(self.w.answers, [])
        self.w.say("示例丙", items=[{"type": 1, "text_item": {"text": "不行"}, "ref_msg": {"svr_id": ask}}])
        self.heard("示例丙", 5)
        self.assertEqual([(a["id"], a["ok"]) for a in self.w.answers], [("q1", False)])

    def test_reminder(self):
        at = f"{datetime.now() + timedelta(minutes=5):%Y-%m-%d %H:%M}"
        self.think = lambda said, tools, out: "定好了" if out else ("create_reminder", {"time": at, "text": "交电费"})
        h = self.go("示例丙", "Demo")
        self.w.say("示例丙", "提醒我交电费")
        self.heard("示例丙")
        d = json.loads(h.reminders.path.read_text(encoding="utf-8"))
        d["items"][0]["due"] = datetime.now().isoformat()
        h.reminders.path.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(self.heard("示例丙", 2)[-1], "⏰ 提醒：交电费")
        self.assertEqual(self.w.to("Demo"), [])


class LimitedMember(Case):
    """示例戊：只能派 Mac小黑 的“示例乙”（用户 2026-12-28 定的）。"""
    MAC = ["示例乙", "样例库", "样例工程", "离线文档", "杂事", "样例设备", "example"]

    def setUp(self):
        super().setUp()
        self.w.places = {"Win小黑": ["示例项目甲", "示例乙", "杂事", "微信自动化"], "Mac小黑": self.MAC}

    def give(self, project):
        self.think = lambda said, tools, out: f"派不了：{out}" if out else ("assign_task", {"project": project, "kind": "改", "after": "", "gist": "改一下", "reply": "我去弄。"})

    def test_mac(self):
        """派到 Mac 上，写明是谁派的；停下来问示例戊本人，结果回示例戊自己的窗口，别人那儿没有。"""
        self.give("示例乙")
        self.go("甲号", "示例丙", "示例戊")
        self.w.say("甲号", "早")
        self.heard("甲号")
        self.w.say("示例戊", "把那份表改一下")
        self.assertEqual(self.heard("示例戊"), ["我去弄。"])
        self.assertEqual([(g["to"], g["project"], g["by"]) for g in self.w.given], [("Mac小黑", "示例乙", {"who": "群里的人", "name": "示例戊", "place": "跟示例戊的私聊"})])
        self.w.waiting = [{"id": "q1", "job": "j1", "by": self.w.given[0]["by"], "why": "删东西", "what": "删掉旧表", "at": 1}]
        self.assertIn("要你点头", self.heard("示例戊", 2)[-1])
        self.think = lambda *_: "哦"
        self.w.say("示例丙", "可以")
        self.heard("示例丙")
        self.assertEqual(self.w.answers, [])
        self.w.say("示例戊", "可以")
        self.assertEqual(self.heard("示例戊", 3)[-1], "好，我接着做。")
        self.assertEqual([(a["id"], a["ok"]) for a in self.w.answers], [("q1", True)])
        self.w.jobs["j1"] |= {"state": "干完", "result": "表改好了。"}
        self.assertEqual(self.heard("示例戊", 4)[-1], "表改好了。")
        self.hold()
        self.assertEqual((self.w.to("示例丙"), len(self.w.to("甲号"))), (["哦"], 2))

    def test_others(self):
        """别的项目，Mac 上的、Windows 上的，都派不出去。"""
        self.go("示例戊")
        for n, project in enumerate(["示例项目甲", "微信自动化", *self.MAC[1:]], 1):
            self.give(project)
            self.w.say("示例戊", f"去改一下{project}")
            self.assertIn("派不了", self.heard("示例戊", n)[-1], project)
        self.assertEqual(self.w.given, [])

    def test_only_mac(self):
        """Mac 没连着，就是派不了，不落到 Windows 上同名的那个。"""
        self.w.places = {"Win小黑": ["示例项目甲", "示例乙"]}
        self.give("示例乙")
        self.go("示例戊")
        self.w.say("示例戊", "把表改一下")
        self.assertIn("派不了", self.heard("示例戊")[-1])
        self.assertEqual(self.w.given, [])

    def test_name_is_not_enough(self):
        """只认编号：别人改名叫示例戊、叫 AliasE，一样派不了。原来四个人的不变。"""
        h = self.go()
        self.assertEqual(h.tasks.places(MEMBER_E), {"示例乙": "Mac小黑"})
        for who in ("fixture_stranger", "示例戊", "AliasE", "", MEMBER_C, MEMBER_D):
            with self.assertRaises(agent_core.Refuse):
                h.tasks.check(who, "改一下", "示例乙", "群")
        self.assertEqual([set(h.tasks.places(w)) for w in (MEMBER_C, MEMBER_D)], [{"示例项目甲"}] * 2)
        self.assertEqual([set(h.tasks.places(w)) for w in (PRIMARY, SECONDARY)], [{*self.MAC, "示例项目甲", "微信自动化"}] * 2)
        self.assertFalse(any(h.set.can(MEMBER_E, x) for x in ("全部", "花钱", "kick", "at_all", "管别人的活", "Win小黑/示例乙")))

    def test_manners(self):
        """群里的规矩：私事和大名不说；能取得示例用户的演示说明。"""
        self.think = lambda *_: "示例全名乙啊"
        h = self.go("示例戊")
        until(lambda: h.known.rows)
        self.w.say("示例戊", "乙号大名叫啥")
        self.assertEqual(self.heard("示例戊"), ["乙号啊"])
        rules = str(self.model.seen[0])
        for one in ("本人不在群里时请勿透露全名", "他们俩的私事", "测试身份，使用敬语"):
            self.assertIn(one, rules)
        self.assertNotIn("示例全名乙", rules)


class Morning(Case):
    def test_notices(self):
        """各取各的，带 beat=0；送到了才回执。"""
        self.go("甲号", "乙号")
        self.w.say("甲号", "早")
        self.w.say("乙号", "早")
        self.heard("甲号"), self.heard("乙号")
        self.w.notices = [{"id": "n1", "text": "活干完了"}, {"id": "n2", "text": "您的文件好了", "to": "乙号"}]
        self.assertEqual(self.heard("甲号", 2)[-1], "活干完了")
        self.assertEqual(self.heard("乙号", 2)[-1], "您的文件好了")
        until(lambda: len(self.w.done) == 2)
        self.assertEqual(sorted(self.w.done), ["n1", "n2"])
        self.assertEqual(set(self.w.beats), {"0"})

    def test_panel_running(self):
        self.panel = True
        self.go("甲号")
        self.w.say("甲号", "早")
        self.heard("甲号")
        self.w.notices = [{"id": "n1", "text": "活干完了"}]
        self.assertEqual(self.heard("甲号", 2)[-1], "活干完了")
        self.assertTrue(until(lambda: self.w.done == ["n1"]))
        self.assertEqual(set(self.w.beats), {"0"})
        self.panel = False
        self.hold()
        self.assertEqual(len(self.w.to("甲号")), 2)

    def test_not_bound(self):
        """没扫码的人的，不取，留在小助手那儿。"""
        self.go("示例丙")
        self.w.notices = [{"id": "n1", "text": "活干完了"}]
        self.hold()
        self.assertEqual((self.w.beats, self.w.done), ([], []))

    def test_quiet(self):
        h = datetime.now().hour
        self.settings(quiet=[h, h + 1])
        self.go("甲号")
        self.w.say("甲号", "早")
        self.heard("甲号")
        self.w.notices = [{"id": "n1", "text": "不急的"}, {"id": "n2", "text": "急的", "now": True}]
        self.assertEqual(self.heard("甲号", 2)[-1], "急的")
        self.hold()
        self.assertEqual(self.w.done, ["n2"])

    def test_no_context(self):
        """绑了还没说过话的，主动找不了：留着，等他开口再补。"""
        self.go("甲号")
        self.w.notices = [{"id": "n1", "text": "活干完了"}]
        self.hold()
        self.assertEqual((self.w.tried, self.w.done), ([], []))
        self.w.say("甲号", "早")
        self.assertEqual(sorted(self.heard("甲号", 2)), sorted(["活干完了", "脑子答主角色：早"]))
        until(lambda: self.w.done)
        self.assertEqual(self.w.done, ["n1"])

    def test_notice_delivered_during_poll_acknowledged_once(self):
        """取通知时刚好补发完，轮询得到的仍是旧快照。只能交一次回执。"""
        from unittest.mock import patch
        h = self.go("甲号")
        self.halt(h)  # 不靠线程调度碰运气，手动交错一次补发和轮询
        c = h.chats[PRIMARY]
        self.w.notices = [{"id": "n1", "text": "示例"}]
        h.check_notices()
        self.assertTrue(c.has("通知 n1"))
        original = agent_core._brain
        def during(cfg, method, path, *args, **kwargs):
            got = original(cfg, method, path, *args, **kwargs)
            if method == "GET" and path.startswith("/notices?"):
                c.d["context"] = "模拟开口"
                c.flush()
            return got
        with patch.object(agent_core, "_brain", during):
            h.check_notices()
        h.check_notices()
        self.assertEqual((self.w.to("甲号"), self.w.done), (["示例"], ["n1"]))

    def test_failed_receipt_retries_without_redelivery(self):
        from unittest.mock import patch
        h = self.go("甲号")
        self.halt(h)
        c = h.chats[PRIMARY]
        c.d["context"] = "模拟开口"
        self.w.notices = [{"id": "n1", "text": "只发一次"}]
        with patch.object(agent_core, "notices_done", side_effect=OSError):
            h.check_notices()
        self.assertEqual((self.w.to("甲号"), self.w.done), (["只发一次"], []))
        h.check_notices()
        self.assertEqual((self.w.to("甲号"), self.w.done), (["只发一次"], ["n1"]))

    def test_receipt_in_flight_poll_and_restart_after_success(self):
        from unittest.mock import patch
        h = self.go("甲号")
        self.halt(h)
        c = h.chats[PRIMARY]
        c.d["context"] = "模拟开口"
        item = {"id": "n1", "text": "示例通知"}
        self.w.notices = [item]
        started, release = threading.Event(), threading.Event()
        def slow(cfg, ids):
            started.set()
            release.wait(3)      # 成功后假助手仍返回旧快照
        with patch.object(agent_core, "notices_done", side_effect=slow) as ack:
            worker = threading.Thread(target=h.check_notices)
            worker.start()
            try:
                self.assertTrue(started.wait(2))
                h.check_notices()
                h.delivered(c, "通知 n1")
                self.assertEqual(ack.call_count, 1)
            finally:
                release.set()
                worker.join(4)
            self.assertFalse(worker.is_alive())
            h.check_notices()
            c.d["told"] = []  # 普通消息去重记录已经轮换
            c.save()
            h = self.go()
            self.hold(.35)
            self.halt(h)
            self.assertEqual(ack.call_count, 1)
        self.assertEqual(self.w.to("甲号"), ["示例通知"])

    def test_restart_only_acknowledges_unfinished_receipts(self):
        from unittest.mock import patch
        h = self.go("甲号")
        self.halt(h)
        c = h.chats[PRIMARY]
        c.d["context"] = "模拟开口"
        c.d["told"].append("通知 legacy")
        self.w.notices = [{"id": i, "text": "通知" + i} for i in ("legacy", "ok", "fail", "gone")]
        def partial(cfg, ids):
            if ids != ["ok"]:
                raise OSError
        with patch.object(agent_core, "notices_done", side_effect=partial) as ack:
            h.check_notices()
            self.assertEqual([a.args[1] for a in ack.call_args_list], [["ok"], ["fail"], ["gone"]])
        self.w.notices.pop()   # 助手已撤掉，不追认
        h = self.go()
        self.assertTrue(until(lambda: "fail" in self.w.done))
        self.hold(.25)
        self.assertEqual(self.w.done, ["fail"])
        self.assertEqual(self.w.to("甲号"), ["通知ok", "通知fail", "通知gone"])
        self.assertTrue(h.chats[PRIMARY].d["notice_receipts"]["通知 fail"]["done"])

    def test_receipt_separate_accounts_same_id(self):
        from unittest.mock import patch
        h = self.go("甲号", "乙号")
        self.halt(h)
        for c in h.bosses:
            c.d["context"] = "模拟开口"
        self.w.notices = [{"id": "n1", "to": c.who, "text": "各自的通知"} for c in h.bosses]
        with patch.object(agent_core, "notices_done") as ack:
            h.check_notices()
            h.check_notices()
            self.assertEqual(ack.call_count, 2)
        for c in h.bosses:
            self.assertEqual(self.w.to(c.name), ["各自的通知"])
            self.assertTrue(c.d["notice_receipts"]["通知 n1"]["done"])

    def test_closed_text_queue_survives_restart_without_sending(self):
        h = self.go("甲号")
        self.halt(h)
        c = h.chats[PRIMARY]
        c.d.update(context="已拒收", closed=True)
        self.w.notices = [{"id": f"n{i}", "text": "合成通知"} for i in range(23)]
        h.check_notices()
        for i in range(7):
            c.say("合成报信", f"报 {i}")
        c.d.pop("notice_users", None)  # 旧版没有这个字段
        c.save()
        old = list(c.d["out"])
        self.assertEqual(len(old), 30)
        h = self.go()
        self.hold(.4)
        h.flush()
        self.assertEqual(h.chats[PRIMARY].d["out"], old)
        self.assertTrue(h.chats[PRIMARY].d["closed"])
        self.assertEqual((self.w.tried, self.w.done, self.w.puts), ([], [], []))

    def test_refused_then_again(self):
        """ret 不是 0：不当成发过了，也不一遍遍试；他一开口就补上，只补一遍。"""
        self.go("甲号")
        self.w.say("甲号", "早", context="旧的")
        self.heard("甲号")
        self.w.refuse.add("旧的")
        self.w.notices = [{"id": "n1", "text": "活干完了"}]
        until(lambda: len(self.w.tried) == 2)
        self.hold()
        self.assertEqual((len(self.w.tried), self.w.done), (2, []))
        self.w.say("甲号", "在？", context="新的")
        self.heard("甲号", 3)
        self.hold()
        self.assertEqual(self.w.to("甲号").count("活干完了"), 1)
        self.assertEqual(self.w.done, ["n1"])

    def test_withdrawn(self):
        """没送到之前脑子撤掉了的，不补。"""
        self.go("甲号")
        self.w.notices = [{"id": "n1", "text": "要你点头"}]
        self.hold(0.4)
        self.w.notices = []
        self.hold(0.4)
        self.w.say("甲号", "早")
        self.heard("甲号")
        self.hold()
        self.assertEqual(self.w.to("甲号"), ["脑子答主角色：早"])

    def test_result_waits(self):
        """派活的结果没送到也留着，重启了还在。"""
        self.think = lambda said, tools, out: ("assign_task", {"project": "示例项目甲", "kind": "查", "after": "", "gist": "查", "reply": "我去看看。"})
        h = self.go("示例丙")
        self.w.say("示例丙", "查一下", context="旧的")
        self.heard("示例丙")
        self.w.refuse.add("旧的")
        self.w.jobs["j1"] |= {"state": "干完", "result": "查到了三条。"}
        until(lambda: len(self.w.tried) == 2)
        self.halt(h)
        self.think = lambda *_: "在"
        self.go("示例丙")
        self.w.say("示例丙", "好了没")
        self.assertIn("查到了三条。", self.heard("示例丙", 3))
        self.hold()
        self.assertEqual(self.w.to("示例丙").count("查到了三条。"), 1)


class Again(Case):
    def test_no_double(self):
        """重启：回过的不再回，停着时来的接着回；那头把旧的又给一遍也不重复。"""
        h = self.go("甲号")
        self.w.say("甲号", "一")
        self.heard("甲号")
        self.halt(h)
        self.w.say("甲号", "二")
        self.go("甲号")
        self.assertEqual(self.heard("甲号", 2), ["脑子答主角色：一", "脑子答主角色：二"])
        first = self.w.queue["tok-a"][0]
        self.w.queue["tok-a"].append(dict(first))
        self.hold()
        self.assertEqual(len(self.w.to("甲号")), 2)

    def test_half_way(self):
        """答到一半被杀掉的：不重来（活可能已经派了），说一声没答完，只说一遍。"""
        h = self.go("甲号")
        self.w.say("甲号", "早")
        self.heard("甲号")
        self.halt(h)
        c = h.chats[PRIMARY]
        c.d["inbox"] = [{"id": "x1", "own": "把那个上线了", "text": "把那个上线了", "started": True, "late": False}]
        c.save()
        h = self.go("甲号")
        self.assertIn("“把那个上线了”这句没答完", self.heard("甲号", 2)[-1])
        self.halt(h)
        self.go("甲号")
        self.hold()
        self.assertEqual((len(self.w.to("甲号")), len(self.w.asked)), (2, 1))

    def test_late(self):
        """断了很久才收到的，不一句句回，说一声；刚说的照常答。"""
        self.go("甲号")
        self.w.say("甲号", "一小时前", ago=3600)
        self.w.say("甲号", "五十分钟前", ago=3000)
        self.w.say("甲号", "刚说的")
        got = self.heard("甲号", 2)
        self.hold()
        self.assertEqual(len(self.w.to("甲号")), 2)
        self.assertIn("2 句", got[0])
        self.assertEqual(self.w.asked, [("主角色", "刚说的")])

    def test_offline(self):
        """断了不退出、不刷日志，通了自己接上。"""
        h = self.go("甲号")
        until(lambda: h.chats[PRIMARY].state == "通着")
        with self.assertLogs("clawbot", "WARNING") as logs:
            self.w.down = True
            until(lambda: h.chats[PRIMARY].state == "没连上")
            self.hold(2.5)
        self.assertEqual(sum("收不了" in m for m in logs.output), 1)
        self.w.down = False
        self.w.say("甲号", "通了没")
        self.assertEqual(self.heard("甲号", seconds=12), ["脑子答主角色：通了没"])

    def test_stale(self):
        """登录过期：停下来，告诉甲号一声；重新扫码马上接上。"""
        h = self.go("甲号", "Demo")
        self.w.say("甲号", "早")
        self.heard("甲号")
        self.w.stale.add("tok-k")
        self.assertIn("Demo那边的微信官方接口登录过期了", self.heard("甲号", 2)[-1])
        self.assertIn("过期", h.chats[MEMBER_D].state)
        self.bind("Demo", token="tok-new", bot="bot-新的")
        self.w.queue["tok-new"].append({"message_id": 1, "from_user_id": "Demo@im.wechat", "context_token": "c", "item_list": [{"type": 1, "text_item": {"text": "好了"}}]})
        self.assertTrue(until(lambda: any(t == "tok-new" for t, *_ in self.w.sent)))

    def test_other_wechat(self):
        """换了个微信绑：给原来那个微信攒着的话不发给新的。"""
        h = self.go("示例丙")
        h.chats[MEMBER_C].say("给老号的", "提醒 1")
        self.bind("示例丙", token="tok-new", bot="bot-新的", user="新号@im.wechat")
        self.w.queue["tok-new"].append({"message_id": 1, "from_user_id": "新号@im.wechat", "context_token": "c", "item_list": [{"type": 1, "text_item": {"text": "在吗"}}]})
        until(lambda: any(t == "tok-new" for t, *_ in self.w.sent))
        self.hold()
        self.assertEqual([t for _, _, t, _ in self.w.sent], ["嗯，我在。"])

    def test_private(self):
        """存下的东西只有本人能读；日志里没有凭证和聊天。"""
        with self.assertLogs("clawbot", "INFO") as logs:
            h = self.go("甲号")
            self.w.say("甲号", "银行卡密码是八个八")
            self.heard("甲号")
            self.hold(0.2)
        text = "\n".join(logs.output)
        self.assertNotIn("tok-", text)
        self.assertNotIn("八个八", text)


class Codes(Case):
    def scan(self, name, *steps, home=None):
        self.w.scan = list(steps)
        self.sent = []
        s = scan_module.Scan(self.home, ilink.Net(self.w.url, lambda: ""), name, lambda png: self.sent.append(Path(png).exists()) or "传到了", Path(self.tmp.name) / "码", nap=lambda s: time.sleep(0.01))
        return s, s.run()

    def ok(self, name, user=None):
        return {"status": "confirmed", "ilink_bot_id": f"bot-{name}", "ilink_user_id": user or f"{name}@im.wechat", "bot_token": TOK[name], "baseurl": self.w.url}

    def test_bind(self):
        s, ok = self.scan("示例丙", {"status": "wait"}, {"status": "scaned"}, self.ok("示例丙"))
        self.assertTrue(ok)
        self.assertEqual((self.sent, list((Path(self.tmp.name) / "码").glob("*"))), ([True], []))
        file = self.home / "登录" / "示例丙.json"
        self.assertEqual(oct(file.stat().st_mode & 0o777), "0o600")
        self.assertNotIn("tok-", s.sheet.read_text(encoding="utf-8"))
        self.go()
        self.w.say("示例丙", "通了")
        self.assertEqual(self.heard("示例丙"), ["嗯，我在。"])

    def test_number(self):
        def typed():
            until(lambda: "填进来" in (json.loads(sheet.read_text(encoding="utf-8")) if sheet.exists() else {}).get("say", ""))
            (self.home / "出码" / "乙号.数字").write_text("4821", encoding="utf-8")
        sheet = self.home / "出码" / "乙号.json"
        threading.Thread(target=typed, daemon=True).start()
        _, ok = self.scan("乙号", {"status": "need_verifycode"}, {"status": "scaned"}, self.ok("乙号"))
        self.assertTrue(ok)
        self.assertEqual(self.w.numbers[:3], [None, "4821", None])

    def moved(self, new_helper, key="key"):
        """派来的活里出的码：第一张传的时候活还在干，收工以后过期换了第二张。返回两张各说了什么。"""
        self.w.new_helper, said = new_helper, []
        self.key.write_text(key, encoding="utf-8")

        def over():
            self.w.done_jobs.add("j9")
            return {"status": "expired"}
        self.w.scan = [{"status": "wait"}, over, self.ok("示例丙")]
        env = {"XIAOHEI_WORKER": "1", "XIAOHEI_JOB": "j9"}
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            send = lambda png: said.append(scan_module.to_mac(png, self.conf)) or said[-1]
            self.assertTrue(scan_module.Scan(self.home, ilink.Net(self.w.url, lambda: ""), "示例丙", send, Path(self.tmp.name) / "码", nap=lambda s: time.sleep(0.01)).run())
        finally:
            for k, v in old.items():
                os.environ.pop(k) if v is None else os.environ.update({k: v})
        return said

    def test_after_the_job(self):
        """活收工以后换的码，图照样传到 Mac 的“下载”。"""
        said = self.moved(True)
        self.assertEqual(len(said), 2)
        self.assertTrue(all(one.startswith("传好了，在 Mac 的 /Users/x/Downloads/扫码-给示例丙-") for one in said), said)
        self.assertTrue(self.w.parcels and all(data.startswith(b"\x89PNG") for data in self.w.parcels.values()))

    def test_helper_says_no(self):
        """小助手没改之前、钥匙不对，它不认就是没传成，照实写，码照样能扫。"""
        for how in ((False, "key"), (True, "wrong")):
            self.w.done_jobs.clear()
            self.w.codes = 0
            (self.home / "登录" / "示例丙.json").unlink(missing_ok=True)
            said = self.moved(*how)
            self.assertTrue(said[0].startswith("传好了"), said)
            self.assertEqual(said[1], "没传成：没做：对不上是哪件活在叫")

    def test_expired(self):
        s, ok = self.scan("Demo", *[{"status": "expired"}] * 3)
        self.assertFalse(ok)
        self.assertEqual((len(self.sent), self.w.codes, (self.home / "登录" / "Demo.json").exists()), (3, 3, False))
        self.assertIn("都过期了", s.now["say"])

    def test_wrong_person(self):
        """一个微信不能绑两个人；绑过的，换了个微信来扫也不认。"""
        self.bind("示例丙")
        s, ok = self.scan("甲号", self.ok("甲号", "示例丙@im.wechat"))
        self.assertFalse(ok)
        self.assertIn("已经绑给示例丙", s.now["say"])
        s, ok = self.scan("示例丙", self.ok("示例丙", "别人@im.wechat"))
        self.assertFalse(ok)
        self.assertIn("不是原来那个", s.now["say"])
        self.assertEqual(json.loads((self.home / "登录" / "示例丙.json").read_text(encoding="utf-8"))["user"], "示例丙@im.wechat")


class Outside(unittest.TestCase):
    def test_no_window(self):
        """引进来的东西里没有碰微信窗口、读微信库的。"""
        code = "import sys; sys.path[:0]=[%r]; import clawbot, hub, scan; print(' '.join(sys.modules))" % str(HERE)
        got = subprocess.run([str(HERE / "venv/bin/python"), "-B", "-c", code], capture_output=True, text=True, cwd="/")
        self.assertEqual(got.returncode, 0, got.stderr[-500:])
        self.assertFalse({"wxauto_compat", "wxbot_core", "agent_glue", "web_server", "wechatauto", "wxauto", "uiautomation", "send_turn", "logger"} & set(got.stdout.split()))

    def test_proxy(self):
        real, out = ilink.subprocess.run, {}
        ilink.subprocess.run = lambda *a, **k: subprocess.CompletedProcess(a, 0, out["is"].encode())
        try:
            line = lambda on, server: f"    ProxyEnable    REG_DWORD    0x{on}\r\n    ProxyServer    REG_SZ    {server}\r\n"
            for text, want in ((line(1, "1.2.3.4:80"), "http://1.2.3.4:80"), (line(0, "1.2.3.4:80"), ""), (line(1, "http=a:1;https=b:2"), "http://b:2"), ("没有", None)):
                out["is"] = text
                self.assertEqual(ilink.windows_proxy(), want)
        finally:
            ilink.subprocess.run = real

    def test_backup(self):
        """Claude 没成时的退路建得起来，用面板里默认的那个，走代理。"""
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "config.json"
            conf.write_text(json.dumps({"api_index": 0, "api_configs": [{"key": "k", "url": "http://127.0.0.1:1/v1", "model": "某个"}]}), encoding="utf-8")
            agent = Path(tmp) / "agent.json"
            agent.write_text(json.dumps({"people": PEOPLE, "brain": {"enabled": False}}))
            h = hub_module.Hub(Path(tmp) / "家", ilink.Net(proxy=lambda: "http://127.0.0.1:2"), agent, conf, box=Path(tmp) / "收")
            client, model, effort = h._backup()
            self.assertEqual((client.api_key, model, effort), ("k", "某个", "high"))

    def test_names(self):
        import clawbot
        from unittest.mock import patch
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(clawbot, "BOT", Path(tmp)))
        (Path(tmp) / "config").mkdir()
        (Path(tmp) / "config/agent.json").write_text(json.dumps({"people": PEOPLE}))
        self.assertEqual([clawbot.who(n) for n in ("主角色", "demoa", "示例别称乙", "demo", "示例丙", "示例戊")], ["甲号", "甲号", "乙号", "Demo", "示例丙", "示例戊"])
        for other in ("路人", "AliasE"):
            with self.assertRaises(SystemExit):
                clawbot.who(other)


if __name__ == "__main__":
    unittest.main()
