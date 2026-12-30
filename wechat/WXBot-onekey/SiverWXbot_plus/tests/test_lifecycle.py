# -*- coding: utf-8 -*-
"""机器人是谁停的：上线.py --拉起 靠它认，有人点的停不能给拉起来，自己停的才拉。"""
import threading
import unittest
from unittest import mock

import bot_lifecycle


class StoppedBy(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(bot_lifecycle, "log", lambda *a, **k: None)
        p.start()
        self.addCleanup(p.stop)
        self.life, self.quit = bot_lifecycle.BotLifecycle(), threading.Event()

    def start(self):
        self.quit.clear()
        self.assertTrue(self.life.start(lambda handle: [None for _ in iter(lambda: self.quit.wait(0.01) or handle.should_stop(), True)]).started)

    def by(self):
        now = self.life.snapshot()
        return now["state"], now["last_stop_reason"]

    def test_谁停的(self):
        self.start()
        thread = self.life.thread
        self.quit.set()                         # 掉登录、出错：自己停的
        thread.join(5)
        self.assertEqual(self.by(), ("stopped", None))
        self.start()
        self.life.stop(reason="面板停止")
        self.assertEqual(self.by(), ("stopped", "面板停止"))
        self.start()                            # 再点启动，上回的就不算了
        self.assertIsNone(self.by()[1])
        self.life.stop(reason="上线脚本")


if __name__ == "__main__":
    unittest.main()
