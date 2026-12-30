# -*- coding: utf-8 -*-
"""几份测试共用的底子：一个假的微信那头加一个真的 Hub。"""
import json
import tempfile
import time
import unittest
from pathlib import Path

from fake import PEOPLE, TOK, Model, World

import agent_tasks
import chat as chat_module
import hub as hub_module
import ilink
import job_asks

agent_tasks.POLL_SECONDS = 0.1
job_asks.EVERY = hub_module.MORNING = 0.1


def until(check, seconds=6):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if got := check():
            return got
        time.sleep(0.02)
    return check()


class Case(unittest.TestCase):
    def setUp(self):
        self.w, self.tmp = World(), tempfile.TemporaryDirectory()
        self.home, self.box = Path(self.tmp.name) / "家", Path(self.tmp.name) / "收到的"
        (self.home / "登录").mkdir(parents=True)
        self.key = Path(self.tmp.name) / "key"
        self.key.write_text("key", encoding="utf-8")
        self.conf = Path(self.tmp.name) / "agent.json"
        self.settings()
        self.think, self.panel, self.hubs = lambda said, tools, out: "嗯，我在。", False, []

    def settings(self, **more):
        self.conf.write_text(json.dumps({"people": PEOPLE, "brain": {"enabled": True, "url": self.w.url + "/v1", "key_file": str(self.key), "quiet": [0, 0], **more}}, ensure_ascii=False), encoding="utf-8")

    def tearDown(self):
        for h in self.hubs:
            h.close(5)
        self.w.close()
        self.tmp.cleanup()

    def bind(self, *names, user=None, token=None, bot=None):
        for n in names:
            (self.home / "登录" / f"{n}.json").write_text(json.dumps({"bot": bot or f"bot-{n}", "user": user or f"{n}@im.wechat", "token": token or TOK[n], "base": self.w.url, "at": "2026-12-28T12:00:00"}), encoding="utf-8")

    def go(self, *names):
        self.bind(*names)
        self.model = Model(lambda *a: self.think(*a))
        h = hub_module.Hub(self.home, ilink.Net(self.w.url, lambda: "", self.w.url + "/cdn"), self.conf, running=lambda: self.panel, api=lambda: (self.model, "假", ""), box=self.box)
        self.hubs.append(h)
        h.start()
        return h

    def halt(self, h):
        h.close(5)
        for t in h.threads:
            t.join(3)
        self.hubs.remove(h)

    def heard(self, name, n=1, seconds=6):
        until(lambda: len(self.w.to(name)) >= n, seconds)
        return self.w.to(name)

    def hold(self, seconds=0.5):
        time.sleep(seconds)
