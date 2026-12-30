# -*- coding: utf-8 -*-
"""图和文件：收、看、带给派的活、发回来。加解密由假的那头用 openssl 另算一遍来对。"""
import base64
import io
import os
import tempfile
import time
import unittest
import zipfile
from datetime import datetime
from pathlib import Path

from base import Case, until
from fake import MEMBER_C, MEMBER_D, PRIMARY, World

import chat as chat_module
import chat_files
import ilink
import job_files
import media as media_module


def png(color="red", size=(64, 48)):
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, "PNG")
    return out.getvalue()


def docx(text):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("word/document.xml", f'<w:document xmlns:w="w"><w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>')
    return out.getvalue()


def words(said):
    return said if isinstance(said, str) else said[0]["text"]


def pictures(said):
    return [] if isinstance(said, str) else [base64.b64decode(p["image_url"]["url"].partition(",")[2]) for p in said if p["type"] == "image_url"]


class MediaCase(Case):
    def setUp(self):
        super().setUp()
        self.was, ilink.time = ilink.time, type("快", (), {"sleep": staticmethod(lambda s: None), "monotonic": staticmethod(time.monotonic)})
        self.again, chat_module.AGAIN = chat_module.AGAIN, 0.2
        self.work = Path(self.tmp.name) / "活里做的"
        self.work.mkdir()

    def tearDown(self):
        super().tearDown()
        ilink.time, chat_module.AGAIN = self.was, self.again

    def made(self, name, data):
        (self.work / name).write_bytes(data)
        return str(self.work / name)

    def seen(self):
        return self.w.asked[-1][1]

    def sent(self, name, n):
        self.heard(name, n)
        return [self.w.got(one) if isinstance(one, dict) else one for one in self.w.to(name)]


class Wire(unittest.TestCase):
    """协议这一层：加解密、断在半路、太大。"""

    def setUp(self):
        self.w, self.tmp = World(), tempfile.TemporaryDirectory()
        self.net = ilink.Net(self.w.url, lambda: "", self.w.url + "/cdn")
        self.to = Path(self.tmp.name) / "到"
        self.was, ilink.time = ilink.time, type("快", (), {"sleep": staticmethod(lambda s: None), "monotonic": staticmethod(time.monotonic)})
        self.login = {"base": self.w.url, "token": "tok-a", "user": "u"}

    def tearDown(self):
        ilink.time = self.was
        self.w.close()
        self.tmp.cleanup()

    def fetch(self, item, most=10 ** 8, seconds=20):
        self.net.fetch(item, self.to, most, time.monotonic() + seconds)
        return self.to.read_bytes()

    def test_down(self):
        """两种写法的钥匙、图自带的钥匙、没加密的图；长度正好是十六的倍数的、空的、几兆的都对得上。"""
        for data in (b"", b"x" * 16, b"y" * 17, os.urandom(3_000_001)):
            for item in (self.w.file("甲.bin", data), self.w.file("甲.bin", data, hexed=False), self.w.image(data), {"type": 2, "image_item": {"media": {"encrypt_query_param": self.w.put(data)}}}):
                self.assertEqual(self.fetch(item), data)

    def test_up(self):
        for full in (False, True):
            self.w.full = full
            for data in (b"z" * 16, os.urandom(2_000_003)):
                p = Path(self.tmp.name) / "发"
                p.write_bytes(data)
                got = self.w.got(ilink.file_item(*self.net.upload(self.login, p, ilink.FILE), "报价 表.xlsx"))
                self.assertEqual(got, (4, "报价 表.xlsx", data))
                self.assertEqual(self.w.got(ilink.image_item(*self.net.upload(self.login, p, ilink.IMAGE)))[2], data)
        body = next(c[2] for c in self.w.calls if c[0] == "getuploadurl")
        self.assertEqual((body["media_type"], body["to_user_id"], body["no_need_thumb"], body["base_info"]["channel_version"]), (3, "u", True, "2.4.10"))

    def test_round_trip(self):
        """自己传上去的，自己再取下来，还是原样。"""
        p = Path(self.tmp.name) / "发"
        p.write_bytes(b"abc" * 1000)
        self.assertEqual(self.fetch(ilink.file_item(*self.net.upload(self.login, p, ilink.FILE), "a")), b"abc" * 1000)

    def test_cut_down(self):
        """收到一半断了、那头出错：从头再来，一共三回；说不给了的不再试。"""
        data = os.urandom(500_000)
        self.w.bad_get = ["断", 500]
        self.assertEqual(self.fetch(self.w.file("a", data)), data)
        self.assertEqual(len(self.w.gets), 3)
        self.w.bad_get, self.w.gets = ["断"] * 9, []
        with self.assertRaises(ilink.Offline):
            self.fetch(self.w.file("a", data))
        self.assertEqual(len(self.w.gets), 3)
        self.w.bad_get, self.w.gets = [403], []
        with self.assertRaises(ilink.Refused):
            self.fetch(self.w.file("a", data))
        self.assertEqual(len(self.w.gets), 1)

    def test_cut_up(self):
        p = Path(self.tmp.name) / "发"
        p.write_bytes(os.urandom(400_000))
        self.w.bad_put = ["断", 502]
        self.assertEqual(self.w.got(ilink.file_item(*self.net.upload(self.login, p, ilink.FILE), "a"))[2], p.read_bytes())
        for bad, times in ((["断"] * 9, 3), ([403], 1)):
            self.w.bad_put, self.w.puts = bad, []
            with self.assertRaises(ilink.NotSent):
                self.net.upload(self.login, p, ilink.FILE)
            self.assertEqual(len(self.w.puts), times)
        self.w.bad_put = []
        for no in ({"ret": -1}, {"ret": 0}):
            self.w.no_upload = no
            with self.assertRaises(ilink.NotSent):
                self.net.upload(self.login, p, ilink.FILE)

    def test_big(self):
        """太大的不收完就停，盘上不留半截。"""
        with self.assertRaises(ilink.TooBig):
            self.fetch(self.w.file("a", b"x" * 5000), most=1000)
        self.assertEqual(self.fetch(self.w.file("a", b"x" * 1000), most=1000), b"x" * 1000)

    def test_wrong_key(self):
        item = self.w.file("a", b"hello")
        item["file_item"]["media"]["aes_key"] = base64.b64encode(os.urandom(16)).decode()
        with self.assertRaises(ilink.Offline):
            self.fetch(item)
        item["file_item"]["media"]["aes_key"] = "不是"
        with self.assertRaises(ilink.Refused):
            self.fetch(item)

    def test_url(self):
        """整个地址只认 https 的；别的当没给，自己拼。"""
        data = b"hi" * 50
        item = self.w.file("a", data)
        item["file_item"]["media"]["full_url"] = "file:///etc/passwd"
        self.assertEqual(self.fetch(item), data)


class See(MediaCase):
    """收到的，小黑看得到。"""

    def test_brain_picture(self):
        self.go("甲号")
        self.w.say("甲号", items=[self.w.image(png())])
        self.heard("甲号")
        self.assertEqual(len(pictures(self.seen())), 1)
        self.assertTrue(pictures(self.seen())[0].startswith(b"\xff\xd8"))
        path = next(self.box.glob("*/图片.jpg"))
        self.assertIn(str(path), words(self.seen()))
        self.assertEqual(path.read_bytes(), png())
        self.assertEqual(oct(self.box.stat().st_mode & 0o777), "0o700")

    def test_brain_file(self):
        """文件里的字带上，写明存在哪；名字里的坏东西去掉。"""
        self.go("甲号")
        self.w.say("甲号", items=[self.w.file("../../.报价'$(rm).docx", docx("一共三万八"))])
        self.heard("甲号")
        self.assertIn("一共三万八", words(self.seen()))
        path = next(self.box.glob("*/*.docx"))
        self.assertIn(f"xiaohei 要 '{path}'", words(self.seen()))
        self.assertFalse(set("'$") & set(path.name) or path.name.startswith("."))

    def test_long_file(self):
        """小助手一句最多收 8000 字。"""
        self.go("甲号")
        self.w.say("甲号", items=[self.w.file("长.txt", ("字" * 30000).encode())])
        self.heard("甲号")
        self.assertLess(len(words(self.seen())), 8000)
        self.assertIn("后面还有，没带", words(self.seen()))

    def test_quoted(self):
        """引用着早先的图问：只给了编号的，到自己存的里头找。小黑自己发过的也打得开。"""
        self.w.carry = [{"type": "image", "data": base64.b64encode(png("blue")).decode()}]
        self.go("甲号")
        first = self.w.say("甲号", items=[self.w.image(png())])
        self.sent("甲号", 2)
        self.w.carry = []
        self.w.say("甲号", items=[{"type": 1, "text_item": {"text": "这是啥颜色"}, "ref_msg": {"svr_id": str(first)}}])
        self.heard("甲号", 3)
        self.assertIn("这是啥颜色 [引用 甲号: [图片]]", words(self.seen()))
        self.assertEqual(len(pictures(self.seen())), 1)
        mine = next(r["id"] for r in self.hubs[0].chats[PRIMARY].rows() if r["me"] and r["kind"] == "image")
        self.w.gets.clear()
        self.w.say("甲号", items=[{"type": 1, "text_item": {"text": "你画的这张呢"}, "ref_msg": {"svr_id": mine}}])
        self.heard("甲号", 4)
        self.assertEqual((len(pictures(self.seen())), self.w.gets), (1, []))

    def test_not_got(self):
        """没取下来的、太大的，照实告诉脑子，别的照答。"""
        self.go("甲号")
        self.w.bad_get = [404] * 9
        self.w.say("甲号", items=[self.w.image(png())])
        self.heard("甲号")
        self.assertIn("没取下来，你看不到，照实说", self.seen())
        self.w.bad_get, was = [], chat_files.MOST
        try:
            chat_files.MOST = 1000
            self.w.say("甲号", items=[self.w.file("大.zip", b"x" * 5000)])
            self.heard("甲号", 2)
        finally:
            chat_files.MOST = was
        self.assertIn("这个文件超过 200MB，没取，照实说", self.seen())
        self.assertEqual([p for p in self.box.rglob("*") if p.is_file()], [])

    def test_voice(self):
        """语音用它自带的字；没转出来的直说没听清，不去问模型。"""
        self.go("甲号", "乙号", "示例丙")
        for n, want in (("甲号", "这条语音没听清，再说一遍，或者打字也行。"), ("乙号", "乙号，这条语音我没听清，您再说一遍，或者打字也行。"), ("示例丙", "这条语音没听清，再说一遍，或者打字也行。")):
            self.w.say(n, items=[{"type": 3, "voice_item": {"media": self.w.media(b"silk")}}])
            self.assertEqual(self.heard(n), [want])
        self.assertEqual((self.w.asked, self.model.seen), ([], []))

    def test_look(self):
        """示例丙的窗口：图编了号，他问才打开看，看的就是那张。"""
        shown = []

        def think(said, tools, out):
            if isinstance(said, list):                       # 单叫一次模型看图
                shown.extend(p for p in said if p["type"] == "input_image")
                return "是一张红的图"
            self.assertIn("look", tools)
            return f"看了：{out}" if out else ("look", {"numbers": [1], "question": "什么颜色"})
        self.think = think
        self.go("示例丙")
        self.w.say("示例丙", items=[self.w.image(png())])
        self.assertIn("是一张红的图", self.heard("示例丙")[0])
        self.assertEqual(len(shown), 1)
        self.assertIn("[图片 1]", str(self.model.seen[0]))

    def test_look_file(self):
        self.think = lambda said, tools, out: f"看了：{out}" if out else ("look", {"numbers": [1], "question": "多少钱"})
        self.go("Demo")
        self.w.say("Demo", items=[self.w.file("报价.docx", docx("一共三万八"))])
        self.assertIn("一共三万八", self.heard("Demo")[0])

    def test_several_in_one(self):
        """一条里带着两样的，都收下，各有各的号。"""
        h = self.go("示例丙")
        self.w.say("示例丙", items=[{"type": 1, "text_item": {"text": "两张"}}, self.w.image(png("red")), self.w.image(png("blue"))])
        self.heard("示例丙")
        self.assertEqual(len({r["thing"] for r in h.chats[MEMBER_C].rows() if r["thing"]}), 2)
        self.assertTrue(until(lambda: len([p for p in self.box.rglob("*.jpg")]) == 2))

    def test_early(self):
        """一收到就先取，等要看的时候那头已经不给了也不怕。"""
        h = self.go("示例丙")
        self.w.say("示例丙", items=[self.w.file("a.docx", docx("还在"))])
        self.heard("示例丙")
        until(lambda: list(self.box.rglob("a.docx")))
        self.w.files.clear()
        item = next(r["things"][0] for r in h.chats[MEMBER_C].rows() if r["thing"])
        self.assertIn("还在", h.media.open(item)[0])


class Send(MediaCase):
    """发回来。"""

    def job(self, name="示例丙", *more):
        def think(said, tools, out):
            return f"派不了：{out}" if out else ("assign_task", {"project": "示例项目甲", "kind": "改", "after": "", "gist": "做个表", "reply": "我去弄。"})
        self.think = think
        h = self.go(name, *more)
        self.w.say(name, "照这个做个表")
        self.heard(name)
        return h

    def finish(self, *lines, id="j1"):
        self.w.jobs[id] |= {"state": "干完", "result": "表做好了。\n" + "\n".join(f"发文件：{p}" for p in lines)}

    def test_job_files(self):
        """活做出来的图和文件，跟在结果后面发回派活那个人的窗口。"""
        self.job("示例丙", "Demo")
        self.finish(self.made("表.xlsx", b"xlsx" * 99), self.made("图.png", png()))
        got = self.sent("示例丙", 4)
        self.assertEqual(got[1:], ["表做好了。", (4, "表.xlsx", b"xlsx" * 99), (2, "", png())])
        self.assertEqual(self.w.to("Demo"), [])
        self.assertTrue(all(to == "示例丙@im.wechat" for token, to, *_ in self.w.sent))
        self.assertIn("发文件：完整路径", self.w.given[0]["task"])
        self.assertTrue(until(lambda: not [p for p in (self.home / "要发的").rglob("*") if p.is_file()]))

    def test_not_allowed(self):
        """不该发的一样都不出去，说清是哪个、为什么。"""
        self.job()
        old = self.made("旧的.xlsx", b"1")
        os.utime(old, (1, 1))
        os.symlink("/etc/passwd", self.work / "链.txt")
        big = self.made("大.pdf", b"1")
        os.truncate(big, job_files.BYTES_MAX + 1)
        for some in ((self.made("密码本.xlsx", b"1"), str(self.work / ".ssh/id_rsa"), str(media_module.BANNED[0] / "不该发的合成数据.xlsx"), old, str(self.work / "链.txt")),
                     (big, self.made("空.txt", b""), self.made("跑.exe", b"1"), "/Users/a/b.xlsx", "/没有/这个.txt")):
            for path in some:
                why = media_module.why_not(path, time.time())
                self.assertTrue(why, path)
        self.finish(self.made("密码本.xlsx", b"1"), str(self.work / ".ssh/id_rsa"), big, old, self.made("空.txt", b""), self.made("多.txt", b"1"))
        said = self.heard("示例丙", 3)[-1]
        self.hold(0.3)
        for one in ("「密码本.xlsx」没发成：名字像是装密码的", "「id_rsa」没发成：放在不能往外发的地方", "「大.pdf」没发成：超过 30MB，太大了", "「旧的.xlsx」没发成：不是这件活里做的", "「空.txt」没发成：是空的", "还有 1 个没发，一次最多 5 个。"):
            self.assertIn(one, said)
        self.assertEqual((len(self.w.to("示例丙")), self.w.puts), (3, []))

    def test_upload_broken(self):
        """传不上去：隔一会儿再来，不挡别的话；几轮都不成就说一声，后面的照发。"""
        h = self.job()
        self.think = lambda *_: "在。"
        self.w.bad_put = [403, 403, 403]
        self.finish(self.made("一.xlsx", b"1"), self.made("二.xlsx", b"2"))
        self.heard("示例丙", 2)
        self.w.say("示例丙", "人呢")
        until(lambda: (h.flush(), len(self.w.to("示例丙")) >= 5)[1], 10)
        got = [self.w.got(one) if isinstance(one, dict) else one for one in self.w.to("示例丙")]
        self.assertLess(got.index("在。"), next(i for i, g in enumerate(got) if "没发成" in str(g)))
        self.assertIn(f"「一.xlsx」没发成：微信没发出去。文件在 {self.work}/一.xlsx", got)
        self.assertEqual(got[-1], (4, "二.xlsx", b"2"))
        self.assertEqual(len(self.w.puts), 4)

    def test_refused(self):
        """传上去了可那头老不收：不压着刚答好的话，他开口两回都这样就说一声。只是 context 过期的，下回开口就补上。"""
        self.job()
        self.think = lambda said, tools, out: "在。"
        self.w.no_things = True
        self.finish(self.made("表.xlsx", b"1"))
        self.heard("示例丙", 2)
        self.w.say("示例丙", "一")
        self.assertEqual(self.heard("示例丙", 3)[-1], "在。")
        self.hold()
        self.assertEqual(len(self.w.to("示例丙")), 3)
        self.w.say("示例丙", "二")
        got = self.heard("示例丙", 5)
        self.assertEqual(sorted(t[:3] for t in got[3:]), ["「表.", "在。"])
        self.w.no_things = False
        self.finish(self.made("另.xlsx", b"2"), id="j1")
        self.hubs[0].chats[MEMBER_C].d["context"] = "旧的"
        self.w.refuse.add("旧的")
        self.hubs[0].chats[MEMBER_C].say("", "活 另外", [self.hubs[0].media.file(str(self.work / "另.xlsx"), "没成")])
        self.w.say("示例丙", "三")
        got = self.sent("示例丙", 7)
        self.assertEqual(got[5:], ["在。", (4, "另.xlsx", b"2")])

    def test_restart(self):
        """没送到的文件，重启以后接着发，只发一遍；原来那份删了也不怕。"""
        h = self.job()
        self.w.down = True
        path = self.made("表.xlsx", b"xlsx")
        self.finish(path)
        # 开场白刚送达时也可能还在 out；必须等成品副本真正排进去才能删原件。
        self.assertTrue(until(lambda: any(o["key"] == "活 j1" and any(p.get("path") and Path(p["path"]).is_file() for p in o["parts"])
                                          for o in h.chats[MEMBER_C].d["out"])))
        self.halt(h)
        os.unlink(path)
        self.w.down = False
        self.go("示例丙")
        got = self.sent("示例丙", 3)
        self.hold()
        self.assertEqual((got[1:], len(self.w.to("示例丙"))), (["表做好了。", (4, "表.xlsx", b"xlsx")], 3))

    def test_with_job(self):
        """派活时，刚发的图和文件一起带过去；引用着很早以前的也带。"""
        h = self.go("示例丙")
        old = self.w.file("老的.docx", docx("老"))
        self.think = lambda said, tools, out: "嗯。"
        self.w.say("示例丙", items=[self.w.image(png())])
        self.w.say("示例丙", items=[self.w.file("新的.docx", docx("新"))])
        self.heard("示例丙", 2)
        self.think = lambda said, tools, out: f"派不了：{out}" if out else ("assign_task", {"project": "示例项目甲", "kind": "改", "after": "", "gist": "合一下", "reply": "我去弄。"})
        self.w.say("示例丙", items=[{"type": 1, "text_item": {"text": "照这个改"}, "ref_msg": {"svr_id": "很早的", "message_item": old}}])
        self.assertEqual(self.heard("示例丙", 3)[-1], "我去弄。")
        task = self.w.given[0]["task"]
        self.assertIn("[图1]", task)
        self.assertIn("图在 ", task)
        for name in ("新的.docx", "老的.docx"):
            path = next(p for p in self.box.rglob(name))
            self.assertIn(str(path), task)
        self.assertEqual([p.name for p in self.box.glob("活-*/*")], ["01.jpg"])

    def test_draw(self):
        """画图：先说在画，画好了发回他的窗口，算一张。"""
        self.w.pictures = [{"type": "image", "data": base64.b64encode(png("green")).decode()}]
        self.think = lambda said, tools, out: "在画了。" if out else ("send_picture", {"text": "一片草地"})
        h = self.go("示例丙", "Demo")
        self.w.say("示例丙", "画一片草地")
        got = self.sent("示例丙", 2)
        self.assertEqual({got[0] if isinstance(got[0], str) else got[1], (got[1] if isinstance(got[0], str) else got[0])[0]}, {"在画了。", 2})
        self.assertEqual(self.w.drawn, [("picture", "一片草地", "方")])
        self.assertTrue(until(lambda: h.maker.used.count(MEMBER_C) == 1))
        self.assertEqual((self.w.to("Demo"), h.chats[MEMBER_C].d["drawing"]), ([], []))

    def test_draw_lost(self):
        """画好了没传上去：不算张数，留着，他再喊一声就发，不重画。"""
        self.w.pictures = [{"type": "image", "data": base64.b64encode(png("green")).decode()}]
        self.think = lambda said, tools, out: "在画了。" if out else ("send_picture", {"text": "一片草地"})
        h = self.go("示例丙")
        self.w.bad_put = [403] * 3
        self.w.say("示例丙", "画一片草地")
        until(lambda: (h.flush(), len(self.w.to("示例丙")) >= 2)[1], 10)
        self.assertIn("图画好了没发出去，再喊我一次。", self.w.to("示例丙"))
        self.assertEqual(h.maker.used.count(MEMBER_C), 0)
        self.w.say("示例丙", "再发一次")
        self.assertEqual(self.sent("示例丙", 3)[-1][0], 2)
        self.assertEqual(len(self.w.drawn), 1)
        self.assertTrue(until(lambda: h.maker.used.count(MEMBER_C) == 1))

    def test_draw_not(self):
        self.think = lambda said, tools, out: "在画了。" if out else ("send_picture", {"text": "一片草地"})
        self.go("示例丙")
        self.w.say("示例丙", "画一片草地")
        self.assertIn("图没画成：画不了这个", self.heard("示例丙", 2))

    def test_draw_restart(self):
        """画到一半重启：说一声，只说一遍。"""
        h = self.go("示例丙")
        self.w.say("示例丙", "早")
        self.heard("示例丙")
        h.chats[MEMBER_C].draws("图 9")
        self.halt(h)
        h = self.go("示例丙")
        self.assertIn("那张图没画完", self.heard("示例丙", 2)[-1])
        self.halt(h)
        self.go("示例丙")
        self.hold()
        self.assertEqual(len(self.w.to("示例丙")), 2)

    def test_brain_sends(self):
        """脑子带回来的图、语音：图重新存过再发，语音发成音频；坏的、多的说一声。"""
        import numpy as np
        import soundfile as sf
        wav = io.BytesIO()
        sf.write(wav, np.sin(np.arange(16000) / 10) * .5, 16000, format="WAV")
        b64 = lambda data: base64.b64encode(data).decode()
        self.w.carry = [{"type": "image", "data": b64(png())}, {"type": "voice", "data": b64(wav.getvalue()), "text": "早上好"}, {"type": "image", "data": b64(b"not a picture")}, {"type": "voice", "data": "???", "text": "晚安"}, {"type": "image", "data": b64(png())}]
        self.w.brain = lambda who, said: "给你"
        self.go("甲号")
        self.w.say("甲号", "来一样")
        got = self.sent("甲号", 4)
        self.assertEqual((got[0], got[1][0], got[2][0], got[2][1][-4:]), ("给你", 2, 4, ".mp3"))
        self.assertEqual(got[3], "（有图没发出去）\n（语音没发出去，说的是：晚安）\n（还有 1 样没发，一次最多 4 样）")

    def test_notice_file(self):
        """主动说的带着文件：只认说好的目录；到了才回执。"""
        was, job_files.FOR_HIM = job_files.FOR_HIM, str(self.work / "发他") + "/"
        try:
            (self.work / "发他").mkdir()
            (self.work / "发他" / "周报.pdf").write_bytes(b"%PDF")
            self.go("甲号")
            self.w.say("甲号", "早")
            self.heard("甲号")
            self.w.notices = [{"id": "n1", "text": "周报好了", "file": str(self.work / "发他" / "周报.pdf")}]
            self.assertEqual(self.sent("甲号", 3)[1:], ["周报好了", (4, "周报.pdf", b"%PDF")])
            until(lambda: self.w.done)
            self.w.notices = [{"id": "n2", "text": "还有这个", "file": self.made("别处.pdf", b"1")}]
            self.assertEqual(self.sent("甲号", 5)[3:], ["还有这个", "文件没发成：没放在说好的目录里"])
            until(lambda: len(self.w.done) == 2)
            self.assertEqual(self.w.done, ["n1", "n2"])
        finally:
            job_files.FOR_HIM = was

    def test_notice_order_across_limit(self):
        """同一文件只送一次。满十条先停，收齐后只交一次回执。"""
        folder = self.work / "发他"
        folder.mkdir()
        paths = []
        for name in ("甲.pdf", "乙.pdf"):
            (folder / name).write_bytes(b"%PDF")
            paths.append(str(folder / name))
        was, job_files.FOR_HIM = job_files.FOR_HIM, str(folder) + "/"
        try:
            h = self.go("甲号")
            self.w.say("甲号", "早")
            self.heard("甲号")
            c = h.chats[PRIMARY]
            self.assertTrue(until(lambda: not c.d["inbox"] and c.d.get("used") == 1))
            with c.lock:
                c.d.update(used=8, nearly=True)
            self.w.notices = [{"id": "batch", "text": "两份文件", "file": paths[0], "files": paths}]
            self.assertEqual(self.sent("甲号", 3)[1:], ["两份文件", (4, "甲.pdf", b"%PDF")])
            self.assertTrue(until(lambda: c.d.get("used") == 10))
            self.assertFalse(self.w.done)
            self.w.say("甲号", "继续")
            self.assertTrue(until(lambda: self.w.done))
            self.assertEqual(self.w.done, ["batch"])
            self.assertEqual([p[1] for p in self.sent("甲号", 5) if isinstance(p, tuple)], ["甲.pdf", "乙.pdf"])
        finally:
            job_files.FOR_HIM = was

    def test_plain_path(self):
        """别人目录里的（表情包），只读不动，原样发；没传上又没话说的，悄悄略过。"""
        h = self.go("甲号")
        self.w.say("甲号", "早")
        self.heard("甲号")
        path = self.made("7.gif", b"GIF89a-raw")
        part = {"kind": "sticker", "path": path, "label": "[表情包]", "lost": "", "rounds": 1}
        h.chats[PRIMARY].say("哈哈", "回 1", [part])
        self.assertEqual(self.sent("甲号", 3)[2], (2, "", b"GIF89a-raw"))
        self.w.bad_put = [403]
        h.chats[PRIMARY].say("再来", "回 2", [part, {"text": "后面的"}])
        self.assertEqual(self.heard("甲号", 5)[3:], ["再来", "后面的"])
        self.assertTrue(h.chats[PRIMARY].told("回 2") and Path(path).exists())

    def test_tidy(self):
        """收到的留七天；要发的里还等着发的不删。"""
        h = self.go("示例丙")
        h.chats[MEMBER_C].say("等着", "提醒 1", [h.media.file(self.made("等.xlsx", b"1"), "没成")])
        kept = Path(h.chats[MEMBER_C].d["out"][0]["parts"][1]["path"])
        old = self.box / "老的"
        old.mkdir()
        for p in (old, kept.parent):
            os.utime(p, (1, 1))
        h.tidy()
        self.assertEqual((old.exists(), kept.exists()), (False, True))
        h.chats[MEMBER_C].d["out"] = []
        os.utime(kept.parent, (1, 1))
        h.tidy()
        self.assertFalse(kept.exists())


if __name__ == "__main__":
    unittest.main()
