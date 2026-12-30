# -*- coding: utf-8 -*-
"""转发的聊天记录里的图：按指纹从盘上认，没有就自己把卡片点开。窗口和鼠标都是假的。"""
import hashlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
import agent_glue as G
import bundle as B
import record_media as R

ROOM = "1@chatroom"
MAIN, REC = 11, 22


def jpg(color):
    out = io.BytesIO()
    Image.new("RGB", (60, 40), color).save(out, "JPEG")
    return out.getvalue()


def rect(top, bottom):
    return NS(left=0, right=800, top=top, bottom=bottom)


class Disk(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dl = NS(db=NS(account_dir=d.name), decrypt_image=lambda p: Path(p).read_bytes()[:-31])
        self.img = Path(d.name, "msg", "attach", hashlib.md5(ROOM.encode()).hexdigest(), "2026-12", "Rec", "93ac", "Img")
        self.img.mkdir(parents=True)
        self.a, self.b, self.small = jpg("red"), jpg("blue"), jpg("pink")
        self.items = [self.item(self.a), self.item(self.b, self.small)]

    def item(self, data, small=b""):
        fp = lambda x: hashlib.md5(x).hexdigest() if x else ""
        return {"sender": "张三", "text": "[图片]", "own": "[图片]", "kind": "image", "time": None, "md5": fp(data), "size": len(data), "small_md5": fp(small), "small_size": len(small)}

    def put(self, name, data):
        (self.img / name).write_bytes(data + b"0" * 31)

    def test_只认指纹_不看文件名(self):
        p = R.Pictures(self.dl, ROOM)
        self.put("7", self.a)
        self.put("1", self.b[:-1] + b"?")                    # 名字对、大小也对，内容不是那张
        self.assertEqual((p.full(self.items[0]), p.full(self.items[1])), (self.a, None))
        self.put("1", self.b)
        self.assertEqual(p.full(self.items[1]), self.b)       # 后来下好了
        self.assertIsNone(p.full({"md5": "", "size": 0}))

    def collect(self, open_record):
        bot, self.opened = G.AgentMixin(), []
        bot.wx = NS(media=self.dl, open_record=lambda *a: self.opened.append(a[:3]) or open_record(a[3]))
        row = {"time": None, "sender": "DemoA", "text": "[聊天记录] T", "own": "[聊天记录] T", "kind": "merge", "record": self.items, "card": ("聊天记录T张三: [图片]", "T")}
        with mock.patch.object(G, "log", lambda *a: None):
            return B.collect([row], bot._picture_from("白组", ROOM), None, lambda m: None)

    def test_电脑上有的不点开(self):
        self.put("0", self.a), self.put("1", self.b)
        b = self.collect(None)
        self.assertEqual((len(b.pictures), b.lost(), self.opened), (2, "", []))

    def test_没有就点开一次_等齐了(self):
        def go(done):
            self.assertFalse(done())
            self.put("0", self.a), self.put("1", self.b)
            self.assertTrue(done())
            return ""
        b = self.collect(go)
        self.assertEqual((len(b.pictures), b.lost(), self.opened), (2, "", [("白组", "聊天记录T张三: [图片]", "T")]))

    def test_只下到小图_没点开_照实说(self):
        self.put("1_t", self.small)
        b = self.collect(lambda done: "屏幕上没找到那张卡片")
        self.assertEqual((len(b.pictures), b.lost()), (1, "1 张图没取到"))
        self.assertIn("只有小图，看不清的照实说", "".join(b.lines))
        self.assertEqual(len(self.opened), 1)


class Screen(unittest.TestCase):
    """假的微信：一列消息，点中卡片就弹出记录窗口，滚几下图才齐。"""
    def setUp(self):
        self.windows, self.closed, self.clicked, self.wheels, self.covered = {MAIN: "微信"}, [], [], [], False
        self.names, self.above, self.pops, self.left = ["早上好", "聊天记录T张三:[图片]\n张三: 急", "小黑 看下这个 引用 聊天记录T"], 0, True, 3
        self.uia = NS(_win=NS(NativeWindowHandle=MAIN), _force_foreground=lambda h: True, _message_list=self.rows, _row_content_point=lambda r: (400, (r.top + r.bottom) // 2),
                      _click_at=self.click, _wheel_at=self.wheel)
        fake = NS(GetWindowRect=lambda h: (0, 0, 800, 600))
        for p in (mock.patch.object(R, "_windows", lambda: dict(self.windows)), mock.patch.object(R, "_close", self.closed.append), mock.patch.object(R, "_front", lambda: REC if self.clicked and self.pops else MAIN), mock.patch.object(R, "_on", lambda h, x, y: not self.covered),
                  mock.patch.object(R.time, "sleep", lambda s: None), mock.patch.dict(sys.modules, {"win32gui": fake})):
            p.start()
            self.addCleanup(p.stop)

    def rows(self):
        shown = self.names if not self.above else ["别的话"] * 3
        return NS(BoundingRectangle=rect(0, 600), GetChildren=lambda: [NS(Name=n, BoundingRectangle=rect(i * 100, i * 100 + 90)) for i, n in enumerate(shown)])

    def click(self, x, y):
        self.clicked.append(y)
        if self.pops:
            self.windows[REC] = "T"

    def wheel(self, x, y, delta):
        self.wheels.append(delta)
        if delta > 0:
            self.above = max(self.above - 1, 0)
        else:
            self.left -= 1

    def go(self, seconds=5):
        return R.open_card(self.uia, "聊天记录T张三: [图片]", "T", lambda: self.left <= 0, seconds)

    def test_点中卡片_滚到齐_自己开的自己关(self):
        self.assertEqual((self.go(), self.clicked, self.closed, self.wheels), ("", [145], [REC], [-240] * 3))

    def test_滚上去了就往回找(self):
        self.above = 2
        self.assertEqual((self.go(), self.wheels[:2], self.closed), ("", [360, 360], [REC]))

    def test_被别的窗口盖着_不点(self):
        self.covered = True
        self.assertIn("盖着", self.go())
        self.assertEqual((self.clicked, self.closed), ([], []))

    def test_找不到不乱点(self):
        self.names = ["早上好"]
        self.assertIn("没找到", self.go())
        self.assertEqual(self.clicked, [])

    def test_点了没弹出来_别的窗口不动(self):
        self.pops = False
        self.assertIn("没打开", self.go(0.3))
        self.assertEqual(self.closed, [])

    def test_人自己开着的_用完不关(self):
        self.windows[REC] = "T"
        self.assertEqual((self.go(0.6), self.closed), ("", []))


if __name__ == "__main__":
    unittest.main()
