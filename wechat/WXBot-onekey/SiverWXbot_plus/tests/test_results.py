# -*- coding: utf-8 -*-
"""派出去的活干完了，结果真往群里发：长的分几条，断在半路过会儿接着发，发不完整也不转私聊。假的微信。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
os.chdir(ROOT)
import agent_core as A
import agent_glue as G
import agent_tasks as T
import table

LONG = "\n".join(f"第{i:04d}行，查过了" for i in range(300)) + "\n完了"
WHOLE = "Demo，" + LONG


class Results(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir, self.out, self.ats, self.fine = Path(d.name), [], [], lambda who, n: True
        b = self.b = G.AgentMixin()
        b.agent_set, b._private, b._friends = table.settings(), {"主角色": "DemoA", "乙号": "例乙"}, {}
        b._half, b._half_path = {}, str(self.dir / "half.json")
        b.config = NS(group=["G"], group_switch=True, split_long_text=lambda t, n: [t[i:i + n] for i in range(0, len(t), n)])
        b.reply_count_store = NS(was_send_success=bool, send_result_message=str)
        b.wx = NS(title=lambda g: g, is_friend=lambda w: True, send_private=self.send, send_at=self.send_at)
        b.tasks = G.group_route.Tasks(self.dir / "t.json", lambda: "", b.agent_set.can, lambda m: None, room=b._group_room)
        b.tasks.by = b._by
        p = mock.patch.object(G, "log")
        p.start()
        self.addCleanup(p.stop)

    def send(self, text, who):
        ok = self.fine(who, len(self.out))
        if ok:
            self.out.append((who, text))
        return ok

    def send_at(self, text, who, wxid, name):
        self.ats.append(wxid)
        return self.send(f"{name}，{text}", who)

    def done(self, by="hand", result=LONG, state="干完"):
        giver = self.b._by({'by': by, 'by_name': 'Demo', 'group': 'G'})
        A.write_json(self.b.tasks.path, [{"id": "j1", "by": by, "by_name": "Demo", "group": "G", "room": "G@chatroom", "giver": giver, "to": "Win小黑", "project": "示例项目甲", "task": "样例甲的库存", "state": state, "result": result, "owed": T.TELLS, "at": "2026-12-26T12:00:00"}])
        self.b._tell_finished()

    def said(self, who):
        return "".join(t for w, t in self.out if w == who)

    def test_长的分几条_断在半路接着发_不重发(self):
        self.fine = lambda who, n: n != 1
        self.done()
        self.assertEqual((len(self.out), self.b.tasks.jobs()[0]["owed"]), (1, T.TELLS - 1))
        self.fine = lambda who, n: True
        self.b._tell_finished()
        self.assertEqual((self.said("G"), self.said("DemoA"), self.b.tasks.jobs()[0]["owed"], self.b._half), (WHOLE, "", 0, {}))
        self.b._tell_finished()
        self.assertEqual((self.said("G"), self.ats), (WHOLE, ["hand"]))           # 只有头一条艾特

    def test_几回都断在半路_任何私聊都不补(self):
        for by, chat in (("hand", "DemoA"), ("boss", "DemoA"), ("user_b", "例乙")):
            self.out.clear()
            self.b._half = {}
            self.fine = lambda who, n: who != "G" or n < 1
            self.done(by)
            for _ in range(T.TELLS - 1):
                self.assertEqual(self.said(chat), "")
                self.b._tell_finished()
            self.assertEqual((self.said("G"), self.said(chat)), (WHOLE[:1505], ""))
            self.assertEqual((self.b.tasks.jobs()[0]["owed"], self.b._half), (0, {}))

    def test_记号去掉_密码抹掉_怎么接着干不说(self):
        self.done(result="## 结论\n**好了**，`**/*.py` 都看过\n| 账号 | 密码 |\n|---|---|\n| 示例账号 | DUMMY_VALUE |\n想接着干：Windows 的 WSL 里 cd /home")
        self.assertEqual(self.said("G"), "Demo，结论\n好了，`**/*.py` 都看过\n示例账号：密码（略）")

    def test_只发细账前面那截_没写的整份照发(self):
        for mark in ("细账：", "**细账：**", "## 细账:", "- 细账："):
            self.out.clear()
            self.done(result=f"样例报表可以查看了。\n发文件：/没有/表.xlsx\n{mark}\n改了 a.py，测试过了\n发文件：/没有/二.xlsx\n没写进来的：无")
            self.assertEqual(self.out[0], ("G", "Demo，样例报表可以查看了。"), mark)
            self.assertEqual(self.out[1][1].count("没发成"), 2)                        # 细账后面的文件也先取出来了
        for whole in ("看得到了。\n这份细账：没单起一行，不算",):
            self.out.clear()
            self.done(result=whole)
            self.assertEqual(self.out, [("G", "Demo，" + whole)])

    def test_没弄成的开头说一声(self):
        self.done(result="API Error: 529", state="没成")
        self.done(result="他叫停了，改过的都留着。", state="没成")
        self.done(result="")
        self.assertEqual([t for _, t in self.out], ["Demo，样例甲的库存，没弄成。\nAPI Error: 529", "Demo，样例甲的库存，没弄成。\n叫停了，改过的都留着。", "Demo，样例甲的库存，弄完了。"])

    def test_不漏交件标记_任务号_路径和细账(self):
        code = 'abcd12-' + 'a' * 32
        self.done(result=f'Mac交件：{code}\n好了。\n交件码：{code}\n/home/demoa/秘密.pdf\n细账：核对过')
        self.assertEqual(self.out, [('G', 'Demo，好了。')])
        self.out.clear()
        self.done(result='细账：\n不公开')
        self.assertNotIn('不公开', str(self.out))

    def test_写明了谁派的才带钥匙(self):
        seen = []

        class Web:
            trust_env = True
            __enter__, __exit__ = lambda s: s, lambda s, *a: None

            def post(self, url, json, headers, timeout):
                seen.append(headers.get("Authorization"))
                return NS(json=lambda: {"ok": {"state": "没接"}})
        self.b.tasks.key = lambda: "钥匙"
        with mock.patch.object(T.requests, "Session", Web):
            self.b.tasks._call("give", project="a")
            self.b.tasks._call("give", project="a", by={"who": "乙号"})
        self.assertEqual(seen, [None, "Bearer 钥匙"])


if __name__ == "__main__":
    unittest.main()
