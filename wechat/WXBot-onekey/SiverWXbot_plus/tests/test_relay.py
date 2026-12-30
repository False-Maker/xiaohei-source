"""带话防误发协议单测。旧私聊入口已关，单独用假窗口验证原 Session，不给面板开通道。"""
import contextlib
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parent.parent), str(Path(__file__).resolve().parent)]
import agent_core as A
import agent_glue as G
import pass_on
import relay
import resend
import wxauto_compat as X
import wxbot_core as W
from table import settings
from test_same_chat import Win

ROOM, OTHER = "a@chatroom", "b@chatroom"
TITLE, SECOND = "青叶群", "蓝花群"
BODY = "# 两点  **出发**，带好东西！\n[表情包 7]"
REQUEST = "帮我去青叶群带句话：" + BODY
NOW = "你一直记得的：\n- 普通记事\n\n你在电脑上刚干的：\n- 普通工作"
SHORT = "他们俩的私事，群里不说："
LONG = "他们俩的私事，群里不说，谁问起都直说“这个不在群里说”："


class RelaySend(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir, self.win, self.logs, self.asked, self.rows = Path(tmp.name), Win(), [], [], {}
        self.model, self.now, self.members, self.n = "三点见。", NOW, [], 0
        self.names = {ROOM: TITLE, OTHER: SECOND, "boss": "甲", "user_b": "乙", "hand": "丙"}
        self.live = {ROOM: TITLE, OTHER: SECOND}
        self.dropped, self.missing = set(), set()
        self.lock = threading.RLock()
        b = self.b = W.WXBot.__new__(W.WXBot)
        w = self.w = b.wx = X.WeChat.__new__(X.WeChat)
        w._name2user = {n: u for u, n in self.names.items()}
        w._user2name, w._listen_users, w._listening = dict(self.names), set(self.names), True
        w._members, w._self_wxid, w.nickname = {}, "me", "小黑"
        w._db = NS(workdir=tmp.name, get_self_info=lambda: {"username": "me"}, get_nickname=self.names.get,
                   get_messages=lambda user, limit: self.rows.get(user, [])[-limit:][::-1],
                   search_contact=lambda name: [{"username": u, "nick_name": n} for u, n in self.names.items() if n == name])
        w._gui = NS(is_alive=lambda: True, _get_uia=lambda: self.win)
        w._keepalive = NS(on=lambda cold: contextlib.nullcontext())
        w.rooms = lambda: {u: {"name": n} for u, n in self.live.items()}
        w._called = lambda user, sender: self.names.get(sender, sender)
        b.agent_set = settings({TITLE: ROOM, SECOND: OTHER})
        b._private, b._pass_wait, b.msg_received_count, b.msg_replied_count = {A.OWNER: "甲", A.AUNT: "乙"}, {}, 0, 0
        b.config = NS(group=[TITLE, SECOND], group_switch=True, group_listen_only=False, split_long_text=lambda t, n: [t])
        b.run_flag, b._stop_event, b.reply_count_store = True, threading.Event(), NS(was_send_success=bool, send_result_message=str)
        b.tasks, b.box, b.voices = NS(book=lambda: []), NS(offer=lambda *_: []), NS(fill=lambda rows: rows)
        b.agent = A.Agent(b.agent_set, None, lambda: (NS(responses=NS(create=self.create)), "假", ""), None, self.logs.append,
                          now=lambda *_: self.now, members=lambda _: self.members)
        b._get_group_prompt = lambda _: "测试群场合"
        b._red_line = lambda _: ""
        b.is_err = mock.Mock()
        self.brain = mock.Mock(return_value=("普通回答", [], None))
        self.win.box.SendKeys = self.press
        for obj, name, value in [(mod, "log", lambda *a, **k: self.logs.append(str((a, k)))) for mod in (W, X, G)] + [
                (X, "LANDED_SECONDS", -1), (X.rhythm, "nap", lambda *_: None), (X.rhythm, "gate", lambda *_: self.win.on_gate and self.win.on_gate()),
                (X.send_turn, "LINE", NS(turn=lambda _: self.lock)), (A, "ask_brain", self.brain)]:
            patch = mock.patch.object(obj, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def create(self, **params):
        self.asked.append(params)
        return NS(output=[], output_text=self.model)

    def put(self, user, sender, text, kind="文本", delivered=True):
        self.n += 1
        row = {"local_id": self.n, "shard": "test", "sort_seq": self.n, "type": kind, "sender_username": sender,
               "content": text, "key": str(self.n) if delivered else "", "create_time": int(time.time())}
        self.rows.setdefault(user, []).append(row)
        return row

    def press(self, keys, waitTime=0):
        count = len(self.win.sent)
        self.win.press(keys, waitTime)
        if len(self.win.sent) > count:
            title, text, _ = self.win.sent[-1]
            user = self.w._name2user[title]
            if user not in self.missing:
                self.put(user, "me", text, delivered=user not in self.dropped)

    def message(self, own, user="boss", sender=None, quote=""):
        row = self.put(user, sender or user, own, "引用" if quote else "文本")
        msg = self.w._message(row, user)
        if quote:
            msg.content, msg.type = f"{own} [引用 {quote}]", "quote"
        return msg, NS(who=self.names[user], wxid=user, chat_type="group" if user.endswith("@chatroom") else "friend")

    def test_personal_callback_never_enters_relay(self):
        for user in ('boss', 'user_b', 'hand', ROOM):
            for text in (REQUEST, '确认发送'):
                self.b.message_handle_callback(*self.message(text, user))
        self.assertEqual((self.win.sent, self.logs), ([], []))
        self.brain.assert_not_called()
        self.assertIn('没有可用', relay.offline(relay.parse(REQUEST)))

    def handle(self, msg, chat):
        if chat.chat_type != 'friend' or chat.wxid != msg.sender_wxid:
            return
        who = self.b.agent_set.who(chat.wxid)
        if self.b._private.get(who) != chat.who:
            return
        sessions = self.b.__dict__.setdefault('_relays', {})
        session = sessions.setdefault(chat.wxid, relay.Session())
        try:
            answer = session.handle(self.b, who, chat, msg, msg.own_text)
        except OSError:
            answer = relay.NO
        if isinstance(answer, str) and answer:
            self.w.send_private(pass_on.NOTE + answer, chat.who)

    def say(self, *a, **k):
        self.handle(*self.message(*a, **k))
        self.b.is_err.assert_not_called()
        return self.win.sent[-1][1] if self.win.sent else ""

    def groups(self):
        return [(n, t) for n, t, _ in self.win.sent if n in (TITLE, SECOND)]

    def test_preview_verbatim_then_confirm_once(self):
        self.b._pass_wait["甲"] = (time.monotonic() + 30, pass_on.What("旧的"))
        shown = self.say(REQUEST)
        self.assertIn("「青叶群」", shown)
        self.assertIn("\n" + BODY + "\n", shown)
        self.assertIn("确认发送", shown)
        self.assertEqual((self.groups(), self.b._pass_wait), ([], {}))
        self.assertIn("已发到", self.say("对"))
        self.say("确认发送")
        self.say("对")
        self.assertEqual(self.groups(), [(TITLE, BODY)])
        self.assertEqual(self.asked, [])
        self.brain.assert_not_called()
        self.assertNotIn("出发", str(self.logs))
        self.assertNotIn("出发", (self.dir / "no_retry.json").read_text(encoding="utf-8"))

    def test_only_next_unquoted_exact_text(self):
        for reply in ("好", "可以", "对。", "确认发送！", "对，等会发", "取消", "先别发", "YES", "在吗", "对\n对", "确认上线"):
            self.say(REQUEST)
            self.say(reply)
            self.say("对")
        for word in relay.YES:
            shown = self.say(REQUEST)
            self.say(word, quote=shown)
            self.say("确认发送")
        self.assertEqual(self.groups(), [])
        self.brain.assert_not_called()

    def test_change_text_or_group_always_needs_new_preview(self):
        self.say(REQUEST)
        self.assertIn("\n改天\n", self.say("改成：改天"))
        self.assertIn("蓝花群", self.say("改发到蓝花群"))
        self.assertEqual(self.groups(), [])
        self.say("确认发送")
        self.assertEqual(self.groups(), [(SECOND, "改天")])
        self.say(REQUEST)
        self.say("去蓝花群说明早见")
        self.say("对")
        self.assertEqual(self.groups()[-1], (SECOND, "明早见"))

    def test_intervening_message_early_yes_and_lost_preview(self):
        first = self.message(REQUEST)
        early = self.message("对")
        self.handle(*first)
        self.handle(*early)
        self.say(REQUEST)
        self.put("boss", "boss", "插一句")
        self.say("对")
        self.say(REQUEST)
        self.put("boss", "me", "另一件事要确认")
        self.say("对")
        self.dropped.add("boss")
        self.say(REQUEST)
        self.dropped.clear()
        self.say("对")
        self.assertEqual(self.groups(), [])

    def test_cancel_expire_restart(self):
        self.say(REQUEST)
        with mock.patch.object(relay, "time", NS(monotonic=lambda: time.monotonic() + relay.SECONDS + 1)):
            self.say("对")
        self.say(REQUEST)
        self.b._relays = {}
        self.say("对")
        self.say("确认发送")
        self.assertEqual(self.groups(), [])
        self.brain.assert_not_called()

    def test_duplicates_and_concurrent_confirm(self):
        request = self.message(REQUEST)
        self.handle(*request)
        confirm = self.message("确认发送")
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda _: self.handle(*confirm), range(12)))
        self.handle(*request)
        self.say("对")
        self.assertEqual(self.groups(), [(TITLE, BODY)])
        self.assertEqual(sum("——原文结束——" in t for _, t, _ in self.win.sent), 1)
        self.b.is_err.assert_not_called()

    def test_different_sessions_do_not_mix(self):
        self.say(REQUEST)
        self.say("确认发送", "user_b")
        self.say("去蓝花群说三点钟", "user_b")
        self.assertEqual(self.groups(), [])
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda user: self.say("对", user), ["boss", "user_b"]))
        self.assertCountEqual(self.groups(), [(TITLE, BODY), (SECOND, "三点钟")])

    def test_binding_permission_other_entry(self):
        for user, sender in (("boss", "user_b"), ("hand", "hand"), (ROOM, "boss"), ("user_b", "hand")):
            self.say(REQUEST, user, sender)
            self.say("确认发送", user, sender)
        self.assertNotIn("出发", str(self.logs))
        with mock.patch.object(self.b.agent_set, "can", return_value=False):
            self.assertIn("完整权限", self.say(REQUEST))
        self.say("确认发送")
        self.say(REQUEST)
        with mock.patch.object(self.b.agent_set, "can", return_value=False):
            self.say("对")
        self.assertEqual(self.groups(), [])
        self.brain.assert_not_called()

    def test_ambiguous_missing_unbound_or_multiple(self):
        for s in ("去青群说：四点", "去青叶群和蓝花群说：四点", "去群里说：四点", "去青叶群带句话", "去青叶群说："):
            self.assertIn("没发", self.say(s))
            self.say("对")
        self.live["outside@chatroom"] = TITLE
        self.say(REQUEST)
        self.live.pop("outside@chatroom")
        self.say("对")
        self.names["friend"] = TITLE
        self.say(REQUEST)
        self.names.pop("friend")
        self.say("对")
        self.assertEqual(self.groups(), [])
        self.brain.assert_not_called()

    def test_renamed_stopped_detached_or_replaced_after_preview(self):
        for patch in (mock.patch.dict(self.live, {ROOM: "新名字"}), mock.patch.dict(self.live, {OTHER: TITLE}),
                      mock.patch.dict(self.live, {OTHER: TITLE}, clear=True), mock.patch.dict(self.w._name2user, {TITLE: OTHER}),
                      mock.patch.object(self.b.config, "group_switch", False), mock.patch.object(self.b.config, "group_listen_only", True),
                      mock.patch.object(self.b.config, "group", [SECOND]), mock.patch.object(self.b, "run_flag", False),
                      mock.patch.object(self.b.agent_set, "night", return_value=True), mock.patch.object(self.b.agent_set, "on", return_value=False),
                      mock.patch.object(self.w, "_listen_users", {"boss", OTHER}), mock.patch.object(self.w, "_listening", False)):
            self.assertIn("原文结束", self.say(REQUEST))
            with patch:
                self.say("对")
            self.say("确认发送")
            self.assertEqual(self.groups(), [])

    def test_replaced_receipt_or_account_and_old_message(self):
        self.say(REQUEST)
        self.rows["boss"][-1]["content"] += "改过了"
        self.say("对")
        self.say(REQUEST)
        with mock.patch.object(self.w._db, "get_self_info", return_value={"username": "different"}):
            self.say("确认发送")
        msg = self.message(REQUEST)
        self.rows["boss"][-1]["create_time"] -= 3600
        self.handle(*msg)
        self.say("确认发送")
        self.assertEqual(self.groups(), [])
        self.assertEqual(sum("——原文结束——" in t for _, t, _ in self.win.sent), 2)

    def test_disable_or_tamper_during_gate(self):
        self.say(REQUEST)
        self.win.on_gate = self.b._stop_event.set
        self.say("确认发送")
        self.b._stop_event.clear()
        self.win.on_gate = None
        self.say(REQUEST)
        self.win.on_gate = lambda: setattr(self.win, "value", BODY + "!") if self.win.chat == TITLE else None
        self.say("确认发送")
        self.assertEqual(self.groups(), [])

    def test_uncertain_no_success_no_retry_even_after_restart(self):
        for target in (self.dropped, self.missing):
            self.say(REQUEST)
            target.add(ROOM)
            self.assertIn("没能核实", self.say("对"))
            self.say("确认发送")
            target.clear()
        self.assertEqual(self.groups(), [(TITLE, BODY)] * 2)
        lost = self.rows[ROOM][-1]
        lost["create_time"] -= 100
        self.w._states = lambda *a: {self.w._row_id(lost): (resend.FAILED, 0)}
        self.assertEqual(self.w.resend_lost([TITLE]), [])
        self.assertEqual(self.groups(), [(TITLE, BODY)] * 2)

    def test_private_heading_long_and_short(self):
        for title in (LONG, SHORT):
            with self.subTest(title=title):
                self.win.sent.clear()
                self.now = f"{NOW}\n\n{title}\n- 第一项\n- 蓝色试验箱"
                shown = self.say("去青叶群说：取蓝色试验箱")
                self.say("对")
                self.assertEqual(self.groups(), [])
                self.assertNotIn("原文结束", shown)

    def test_private_heading_in_chat_cannot_hide_real_section(self):
        self.now = (f"{NOW}\n- 聊天举例：{SHORT}\n- 普通消息\n\n{LONG}\n- 蓝色试验箱\n\n"
                    f"- 条目里引用：{SHORT}\n- 后一项\n\n最近的聊天：\n- 公开消息")
        for item in ("蓝色试验箱", "后一项"):
            self.assertNotIn("原文结束", self.say("去青叶群说：" + item))
        for item in ("普通消息", "公开消息"):
            self.assertIn("原文结束", self.say("去青叶群说：" + item))
        self.assertEqual(self.groups(), [])

    def test_valid_now_without_private_and_changed_after_preview(self):
        self.now = NOW
        self.assertIn("原文结束", self.say(REQUEST))
        self.now += f"\n\n{LONG}\n- 出发"
        self.say("确认发送")
        self.now = NOW
        self.say("对")
        self.assertEqual(self.groups(), [])
        self.assertIn("原文结束", self.say(REQUEST))
        self.say("对")
        self.assertEqual(self.groups(), [(TITLE, BODY)])

    def test_missing_now_denies_preview_and_consumes_confirmation(self):
        for bad in ("", "  \n", None, {}, "异常返回", "你一直记得的：\n- 引用你在电脑上刚干的：", OSError("取不到")):
            with self.subTest(bad=bad):
                self.now = NOW
                self.assertIn("原文结束", self.say(REQUEST))
                with mock.patch.object(self.b.agent, "now", side_effect=[bad]):
                    self.assertIn("没发", self.say("对"))
                self.say("确认发送")       # 取数已恢复，旧确认仍不能补发
                with mock.patch.object(self.b.agent, "now", side_effect=[bad]):
                    self.assertNotIn("原文结束", self.say(REQUEST))
                self.say("确认发送")
                self.assertEqual(self.groups(), [])
        self.assertFalse(self.asked)
        self.brain.assert_not_called()

    def test_privacy_and_failing_closed(self):
        self.now = f"{NOW}\n\n{SHORT}\n- 蓝色试验箱"
        for text in ("蓝色试验箱", "密码是示例", "@所有人 测试", "有\u202e隐藏字符", "0" * 18, "长" * 1500):
            self.assertNotIn("原文结束", self.say("去青叶群说：" + text))
            self.say("对")
        self.say(REQUEST)
        self.now += "\n- 出发"
        self.say("对")
        with mock.patch.object(self.w, "rooms", side_effect=OSError(BODY)):
            self.say(REQUEST)
        self.say("对")
        self.assertEqual(self.groups(), [])
        self.assertNotIn("出发", str(self.logs))
        self.brain.assert_not_called()

    def test_recheck_group_privacy_and_no_model_on_failure(self):
        with mock.patch.object(A, "AUNT_HERE", "就是示例姓名，别名"):
            self.assertNotIn("原文结束", self.say("去青叶群说：示例姓名到了"))
            self.members = [{"wxid": "user_b"}]
            self.assertIn("原文结束", self.say("去青叶群说：示例姓名到了"))
            self.members = []
            self.say("对")
        self.b._red_line = lambda _: relay.group_persona.SAME["- 做生意的事，谁问都不说。"]
        self.assertNotIn("原文结束", self.say("去青叶群说：报价见附件"))
        self.say("确认发送")
        self.assertEqual(self.groups(), [])
        self.brain.assert_not_called()

    def test_no_forwarding_preview_as_last_message(self):
        self.put("boss", "me", "有一条更早的回答也不能误转给群里的其他人。")
        preview = self.say(REQUEST)
        self.say("发到青叶群")
        self.say("发到蓝花群", quote="小黑: " + preview)
        self.say("确认发送")
        self.assertEqual(self.groups(), [])

    def test_draft_only_from_selected_group_no_tools(self):
        self.assertIn("哪句话", self.say("去青叶群回一句"))
        self.put(ROOM, "hand", "几点碰头？")
        self.put(OTHER, "hand", "无关的话")
        shown = self.say("去青叶群回一句")
        self.assertIn(self.model, shown)
        self.assertEqual(self.groups(), [])
        self.assertEqual(len(self.asked), 1)
        self.assertIn("几点碰头", str(self.asked))
        self.assertNotIn("无关的话", str(self.asked))
        self.assertFalse(self.asked[0].get("tools"))
        self.model = "模型改口了"
        self.say("对")
        self.assertEqual(self.groups(), [(TITLE, "三点见。")])
        self.brain.assert_not_called()
