# -*- coding: utf-8 -*-
"""离线测试：群进程只报心跳。夜里、白天、旧小助手都不取件、不回执。
不碰微信、不联网。在 SiverWXbot_plus 目录下跑 python -m unittest tests.test_live_words"""
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from types import SimpleNamespace as NS
from unittest import mock

sys.path[:0] = [os.path.dirname(os.path.dirname(os.path.abspath(__file__))), os.path.dirname(os.path.abspath(__file__))]
import agent_core as A
import agent_glue as G
from table import BOSS, settings


class Clock(datetime):
    hour_now = 12

    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 25, cls.hour_now, 0)


class Words(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.b = b = G.AgentMixin.__new__(G.AgentMixin)
        b.agent_set = settings(people={"boss": BOSS}, brain={"enabled": True})
        b.config = NS(split_long_text=lambda t, n: [t])
        b.reply_count_store = NS(was_send_success=bool, send_result_message=str)
        b.msg_received_count = b.msg_replied_count = 0
        b._private, b._notice, b._told = {"主角色": "DemoA"}, {}, set()
        self.sent, self.brain, self.items, self.done, Clock.hour_now = [], [], [], [], 12
        b.wx = NS(send_private=lambda t, who: self.sent.append(t) or True)
        for p in (mock.patch.object(G, "log", lambda lv, m: None), mock.patch.object(G, "datetime", Clock),
                  mock.patch.object(A, "ask_brain", lambda cfg, said, who, stickers=(): self.brain.append(said) or ("好", [], None)),
                  mock.patch.object(A, "notices", lambda cfg, who: list(self.items)),
                  mock.patch.object(A, "notices_done", lambda cfg, ids: self.done.extend(ids))):
            p.start()
            self.addCleanup(p.stop)

    def say(self, text):
        """他在私聊里打了一句，返回小黑回的。"""
        self.sent.clear()
        self.b._handle_private("主角色", NS(who="DemoA", wxid="boss", chat_type="friend"),
                               NS(attr="friend", type="text", content=text, own_text=text, sender_wxid="boss", id=1, shard="0"))
        return "\n".join(self.sent)

    def tick(self):
        self.b._beat_at = 0
        self.b._check_notices()
        for t in threading.enumerate():
            if t.name == "group-beat":
                t.join(10)

    def test_私聊上线和点头一概不收(self):
        for text in ("确认上线", "对", "派", "派2", "不派", "算了", "刚才的", "可以"):
            self.assertEqual((self.say(text), self.brain), ("", []))

    def test_新版空件旧版整份都不能确认(self):
        self.items = [{"id": "a", "text": "不要转发", "file": "/tmp/私聊.xlsx", "now": True}]
        self.b._told.add('a')
        for Clock.hour_now, data in ((2, []), (12, self.items), (23, self.items)):
            with mock.patch.object(A, '_brain', return_value={'items': data}) as call:
                self.tick()
                self.b._check_notices()
                call.assert_called_once_with(self.b.agent_set.data['brain'], 'GET', '/notices?beat=only')
                self.assertAlmostEqual(self.b._beat_at - G.time.monotonic(), 5, delta=1)
            self.assertEqual((self.sent, self.done), ([], []))

    def test_心跳与旧通知开关和旧绑定无关_失败退避不降级(self):
        self.b._private.clear()
        self.b.agent_set.data['brain']['notify'] = False
        with mock.patch.object(A, '_brain', side_effect=OSError('断线')) as call:
            self.tick()
            self.b._check_notices()
            self.assertEqual(call.call_count, 1)
            self.assertFalse(self.b._beat_busy)
            self.assertAlmostEqual(self.b._beat_at - G.time.monotonic(), G.NOTICE_RETRY, delta=1)
        self.assertEqual((self.sent, self.done), ([], []))


if __name__ == "__main__":
    unittest.main()
