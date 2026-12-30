"""本机假微信和假模型：走绑定、收件、答复和重启，不接窗口，不开面板。"""
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from base import Case, until
from fake import NAMES, PEOPLE, TOK
import ilink
import relay

A, B = [n for n, w in NAMES.items() if PEOPLE[w].get("who")]
C = next(n for n, w in NAMES.items() if not PEOPLE[w].get("who"))
BODY = "# 两点  **出发**\n[表情包 7]"
REQUEST = "帮我去青叶群带句话：" + BODY


class DirectRelay(Case):
    def check_local(self):
        self.assertEqual((self.w.asked, self.model.seen, self.w.given, self.w.answers, self.w.drawn), ([], [], [], [], []))
        self.assertFalse(any("group_id" in m or "@chatroom" in m["to_user_id"] for m in self.w.tried))
        self.assertTrue(all(not (c.d["out"] or c.d["drawing"]) for h in self.hubs for c in h.chats.values()))

    def test_no_channel_even_if_panel_reports_running(self):
        self.panel = True
        h = self.go(A)
        self.w.say(A, REQUEST)
        self.assertEqual(self.heard(A), [relay.OFF + "可复制原文：\n" + BODY])
        self.w.say(A, "对")
        self.w.say(A, "确认发送")
        self.assertEqual(self.heard(A, 3)[1:], [relay.NO, relay.NO])
        h.flush()
        self.assertEqual(len(self.w.tried), 3)
        self.check_local()

    def test_concurrent_owners_duplicate_and_restart(self):
        h = self.go(A, B)
        def send(n):
            for _ in range(2):
                self.w.say(n, "去青叶群说测试" + str(n == A), id=23)
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(send, (A, B)))
        for name in (A, B):
            self.assertEqual(self.heard(name), [relay.OFF + "可复制原文：\n测试" + str(name == A)])
        for token, dest, text, _ in self.w.sent:
            self.assertEqual((token, dest), (TOK[A], A + "@im.wechat") if text.endswith("True") else (TOK[B], B + "@im.wechat"))
        self.check_local()
        self.halt(h)
        self.go()
        self.w.say(A, REQUEST, id=23)
        self.w.say(B, "对")
        self.assertEqual(self.heard(B, 2)[-1], relay.NO)
        self.assertEqual(len(self.w.tried), 3)
        self.check_local()

    def test_only_bound_full_access(self):
        h = self.go(A, C)
        self.w.say(A, REQUEST, sender="other")
        self.w.say(A, REQUEST, group_id="demo")
        self.w.say(A, REQUEST, message_type=2)
        self.w.say(C, REQUEST)
        self.assertEqual(self.heard(C), [relay.DENIED])
        with mock.patch.object(h.set, "can", return_value=False):
            self.w.say(A, REQUEST)
            self.assertEqual(self.heard(A), [relay.DENIED])
        self.assertEqual(len(self.w.tried), 2)
        self.check_local()

    def test_ambiguous_empty_quote_and_sensitive(self):
        self.go(A)
        for text in ("去青叶群带句话", "去红群和蓝群说：测试", "去青叶群回一句", "去青叶群说：密码是测试用词"):
            self.w.say(A, text)
        self.w.say(A, items=[{**ilink.text_item("确认发送"), "ref_msg": {"title": REQUEST}}])
        self.assertEqual(self.heard(A, 5), [relay.WHICH, relay.WHERE, relay.OFF, relay.UNSAFE, relay.NO])
        self.check_local()

    def test_refusal_no_retry_no_plaintext_in_logs(self):
        with self.assertLogs("clawbot", "INFO") as logs:
            h = self.go(A)
            self.w.refuse.add("expired")
            self.w.say(A, REQUEST, context="expired")
            self.assertTrue(until(lambda: self.w.tried and not h.chats[NAMES[A]].d["inbox"]))
            h.flush()
            self.w.say(A, "确认发送")
            self.assertEqual(self.heard(A), [relay.NO])
            self.assertEqual(len(self.w.tried), 2)
            self.check_local()
        for value in ("出发", "青叶", TOK[A], "expired"):
            self.assertNotIn(value, "\n".join(logs.output))

    def test_quote_voice_mix_and_context_isolation(self):
        h = self.go(A, C)
        self.w.say(A, items=[ilink.text_item("先看看"), ilink.text_item(REQUEST)])
        self.w.say(A, items=[{"type": ilink.VOICE, "voice_item": {"text": REQUEST}}])
        self.w.say(A, items=[{**ilink.text_item(REQUEST), "ref_msg": {"title": "示例"}}])
        self.assertEqual(self.heard(A, 3), [relay.NO] * 3)
        self.w.say(C, REQUEST)
        self.assertEqual(self.heard(C), [relay.DENIED])
        self.check_local()
        self.w.say(C, "你好")
        self.assertEqual(self.heard(C, 2)[-1], "嗯，我在。")
        self.assertNotIn("出发", str(self.model.seen))
        self.assertFalse(any("出发" in r["own"] for r in h.chats[NAMES[A]].rows()))

    def test_no_replay_of_interrupted_note(self):
        h = self.go(A)
        self.w.say(A, REQUEST)
        self.heard(A)
        self.halt(h)
        c = h.chats[NAMES[A]]
        c.d["inbox"] = [{"id": "interrupted", "started": True, "late": False, "own": REQUEST}]
        c.save()
        h = self.go()
        self.w.say(A, "确认发送")
        self.assertEqual(self.heard(A, 2)[-1], relay.NO)
        self.assertTrue(until(lambda: not h.chats[NAMES[A]].d["inbox"]))
        self.assertEqual(len(self.w.tried), 2)
        self.check_local()

    def test_only_ordinary_chat_goes_to_model(self):
        self.go(A)
        self.w.brain = lambda *_: "一般回答"
        self.w.say(A, "对")
        self.w.say(A, "我在青叶群说过什么？")
        self.w.say(A, REQUEST)
        self.assertEqual(self.heard(A, 3)[:2], ["一般回答"] * 2)
        self.assertEqual([text for _, text in self.w.asked], ["对", "我在青叶群说过什么？"])
