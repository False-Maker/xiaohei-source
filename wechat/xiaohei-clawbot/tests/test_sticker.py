# -*- coding: utf-8 -*-
"""表情包：挑一张、原样发出去、发不出去怎么办。图是现做的，不碰面板真存着的那套。"""
import io
import json
import unittest

from fake import MEMBER_C, PRIMARY, SECONDARY
from base import Case, until

import ilink
from hub import SORRY
from PIL import Image



def gif(n, frames=3):
    shots, out = [Image.new("RGB", (60, 40), (n * 20 % 256, i * 60, 90)) for i in range(frames)], io.BytesIO()
    shots[0].save(out, "GIF", save_all=True, append_images=shots[1:], duration=100, loop=0)
    return out.getvalue()


class Sticker(Case):
    def setUp(self):
        super().setUp()
        self.folder, self.offered = self.conf.parent / "表情包", []
        self.folder.mkdir()
        self.stock(1, 2, 3, 4)
        helper = self.w.helper

        def spy(path, q, body, *more):
            if path == "/v1/chat/completions":
                self.offered.append([s["id"] for s in body.get("stickers") or ()])
            return helper(path, q, body, *more)
        self.w.helper = spy

    def stock(self, *ids):
        for n in ids:
            (self.folder / f"{n}.gif").write_bytes(gif(n))
        (self.folder / "清单.json").write_text(json.dumps({"next": 99, "upto": "2026-12-26T00:00:00", "items": [{"id": n, "md5": f"m{n}", "sent": f"s{n}", "when": f"第{n}种场合"} for n in ids]}, ensure_ascii=False), encoding="utf-8")

    def bytes_of(self, item):
        """他手机上打开看到的那张。"""
        kind, _, raw = self.w.got(item)
        self.assertEqual(kind, ilink.IMAGE)
        return raw

    def test_bosses(self):
        """甲号、乙号：清单交给脑子，话先到，图跟着，跟存着的那张一个字节不差，编号那行不漏出去。"""
        self.w.brain = lambda who, said: "哈哈，冤枉啊\n[表情包 2]"
        h = self.go("乙号")
        self.w.say("乙号", "你又偷懒")
        text, item = self.heard("乙号", 2)
        self.assertEqual((text, self.offered), ("哈哈，冤枉啊", [[1, 2, 3, 4]]))
        self.assertEqual(self.bytes_of(item), gif(2))
        until(lambda: len(h.chats[SECONDARY].d["rows"]) == 3)
        self.assertEqual(h.chats[SECONDARY].d["rows"][-1]["own"], "[表情：第2种场合]")

    def test_others(self):
        """示例丙、Demo：清单写进提示词，挑了的一样发。"""
        self.think = lambda *_: "行行行\n[表情包 3]"
        self.go("示例丙")
        self.w.say("示例丙", "哈哈哈")
        text, item = self.heard("示例丙", 2)
        self.assertEqual((text, self.bytes_of(item)), ("行行行", gif(3)))
        self.assertIn("  3：第3种场合", self.model.seen[0][0]["content"])

    def test_alone(self):
        """只发一张、不说话也行；刚发过的先不给挑。"""
        self.w.brain = lambda who, said: "[表情包 1]" if said == "一" else "嗯"
        self.go("甲号")
        self.w.say("甲号", "一")
        self.assertEqual(self.bytes_of(self.heard("甲号")[0]), gif(1))
        self.w.say("甲号", "二")
        self.heard("甲号", 2)
        self.assertEqual(self.offered, [[1, 2, 3, 4], [2, 3, 4]])

    def test_no_such(self):
        """编了个没有的号：有话就只说话，光一张的说一声；编号都不漏出去。"""
        self.w.brain = lambda who, said: "好\n[表情包 77]" if said == "一" else "[表情包 77]"
        self.go("甲号")
        self.w.say("甲号", "一")
        self.assertEqual(self.heard("甲号"), ["好"])
        self.w.say("甲号", "二")
        self.assertEqual(self.heard("甲号", 2), ["好", SORRY])

    def test_not_up(self):
        """传不上去：话照样到，不补、不挡后面的；光一张的说一声。"""
        self.w.brain = lambda who, said: {"一": "好\n[表情包 1]", "二": "[表情包 2]"}.get(said, "在")
        self.w.bad_put = [403, 403]
        h = self.go("甲号")
        for i, said in enumerate("一二三", 1):
            self.w.say("甲号", said)
            self.heard("甲号", i)
        self.hold()
        self.assertEqual(self.w.to("甲号"), ["好", SORRY, "在"])
        self.assertEqual((h.chats[PRIMARY].d["out"], len(self.w.puts)), ([], 2))

    def test_not_taken(self):
        """传上去了，那头不收：也略过，下一句照常答，过时的那张不再冒出来。"""
        self.w.brain = lambda who, said: "好\n[表情包 1]" if said == "一" else "在"
        h = self.go("甲号")
        send, tried = h.net.send, []

        def no(login, context, item, id):
            if item["type"] == ilink.IMAGE:
                tried.append(id)
                raise ilink.Refused("ret=-2")
            return send(login, context, item, id)
        h.net.send = no
        self.w.say("甲号", "一")
        self.assertEqual(self.heard("甲号"), ["好"])
        until(lambda: tried)
        self.w.say("甲号", "二")
        self.assertEqual(self.heard("甲号", 2), ["好", "在"])
        self.hold()
        self.assertEqual((len(tried), h.chats[PRIMARY].d["out"]), (1, []))

    def test_quoted(self):
        """引用着我发的那张问：打得开，不去那头取。"""
        self.w.brain = lambda who, said: "[表情包 2]" if said == "一" else "嗯"
        h = self.go("乙号")
        self.w.say("乙号", "一")
        self.heard("乙号")
        until(lambda: len(h.chats[SECONDARY].d["rows"]) == 2)
        id = h.chats[SECONDARY].d["rows"][-1]["id"]
        self.w.say("乙号", items=[{"type": 1, "text_item": {"text": "这啥意思"}, "ref_msg": {"svr_id": id}}])
        self.heard("乙号", 2)
        said = self.w.asked[-1][1]
        self.assertEqual([p["type"] for p in said], ["text", "image_url"])
        self.assertIn("这啥意思 [引用 小黑: [表情：第2种场合]]", said[0]["text"])
        self.assertEqual(self.w.gets, [])

    def test_job(self):
        """派活那句不带表情。"""
        self.think = lambda said, tools, out: "我去看看。\n[表情包 1]" if out else ("assign_task", {"project": "示例项目甲", "kind": "查", "after": "", "gist": "查", "reply": "我去看看。"})
        self.go("示例丙")
        self.w.say("示例丙", "查一下")
        self.heard("示例丙")
        self.hold()
        self.assertEqual(self.w.to("示例丙"), ["我去看看。"])

    def test_yes(self):
        """话后面跟了表情，他再说“是的”，答的还是那句话。"""
        self.think = lambda *_: "要不要我去查？\n[表情包 1]"
        h, asked = self.go("示例丙"), []
        answer = h.agent.answer
        h.agent.answer = lambda ask, *a: (asked.append(ask.asked), answer(ask, *a))[1]
        self.w.say("示例丙", "这个怪")
        self.heard("示例丙", 2)
        self.w.say("示例丙", "是的")
        until(lambda: len(asked) == 2)
        self.assertEqual(asked, ["", "要不要我去查？"])

    def test_read_only(self):
        """面板那边添了新的能跟上；这边一个字都不往那个目录写。"""
        self.w.brain = lambda who, said: "[表情包 5]"
        h = self.go("甲号")
        self.stock(1, 2, 3, 4, 5)
        look = lambda: {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.folder.iterdir()}
        before = look()
        h.refresh()
        self.w.say("甲号", "来一张")
        self.assertEqual(self.bytes_of(self.heard("甲号")[0]), gif(5))
        self.hold()
        self.assertEqual(look(), before)

    def test_no_box(self):
        """一张都没存的时候照常说话，不提表情包。"""
        for p in self.folder.iterdir():
            p.unlink()
        self.folder.rmdir()
        self.go("甲号", "示例丙")
        self.w.say("甲号", "早")
        self.w.say("示例丙", "早")
        self.assertEqual(self.heard("甲号"), ["脑子答主角色：早"])
        self.assertEqual(self.heard("示例丙"), ["嗯，我在。"])
        self.assertEqual(self.offered, [[]])
        self.assertNotIn("# 发表情包", self.model.seen[0][0]["content"])


if __name__ == "__main__":
    unittest.main()
