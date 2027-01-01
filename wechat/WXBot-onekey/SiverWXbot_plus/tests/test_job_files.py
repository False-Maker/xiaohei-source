# -*- coding: utf-8 -*-
"""派出去的活做好的文件，跟着结果发。"""
import json
import os
import sys
import tempfile
import time
import unittest
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
os.chdir(ROOT)
import agent_glue as G
import job_files as F
import group_route as R
import table

FOG = "白组"


class Files(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)

    def make(self, name, data=b"x", days=0):
        p = self.dir / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        os.utime(p, (time.time() - days * 86400,) * 2)
        return str(p)

    def test_挑出那几行_别的原样(self):
        text, paths = F.take("核对完了。\n发文件：/mnt/c/a/表 1.xlsx\n- 发文件: `C:\\b\\二.docx`\n发文件：/mnt/c/a/表 1.xlsx\n示例已经核对。\n要不要发文件：你定吧\n想接着干：cd /home")
        self.assertEqual(paths, ["/mnt/c/a/表 1.xlsx", "C:\\b\\二.docx"])
        self.assertEqual(text, "核对完了。\n示例已经核对。\n要不要发文件：你定吧\n想接着干：cd /home")
        self.assertEqual((F.take("没有文件"), F.take(None)), (("没有文件", []), ("", [])))

    def test_路径换成这边的写法(self):
        disk = F.disk(r"\\wsl$\Ubuntu\home\x")
        self.assertEqual((disk, F.disk(r"C:\x")), (r"\\wsl$\Ubuntu", r"\\wsl.localhost\Ubuntu"))
        for a, b in (("/mnt/c/a/b.xlsx", r"C:\a\b.xlsx"), ("C:/a/b.xlsx", r"C:\a\b.xlsx"), (r"D:\a\..\b.pdf", r"D:\b.pdf"), ("/home/demoa/x.pdf", r"\\wsl$\Ubuntu\home\demoa\x.pdf"),
                     ("/home/../etc/x.txt", r"\\wsl$\Ubuntu\etc\x.txt"), ("/Users/a/x.pdf", ""), ("~/x.pdf", ""), ("x.pdf", "")):
            self.assertEqual(F.local(a, disk), b, a)

    def test_哪些不发(self):
        now = time.time()
        for name, word in (("表.xlsx", ""), ("报告.PDF", ""), ("图.png", ""), ("跑.py", "这种文件"), ("agent.json", "这种文件"), ("没后缀", "这种文件"), (".ssh/说明.txt", "不能往外发"),
                           ("xwechat_files/a.docx", "不能往外发"), ("初始密码表.xlsx", "装密码的"), ("api_token.txt", "装密码的")):
            why = F.why_not(self.make(name), now)
            self.assertTrue(why == "" if not word else word in why, (name, why))
        self.assertIn("不在这台", F.why_not("", now))
        self.assertIn("没找到", F.why_not(str(self.dir / "没有.pdf"), now))
        self.assertIn("空的", F.why_not(self.make("空.txt", b""), now))
        with mock.patch.object(F, "BYTES_MAX", 3):
            self.assertIn("太大", F.why_not(self.make("大.zip", b"xxxx"), now))
        for inside in (F.HOME / "SiverWXbot_plus" / "README.md", F.HOME / "x.txt"):
            self.assertIn("不能往外发", F.why_not(str(inside), now, group=False))

    def test_旧文件不往群里发_跟这个群说过的可以_私聊不限(self):
        old = self.make("旧.xlsx", days=2)
        self.assertIn("不是这件活里做的", F.why_not(old, time.time()))
        self.assertEqual(F.why_not(old, time.time(), known=True), "")
        self.assertEqual(F.why_not(old, time.time(), group=False), "")
        self.assertTrue(F.said_before(r"C:\a\表.xlsx", ["表在 /mnt/c/a/表.xlsx"]) and F.said_before(r"C:\a\表.xlsx", [r"表在 C:\a\表.xlsx"]))
        self.assertFalse(F.said_before(r"C:\a\表.xlsx", ["没提"]) or F.said_before("", ["随便"]))

    def test_压缩包看一眼里面(self):
        def pack(name, *inside):
            p = self.dir / name
            with zipfile.ZipFile(p, "w") as z:
                for n in inside:
                    z.writestr(n, "x")
            return str(p)
        self.assertEqual(F.why_not(pack("a.zip", "材料/一.docx"), time.time()), "")
        for n in (".env", "a/.ssh/id", "b/server.pem", "prod.env", "密码.txt"):
            self.assertIn("配置或者密钥", F.why_not(pack("b.zip", n), time.time()), n)
        self.assertIn("打不开", F.why_not(self.make("坏.zip"), time.time()))

    def test_抄一份再发_原名不变(self):
        with mock.patch.object(F.tempfile, "gettempdir", lambda: str(self.dir)):
            a, kind = F.copy(self.make("表.xlsx", b"abc"))
            self.assertEqual((os.path.basename(a), kind, Path(a).read_bytes()), ("表.xlsx", "file", b"abc"))
            stale, mine = Path(a).parent, self.dir / "xiaohei_files" / "人放的"
            mine.mkdir()
            for p in (stale, mine):
                os.utime(p, (time.time() - 2 * F.KEEP_SECONDS,) * 2)
            self.assertEqual(F.copy(self.make("图.PNG"))[1], "image")
            self.assertEqual((stale.exists(), mine.exists()), (False, True))


class Send(Files):
    """真发那一段：假的微信，真的文件。"""
    def setUp(self):
        super().setUp()
        self.files, self.words, self.answers = [], [], []
        self.key = 'a' * 32
        patch = mock.patch.object(R, 'BOX', self.dir / '群交件')
        patch.start()
        self.addCleanup(patch.stop)
        self.dir = R.BOX / self.key
        self.dir.mkdir(parents=True)
        b = self.b = G.AgentMixin.__new__(G.AgentMixin)
        b.config = NS(group=[FOG], group_switch=True, split_long_text=lambda t, n=2000: [t[i:i + n] for i in range(0, len(t), n)])
        b.agent_set, b._friends, b._half = table.settings((FOG, "别的群"), {"boss": table.BOSS, "demo": table.HAND}), {}, {}
        b.tasks = R.Tasks(self.dir.parent.parent / '账.json', lambda: '', b.agent_set.can, room=b._group_room)
        b.tasks.by = b._by
        b._private = {"主角色": "DemoA"}
        b._write = lambda who, t, where="", key="", at=None: self.words.append((who, f"{at[1]}，{t}" if at else t)) or True
        b.wx = NS(title=lambda g: g, is_friend=lambda w: True, send_private_file=lambda path, who, kind: self.files.append((who, os.path.basename(path), kind)) or (self.answers.pop(0) if self.answers else ""),
                  SendMsg=lambda t, who: self.words.append((who, t)))
        b._sent = lambda r: not r
        b.reply_count_store = NS(send_result_message=str)
        self.jobs, self.naps = [], []
        for p in (mock.patch.object(G, "log"), mock.patch.object(G.time, "sleep", self.naps.append), mock.patch.object(F.tempfile, "gettempdir", lambda: str(self.dir))):
            p.start()
            self.addCleanup(p.stop)

    def done(self, *paths, by="demo", group=FOG, more=""):
        j = {"id": "j1", "group": group, "room": group + "@chatroom", "to": "Win小黑", "box": self.key, "by": by, "by_name": "K", "project": "示例项目甲", "state": "干完", "owed": 3, "at": (datetime.now() - timedelta(minutes=5)).isoformat(timespec="seconds"),
             "result": "做好了。\n" + "".join(f"发文件：{p}\n" for p in paths) + "一共 43 人。" + more}
        j['giver'] = self.b._by(j)
        self.jobs = [o for o in self.jobs if o['id'] != j['id']] + [j]
        G.agent_core.write_json(self.b.tasks.path, self.jobs)
        self.b._tell_one(j)

    def test_先说结果再发文件(self):
        self.done(self.make("表.xlsx"), self.make("图.png"))
        self.assertEqual(self.words, [(FOG, "K，做好了。\n一共 43 人。")])
        self.assertEqual(self.files, [(FOG, "表.xlsx", "file"), (FOG, "图.png", "image")])

    def test_那个群不接了_谁也不发(self):
        for by in ("boss", "demo"):
            self.done(self.make("表.xlsx"), by=by, group="别的群")
        self.assertEqual((self.files, self.words), ([], []))

    def test_没发成的只报序号不带原路径(self):
        self.done(self.make("旧.pdf", days=3), "/Users/a/在苹果上.pdf", self.make("好.pdf"))
        self.assertEqual([n for _, n, _ in self.files], ["好.pdf"])
        self.assertEqual(self.words[-1][1].count('没发成'), 2)
        for hidden in ('旧.pdf', '苹果上', '/Users', self.key):
            self.assertNotIn(hidden, str(self.words))

    def test_提到过的路径_新文件_私聊交件都不是本次授权(self):
        outside = self.make('../外面.xlsx')
        private = self.make('../../微信交件/别人的.pdf')
        self.jobs = [{"id": "j0", "group": FOG, "result": f"表在 {outside}"}]
        self.done(outside, str(Path(outside).resolve()), private, '/home/demoa/xiaohei-misc/发他/附件.pdf')
        self.assertEqual(self.files, [])
        self.assertNotIn('别人的', str(self.words))

    def test_大小写和分型_不能靠双后缀或假视频混进来(self):
        self.done(self.make('片子.MP4', b'\0\0\0\x18ftypmp42'), self.make('假.mp4'), self.make('假.mp4.exe'), self.make('文档.docx'))
        self.assertEqual(self.files, [(FOG, '片子.MP4', 'video'), (FOG, '文档.docx', 'file')])

    def test_最多五个(self):
        self.done(*(self.make(f"{i}.pdf") for i in range(7)))
        self.assertEqual(len(self.files), F.MOST)
        self.assertIn("还有 2 个没发", self.words[-1][1])

    def test_uncertain_attachment_stops_retries(self):
        self.answers = [{"uncertain": True}]
        self.done(self.make("回执.pdf"))
        self.assertEqual((len(self.files), self.naps), (1, []))
        self.assertIn(G.UNSURE, self.words[-1][1])

    def test_uncertain_text_stops_task_and_attachments(self):
        self.b._write = G.AgentMixin._write.__get__(self.b)
        self.b.wx.send_at = mock.Mock(return_value={"uncertain": True})
        self.done(self.make("说明.pdf"))
        self.b.wx.send_at.assert_called_once()
        self.assertEqual(self.b.tasks.jobs()[0]["owed"], 0)
        self.assertEqual((self.files, self.naps), ([], []))

    def test_没粘上再来_按过回车的不再来(self):
        self.answers = ["没能确认打开的是", ""]
        self.done(self.make("a.pdf"))
        self.assertEqual((len(self.files), len(self.naps), len(self.words)), (2, 1, 1))
        self.files.clear()
        self.answers = [f"发了 2 次，{G.PRESSED}"]
        self.done(self.make("b.pdf"))
        self.assertEqual(len(self.files), 1)
        self.assertIn("说不准发没发出去", self.words[-1][1])


class ForHim(Files):
    """Mac小黑、Win小黑直接发给主角色的文件：跟着一条主动私聊来。先发字，再发文件，断了只补文件。"""

    def test_通知文件不能直接进入群账(self):
        private = self.make('发他/成品.xlsx')
        self.assertFalse(R.copy_attachment({'to': 'Win小黑', 'state': '干完'}, private, 0)[0])

    def test_真的目录写对了(self):
        with mock.patch.object(F, "FOR_HIM", "/home/demoa/xiaohei-misc/发他/"), mock.patch.object(F, "HOME", r"\\wsl.localhost\Ubuntu\home\demoa\projects\WXBot-onekey"), mock.patch.object(F, "why_not", lambda *a: ""):
            self.assertEqual(F.for_him("/home/demoa/xiaohei-misc/发他/表.xlsx"), (r"\\wsl.localhost\Ubuntu\home\demoa\xiaohei-misc\发他\表.xlsx", ""))
            self.assertEqual(F.for_him("/home/demoa/xiaohei-misc/表.xlsx")[0], "")


if __name__ == "__main__":
    unittest.main()
