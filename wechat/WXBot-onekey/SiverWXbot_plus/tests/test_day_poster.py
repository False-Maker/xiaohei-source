# -*- coding: utf-8 -*-
"""群总结海报：挑哪天的话、挡什么、版面填得对不对、到点怎么发、没成怎么办。不联网、不开浏览器，模型和微信都是假的。"""
import io
import json
import os
import re
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
os.chdir(ROOT)
import agent_glue as G
import day_poster as D
from table import settings

DAY = date(2026, 12, 25)
PLAN = {"headline": "示例主题", "lead": "本日测试摘要。", "topics": [{"title": "模型对比", "state": "推进中",
        "points": [{"ref": 2, "text": "比较两份示例输出。"}]}], "todo": [{"ref": 2, "text": "明天复核示例。"}]}
REMIND = {"id": 2, "group": "G", "by": "u1", "by_name": "样例丙", "action": "do", "text": "生成前一天的群总结海报"}


def row(text, hour=9, day=DAY, wxid="u1", name="样例丙", **k):
    return {"time": datetime.combine(day, datetime.min.time()) + timedelta(hours=hour), "sender": name, "wxid": wxid, "text": text, "own": text, "me": False, "kind": "text", **k}


def api(*says):
    left, sent = list(says), []
    return (NS(responses=NS(create=lambda **k: sent.append(k) or NS(output_text=left.pop(0)))), "m", ""), sent


class Pick(unittest.TestCase):
    def test_只要那一天的_系统提示和红包不算(self):
        rows = [row("前一天", 23.99, DAY - timedelta(days=1)), row("零点", 0), row("半夜", 23.99), row("后一天", 0, DAY + timedelta(days=1)),
                row("进群了", kind="system"), row("红包", kind="money")]
        self.assertEqual([m["text"] for m in D.of_day(rows, DAY)], ["零点", "半夜"])
        self.assertAlmostEqual(D.back(DAY, datetime(2026, 12, 26, 10)), 34.1)

    def test_数的是人说的_小黑的不算(self):
        got = D.count([row("a", 9), row("b", 21), row("c", 21.5, wxid="u2"), row("我", 9, wxid="me", me=True), row("我", 9, wxid="me", me=True)])
        self.assertEqual((got["n"], got["people"], got["peak"], got["hours"][21], sum(got["hours"])), (3, 2, 21, 2, 3))

    def test_认得出是要群总结海报(self):
        self.assertTrue(D.wanted(REMIND))
        for change in ({"action": "say"}, {"text": "把昨天的群聊总结一下"}, {"text": "催一下海报"}):
            self.assertFalse(D.wanted({**REMIND, **change}), change)


def fact(text, ref=1):
    return {"ref": ref, "text": text}


def draft(points, **kw):
    return {**PLAN, "topics": [{"title": "文件复测", "state": "已定", "points": points}], **kw}


SOURCES = {1: row("早", 8)["time"], 2: row("晚", 21.5)["time"]}


class Write(unittest.TestCase):
    def test_模型看不到名字和密码_规矩带上(self):
        use, sent = api("好的：" + json.dumps(PLAN, ensure_ascii=False))
        got = D.write(use, "G", DAY, [row("密码：DUMMY_TEXT"), row("看看", wxid="u2", name="样例丁"), row("在", wxid="me", name="小黑", me=True)], "这个群的规矩：不谈钱")
        asked = json.dumps(sent[0]["input"], ensure_ascii=False)
        self.assertEqual([w in asked for w in ("样例丙", "样例丁", "DUMMY_TEXT", "P1", "P2: 看看", "这个群的规矩：不谈钱", "12 月 25 日")], [False] * 3 + [True] * 4)
        self.assertEqual(len(sent), 1)
        self.assertEqual(got["topics"][0]["points"], [{"time": "09:00", "text": "比较两份示例输出。"}])

    def test_正文引用和合并转发去名_只保留有文字的内容(self):
        use, sent = api(json.dumps(PLAN))
        rows = [row("样例丁 提议改期 [引用 未发言者: 周五复测]", kind="quote"),
                row("[聊天记录] 卡片上的昵称｜样例戊：周三复测", kind="merge", record=(
                    {"sender": "样例戊", "kind": "text", "text": "周三复测"}, {"sender": "样例己", "kind": "image", "text": "[图片]"})),
                row("样例丙 同意", name="样例丁", wxid="u2"), row("[图片]"), row("[语音 3秒]"), row("确认 https://example.invalid/a")]
        D.write(use, "G", DAY, rows)
        asked = sent[0]["input"][1]["content"]
        for name in ("样例丙", "样例丁", "样例戊", "样例己", "卡片上的昵称", "未发言者", "[图片]", "[语音", "example.invalid"):
            self.assertNotIn(name, asked)
        for text in ("周五复测", "周三复测", "同意"):
            self.assertIn(text, asked)

    def test_长文在预算内不砍_爆量也看开头结尾和中间更正(self):
        full = "开头" + "正文" * 600 + "末尾"
        out, sources = D.transcript([row(full)], set())
        self.assertIn(full, out)
        rows = [row("夜间已定", 23), row("凌晨通知", 0), row("开篇" + "长" * 95000 + "结论在此", 12)]
        out, sources = D.transcript(rows, set())
        self.assertLessEqual(len(out), D.WHOLE)
        self.assertEqual([v.hour for v in sources.values()], [0, 12, 23])
        for key in ("开篇", "结论在此", "夜间已定", "凌晨通知"):
            self.assertIn(key, out)
        long_text = "开头" + "段落，" * 31000 + "末句"
        out, sources = D.transcript([row("早", 8), row(long_text, 12), row("晚", 23)], set())
        self.assertTrue(D.WHOLE - 10 <= len(out) <= D.WHOLE)
        self.assertTrue("开头" in out and "末句" in out and "…" in out)
        rows = [row("第%d条" % i + "短" * 30, i / 200) for i in range(4800)]
        rows[2530]["text"] = "更正为下午"
        out, sources = D.transcript(rows, set())
        self.assertLessEqual(len(out), D.WHOLE)
        self.assertEqual({s.hour for s in sources.values()}, set(range(24)))
        for key in ("第0条", "更正为下午", "第4799条"):
            self.assertIn(key, out)

    def test_无效编号与机器人不能作证_时间来自群友(self):
        plan = draft([fact("最终没定。", 3), fact("最早提议。"), fact("机器人猜测。", 2), fact("无依据。", 8),
                      fact("假编号。", True), fact("字符串。", "1"), "不是要点"], todo=[fact("别发", 2), fact("别发", 99)])
        rows = [row("提议", 8), row("猜测", 10, me=True), row("没定", 21.5)]
        got = D.write(api(json.dumps(plan))[0], "G", DAY, rows)
        self.assertEqual(got["topics"][0], {"title": "文件复测", "state": "", "points": [
            {"time": "08:00", "text": "最早提议。"}, {"time": "21:30", "text": "最终没定。"}]})
        self.assertEqual(got["todo"], [])

    def test_名字价格联系方式脏话密码链接都不发(self):
        bad = ["样例丙说先不上", "进价 0.6 元", "要涨到三倍", "问了P3意见", "这破模型傻逼", "密码：DUMMY_TEXT",
               "看 https://example.invalid", "后台有漏洞", "联系我们 test@example.invalid", "wxid_x", "请加 @样例",
               "号码 130" + "0" * 8, "上游调整", "家庭住址", "自家服务故障", "原价１１元", "", None, 5]
        blocked = [fact(x) for x in bad]
        t = {"title": "文件复测", "points": blocked + [fact("好的那句")]}
        got = D.check({**PLAN, "headline": bad[0], "lead": bad[1], "topics": [t, {**t, "title": bad[4]},
                       {"title": "空的", "points": blocked}, "乱写"], "todo": blocked}, SOURCES, {"样例丙"})
        self.assertEqual(got, {"headline": "文件复测", "lead": "", "topics": [{"title": "文件复测", "state": "",
            "points": [{"time": "08:00", "text": "好的那句"}]}], "todo": []})

    def test_留完整句与最后改口_不凑数_无内容重试(self):
        points = [fact("太长" * 80), fact("第一句"), fact("第一句。"), fact("第二句"), fact("第三句"), fact("第四句"), fact("最后改口", 2)]
        plan = draft(points, headline="长" * 40, todo=[fact("约好复测")] * 4)
        plan["topics"] *= 2
        got = D.check(plan, SOURCES)
        self.assertEqual((got["headline"], len(got["topics"]), got["todo"]), ("文件复测", 1, ["约好复测"]))
        self.assertEqual([p["text"] for p in got["topics"][0]["points"]], ["第一句", "第二句", "第三句", "最后改口"])
        for bad in ({}, [], {"topics": None}, {"topics": [{"title": "只有题目"}]}, draft([fact("无依据", 30)])):
            self.assertRaises(ValueError, D.check, bad, SOURCES)

    def test_文字版保留过程_大稿每个话题都有结果_不超过发送上限(self):
        got = D.check(draft([fact("初议。"), fact("结论。", 2)]), SOURCES)
        self.assertEqual(D.words(DAY, got), "12月25日群总结：示例主题\n1. 文件复测（已定）\n08:00 初议。\n21:30 结论。\n待跟进\n· 明天复核示例。")
        plan = {"headline": "长" * 24, "topics": [{"title": str(i) + "题" * 19, "state": "待确认",
                "points": [fact(str(i) + str(j) + "测" * 70) for j in range(4)]} for i in range(10)],
                "todo": [fact(str(i) + "事" * 59) for i in range(6)]}
        got = D.check(plan, SOURCES)
        msg = D.words(DAY, got)
        self.assertEqual((len(got["topics"]), len(got["todo"])), (10, 6))
        self.assertLessEqual(len(msg), 1500)
        for t in plan["topics"]:
            self.assertIn(t["points"][-1]["text"], msg)
        for t in plan["todo"]:
            self.assertIn(t["text"], msg)


class Page(unittest.TestCase):
    def test_按聊天日期轮换_跨年同日重做和次周封面一致(self):
        from PIL import Image
        plan = D.check(PLAN, SOURCES)
        stats = D.count([row("a")])
        themes = ["whale", "panther", "eagle", "octopus", "dragon", "human", "alien"]
        covers = []
        for i, theme in enumerate(themes * 2):
            day = date(2026, 12, 29) + timedelta(days=i)
            with self.subTest(day=day):
                report = {**plan, "coverage": "范围 <示例>"} if i < 7 else plan
                html = D.page("G<b>", day, report, stats)
                self.assertTrue(html == D.page("G<b>", day, report, stats))
                self.assertIn(f'data-theme="{theme}"', html)
                self.assertIn(day.strftime("%Y.%m.%d"), html)
                self.assertIn("G&lt;b&gt;", html)
                self.assertEqual("范围 &lt;示例&gt;" in html, i < 7)
                self.assertEqual('class="coverage"' in html, i < 7)
                self.assertNotIn("data:image/", html)
                self.assertIn("--cover: radial-gradient(", html)
                covers.append(re.search(r'<body data-theme="([^"]+)"', html).group(1))
        self.assertEqual(len(set(covers)), 7)
        self.assertTrue(covers[:7] == covers[7:])

    def test_填得进去_写了代码也只当字(self):
        plan = D.check(PLAN, SOURCES)
        html = D.page("G<b>", DAY, {**plan, "headline": "<script>alert(1)</script>"}, D.count([row("a", 21)]))
        for want in ("G&lt;b&gt;", "&lt;script&gt;", "2026.12.25", "周五", "模型对比", "21:30", "推进中", "待跟进", "21–22 点", 'class="peak" style="height:100.0%"'):
            self.assertIn(want, html)
        self.assertNotIn("<script", html)
        self.assertEqual(html.count("<i"), 24)
        self.assertNotIn("待跟进", D.page("G", DAY, {**plan, "todo": []}, D.count([row("a")])))

    def test_裁图认的底色跟模板里是同一个(self):
        self.assertIn("html { background: #%02x%02x%02x; }" % D.OUTSIDE, D.TEMPLATE.read_text(encoding="utf-8"))

    def shoot(self, size, box):
        from PIL import Image

        def run(cmd, **k):
            im = Image.new("RGB", size, D.OUTSIDE)
            im.paste((255, 255, 255), box)
            im.save(next(c for c in cmd if c.startswith("--screenshot=")).split("=", 1)[1])
        with mock.patch.object(D.subprocess, "run", run), mock.patch.object(D, "browser", lambda: "edge"):
            return D.shoot("<html>")

    def test_裁掉多余的_截坏了就抛出来(self):
        from PIL import Image
        with Image.open(io.BytesIO(self.shoot((1080, 8000), (0, 0, 1080, 3000)))) as im:
            self.assertEqual((im.format, im.size), ("PNG", (1080, 3000)))
        for box in ((0, 0, 0, 0), (0, 0, 1080, 100), (0, 0, 1080, 8000)):      # 全空、只有一条、太长没截全
            self.assertRaises(RuntimeError, self.shoot, (1080, 8000), box)


class Fire(unittest.TestCase):
    def setUp(self):
        self.said, self.items, self.sleeps, self.logs, self.ok = [], [], [], [], True
        b = self.b = G.AgentMixin()
        b.agent_set = settings(("G", "别的群"), rows={"G": {"poster": True}})
        b.config = NS(group_switch=True, group=["G", "别的群"], prompt_dir="没有")
        yes = D.yesterday()
        self.rows = [row(f"第{n}句", n, yes) for n in range(12)]
        b.wx = NS(title=lambda g: g, history=lambda g, h: self.rows, SendMsg=lambda t, who: self.said.append((who, t)) or True)
        b._write = lambda who, t, where="", key="", at=None: self.said.append((who, at, t)) or True
        b._sent = bool
        b._send_to_group = lambda g, tool, item: self.items.append((g, tool, item)) or self.ok
        b._clean_reply_for_send, b._get_group_prompt = str, lambda g: ""
        b.agent = NS(answer=lambda *a: "文字总结")
        self.api = api(json.dumps(PLAN, ensure_ascii=False))[0]
        b._answer_api = lambda: self.api
        for p in (mock.patch.object(D, "shoot", lambda html: b"png"), mock.patch.object(G.time, "sleep", self.sleeps.append), mock.patch.object(G, "log", lambda *a: self.logs.append(a))):
            p.start()
            self.addCleanup(p.stop)

    def test_到点发图_不另外打字(self):
        self.b._fire_reminder(REMIND)
        self.assertEqual((self.items, self.said), ([("G", "send_picture", {"type": "image", "data": "cG5n"})], []))

    def test_只限名单上的群_别的提醒照旧(self):
        self.b._fire_reminder({**REMIND, "group": "别的群"})
        self.b._fire_reminder({**REMIND, "text": "查一下天气"})
        self.b._fire_reminder({**REMIND, "action": "say", "text": "开会"})
        at = (REMIND["by"], REMIND["by_name"])
        self.assertEqual((self.items, self.said), ([], [("别的群", at, "文字总结"), ("G", at, "文字总结"), ("G", at, "⏰ 提醒：开会")]))

    def test_图没做成_没发出去_都发文字版(self):
        self.ok = None
        self.b._fire_reminder(REMIND)
        self.api = api(json.dumps(PLAN, ensure_ascii=False))[0]
        with mock.patch.object(D, "shoot", mock.Mock(side_effect=OSError("没有浏览器"))):
            self.b._fire_reminder(REMIND)
        self.assertEqual((len(self.items), self.said), (1, [("G", D.words(D.yesterday(), D.check(PLAN, {2: self.rows[1]["time"]})))] * 2))

    def test_总结写坏了再来_三次都不成照实说(self):
        self.api = api("不会", json.dumps(PLAN, ensure_ascii=False))[0]
        self.b._fire_reminder(REMIND)
        self.assertEqual((len(self.items), self.sleeps, self.said), (1, [30], []))
        self.api = api("不会", "不会", "不会")[0]
        self.b._fire_reminder(REMIND)
        self.assertEqual((len(self.items), self.sleeps, len(self.said)), (1, [30, 30, 90], 1))
        self.assertIn("没做出来", self.said[0][1])

    def test_没说几句就不出(self):
        self.rows = self.rows[:9]
        self.b._fire_reminder(REMIND)
        self.assertEqual(self.items, [])
        self.assertIn("只说了 9 句", self.said[0][1])


if __name__ == "__main__":
    unittest.main()
