# -*- coding: utf-8 -*-
"""离线测试 上线.py。在项目最上层跑 python3 test_golive.py，用系统的 python3，几秒钟。

停、起、登录、自检、微信、面板全是假的，文件在临时目录里，不碰真的机器人。
归档仅保留离线部分。
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("golive", HERE / "上线.py")
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)

OLD = {"SiverWXbot_plus/wxbot_core.py": "旧", "SiverWXbot_plus/agent_glue.py": "旧胶水", "SiverWXbot_plus/config_apply.py": "名字像配置的代码", "SiverWXbot_plus/tests/test_a.py": "旧测试", "start_panel.ps1": "起",
       "SiverWXbot_plus/templates/login.html": "页", "python_portable/Lib/site-packages/wechatauto/rhythm.py": "限速"}
OLD.update({name: "只群" for name in L.GROUP_FILES})
AGENT = {"enabled": True, "people": {"boss": {"who": "主角色", "name": "DemoA", "can": ["全部"]}, "user_b": {"who": "乙号", "name": "例乙", "can": ["全部"]}, "demo": {"name": "Demo", "can": ["assign"]}},
         "rooms": {"1@chatroom": {"name": "甲群"}, "2@chatroom": {"name": "乙群"}}, "brain": {"enabled": True}}
CONFIG = {"group_switch": True, "api_configs": [{"url": "https://x/v1"}]}
DATA = {"SiverWXbot_plus/config/agent_tasks.json": "[1]", "SiverWXbot_plus/config/admin.json": "{}", "SiverWXbot_plus/memory/wx/甲群.json": "聊天", "群里记得的/甲群.md": "人和事",
        "SiverWXbot_plus/panel_logs/log_261225.txt": "日志", "SiverWXbot_plus/config/character.txt": "直"}
CHANGE = "改配置-加丙群.py"


class Fake:
    """假的 Windows、微信、面板。时间也是假的，睡觉就是把表往前拨。"""

    def __init__(self, root):
        self.root, self.clock, self.did, self.running, self.entries, self.n = Path(root), time.time(), [], True, [], 100
        self.locked, self.logged, self.space, self.word, self.bad_tests, self.helped = False, True, 10 ** 12, ("admin", "x"), 0, True
        self.dead, self.skip, self.errors, self.panel, self.stops, self.half, self.on_tests, self.on_wait = (), (), (), True, True, False, None, None
        self.starts, self.stopped_by, self.beat, self.hidden, self.asks, self.unread = 0, None, 1, False, "", []

    def now(self):
        return self.clock

    def sleep(self, s):
        self.clock += s
        if self.on_wait:
            self.on_wait(self)

    def log(self, message, level="INFO"):
        self.n += 1
        self.entries.append({"id": self.n, "time": f"{datetime.fromtimestamp(self.clock):%Y-%m-%d %H:%M:%S}", "level": level, "message": message})

    def core(self):
        return (self.root / "SiverWXbot_plus/wxbot_core.py").read_text(encoding="utf-8")

    def free(self):
        return self.space

    def screen(self):
        return {"locked": self.locked, "login": None if self.hidden and self.logged else self.logged}

    def show(self):
        self.did.append("叫窗口")
        self.hidden = False

    def login_word(self):
        return self.word

    def asking(self):
        return self.asks

    def rights(self):
        return self.unread[:]

    def tests(self, seconds):
        self.did.append("测试")
        if self.on_tests:
            self.on_tests()
        return [(f"t{n}", n >= self.bad_tests, "输出") for n in range(3)]

    def config(self, script, write, seconds=30):
        if not write:
            return True, "试跑"
        self.did.append("改配置")
        path = self.root / L.CONF / "agent.json"
        d = json.loads(path.read_text(encoding="utf-8"))
        d["rooms"]["3@chatroom"] = {"name": "丙群"}
        path.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        return not self.half, "改了一半" if self.half else "写好了"

    def up(self):
        return self.running is not None

    def login(self):
        return True

    def status(self):
        return {"bot_state": "running" if self.running else "stopped", "callback_is_die": False, "stopped_by": self.stopped_by, "beat": self.beat}

    def logs(self, after=0):
        return [e for e in self.entries if e["id"] > after][-50 if not after else 0:]

    def helper(self):
        return self.helped

    def stop(self, seconds):
        self.did.append("停")
        if self.stops:
            self.running, self.entries, self.n = None, [], 0
        return self.stops

    def start(self):
        self.did.append("起")
        self.starts += 1
        self.running, self.entries, self.n = (False if self.panel else None), [], 0
        self.log("持久CA证书包已安装")

    def begin(self):
        """点了启动：盘上是哪版，就按那版的样子起。"""
        self.log("[手动启动] 启动命令已接收（手动启动），机器人正在初始化")
        self.clock += 90
        if self.core() in self.dead or self.hidden:
            return self.log("x\n 初始化微信监听器失败，请检查微信", "ERROR")
        self.running, self.stopped_by, self.beat = True, None, 1
        lost = self.skip if self.core() == "新" else ()
        for m in (f"添加群组 {r['name']} 监听完成" for r in json.loads((self.root / L.CONF / "agent.json").read_text(encoding="utf-8"))["rooms"].values() if r["name"] not in lost):
            self.log(m)
        for e in self.errors if self.core() == "新" else ():
            self.log(e, "ERROR")
        self.log("siver_wxbot初始化完成，开始监听消息(作者:https://www.siver.top)")


class Tmp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "项目"
        self.result = Path(tmp.name) / "结果.json"
        self.flag = Path(tmp.name) / "个人微信停用"
        patch = mock.patch.object(L, "PERSONAL_STOP", self.flag)
        patch.start()
        self.addCleanup(patch.stop)
        p = mock.patch.object(L, "say", lambda text: None)
        p.start()
        self.addCleanup(p.stop)
        for f, text in {**OLD, **DATA, f"{L.CONF}/agent.json": json.dumps(AGENT, ensure_ascii=False), f"{L.CONF}/config.json": json.dumps(CONFIG, ensure_ascii=False),
                        f"{L.CONF}/prompt/场合-通用.md": "旧场合"}.items():
            self.put(f, text)
        self.m = Fake(self.root)
        good = self.live().snapshot("第一份")
        L.write_json(self.root / "_备份/好的那版.json", {"dir": good.name})
        self.old = self.managed()
        # 往后都是“写好了还没上”的
        self.put("SiverWXbot_plus/wxbot_core.py", "新")
        self.put("SiverWXbot_plus/send_turn.py", "新加的")
        self.put(f"{L.CONF}/prompt/场合-丙群.md", "新加的场合")
        self.put(CHANGE, "脚本")
        L.write_json(self.root / "待上线.json", [{"id": "a", "what": ["群里的小黑换成 Claude"], "config": CHANGE}, {"id": "b", "what": "多接一个群", "config": CHANGE}])
        self.data = self.others()

    def put(self, name, text, ago=3600):
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        os.utime(p, (time.time() - ago,) * 2)

    def live(self):
        return L.Live(self.root, self.m)

    def managed(self):
        live = self.live()
        return live.hashes([*live.code(), *live.configs()])

    def others(self):
        return {f: L.sha(self.root / f) for f in DATA}

    def look(self):
        return self.live().look()

    def go(self, version=None):
        version = version or self.look()["version"]
        self.m.did.clear()
        got = self.live().go(version, self.result)
        self.assertEqual(json.loads(self.result.read_text(encoding="utf-8")), got)
        self.assertFalse(list(self.result.parent.glob("*.tmp")))
        self.assertEqual(self.others(), self.data)          # 不管成没成，数据都没动过
        return got


class PersonalStop(Tmp):
    def test_不问面板不查微信不拉起也不上线(self):
        version = self.look()["version"]
        self.flag.touch()
        old = self.managed()
        for self.m.running in (True, False, None):
            live = self.live()
            live.m = mock.Mock(spec=[])  # 碰机器任何方法都算错，包括查登录、读面板密码
            self.assertTrue(live.glance()["disabled"])
            self.assertFalse(live.look()["ok"])
            self.assertEqual(live.wake(), {"ok": True, "did": False, "say": L.STOPPED})
            self.assertEqual(live.go(version, self.result), {"ok": False, "say": L.STOPPED})
            self.assertFalse(json.loads(self.result.read_text())["ok"])
            self.assertEqual(live.m.mock_calls, [])
        self.assertEqual(self.managed(), old)
        self.assertEqual(self.flag.read_bytes(), b"")

    def test_不能把旧私聊版拉起或回退_也不挪共用模块(self):
        live = self.live()
        folder, sheet, _ = live.good()
        del sheet['files'][f'{L.BOT}/group_route.py']
        L.write_json(folder / '清单.json', sheet)
        self.m.running = None
        self.assertEqual(live.wake(), {'ok': False, 'did': False, 'say': L.NOT_GROUP})
        self.assertEqual(self.m.did, [])
        self.m.dead = ('新',)
        self.assertIn(L.NOT_GROUP, self.go()['say'])
        self.assertEqual(self.m.starts, 1)
        self.assertIsNone(self.m.running)
        self.assertTrue(all((self.root / name).exists() for name in L.GROUP_FILES))

    def test_等空闲时停用不再停起(self):
        version = self.look()["version"]
        self.m.on_wait = lambda m: self.flag.touch()
        self.assertEqual(self.go(version), {"ok": False, "say": L.STOPPED})
        self.assertEqual(self.m.did, ["测试"])  # 等空闲之前已跑过离线检查

    def test_拉起不放回旧代码也不动挂起的备份(self):
        self.flag.touch()
        self.put("_备份/挪开的.json", "不是有效备份")
        self.assertFalse(self.live().wake()["did"])
        self.assertTrue(self.live().aside.exists())


class Look(Tmp):
    def no(self, *words):
        got = self.look()
        self.assertFalse(got["ok"], got)
        for w in words:
            self.assertIn(w, got["why"])
        self.assertNotIn("what", got)
        self.assertEqual([d for d in self.m.did if d != "测试"], [])
        return got["why"]

    def test_能上(self):
        got = self.look()
        self.assertEqual((got["ok"], got["what"]), (True, ["群里的小黑换成 Claude", "多接一个群"]))
        self.assertRegex(got["version"], r"^v[0-9a-f]{20}$")
        self.assertEqual(self.m.did, ["测试"])

    def test_测试没过(self):
        self.m.bad_tests = 1
        self.no("测试没全过", "3 份里 1 份")

    def test_有人的权限读不出来_停都不停(self):
        L.write_json(self.root / "待上线.json", [{"id": "a", "what": "不用改配置的"}])
        self.m.unread = ["示例丙", "乙号"]
        self.no("示例丙、乙号的权限读不出来")

    def test_刚有人改过(self):
        self.put("SiverWXbot_plus/agent_glue.py", "又改", ago=70)
        self.assertNotIn("测试", self.no("1 分钟前还有人在改代码"))
        self.assertEqual(self.m.did, [])            # 这种不用白跑一遍测试

    def test_停手满两分钟就能上(self):
        self.put("SiverWXbot_plus/agent_glue.py", "又改", ago=130)
        self.assertTrue(self.look()["ok"])

    def test_改配置的脚本刚改过也算(self):
        self.put(CHANGE, "又改", ago=5)
        self.no("0 分钟前还有人在改代码")

    def test_锁屏_没登录(self):
        self.m.locked = True
        self.no("锁着屏")
        self.m.locked, self.m.logged = False, False
        self.no("微信没登录")

    def test_看不到微信窗口_就看机器人是不是在跑(self):
        self.m.logged = None
        self.assertTrue(self.look()["ok"])
        self.m.running = False
        self.no("看不到微信的窗口")

    def test_几样一起不对就一起说(self):
        self.m.locked, self.m.space, self.m.word = True, 1000, None
        self.no("锁着屏", "硬盘", "密码")

    def test_没东西要上(self):
        L.write_json(self.root / "待上线.json", [])
        self.no("清单里没写")
        good, sheet, _ = self.live().good()
        self.live().restore(good, sheet, self.root / "_备份/挪开的")
        self.no("没有要上的东西")

    def test_没有能退回去的旧版_或者那份坏了(self):
        f = self.root / "_备份/第一份/文件/SiverWXbot_plus/wxbot_core.py"
        f.write_text("被人改了", encoding="utf-8")
        self.no("没存着能退回去的旧版")

    def test_看的时候有人改(self):
        self.m.on_tests = lambda: self.put("SiverWXbot_plus/agent_glue.py", "又改")
        self.no("又有人改了")

    def test_给用户看的不带地址文件名_最多二十条(self):
        L.write_json(self.root / "待上线.json", [{"id": "a", "what": ["连 10.1.2.3:80 的 agent.json 改了，钥匙 " + "sk-" + "x" * 12] + [f"第 {n} 条" for n in range(30)]}])
        what = self.look()["what"]
        self.assertEqual((what[0], len(what), what[-1]), ("连 （略） 的 （略） 改了，钥匙 （略）", 20, "还有 12 条小改动"))

    def test_数据变了版本不变_代码配置清单变了就变(self):
        first = self.live().version()
        for f in DATA:
            self.put(f, "变了")
        self.assertEqual(self.live().version(), first)
        for f in ("SiverWXbot_plus/wxbot_core.py", "python_portable/Lib/site-packages/wechatauto/rhythm.py", f"{L.CONF}/agent.json", f"{L.CONF}/prompt/场合-通用.md", CHANGE, "待上线.json", "start_panel.ps1"):
            now = self.live().version()
            self.put(f, "变" + f)
            if f == "待上线.json":
                L.write_json(self.root / f, [{"id": "a", "what": "换了", "config": CHANGE}])
            self.assertNotEqual(self.live().version(), now, f)


class Go(Tmp):
    def rolled_back(self, got, why):
        self.assertFalse(got["ok"])
        self.assertIn(why, got["say"])
        self.assertEqual(self.managed(), self.old)          # 逐个文件跟好的那版一样，新加的也不在了
        self.assertTrue(self.m.running)
        kept = next((self.root / "_备份").glob("*-上之前")) / "文件/SiverWXbot_plus"
        self.assertEqual(((kept / "wxbot_core.py").read_text(encoding="utf-8"), (kept / "send_turn.py").read_text(encoding="utf-8")), ("新", "新加的"))
        self.assertEqual(len(json.loads((self.root / "待上线.json").read_text(encoding="utf-8"))), 2)
        self.assertIn("上回没上成", self.look()["why"])      # 旧版在盘上，别又拿它当新的上

    def test_不再要求接私聊_意外接了不算成功(self):
        log, self.m.log = self.m.log, lambda t, *a: (log("添加主角色的私聊 DemoA 监听完成") if "siver_wxbot初始化完成" in t else None, log(t, *a))[-1]
        self.assertIn("发现群以外的监听", self.go()["say"])

    def test_上成了(self):
        got = self.go()
        self.assertEqual(got, {"ok": True, "say": "上好了，新版在跑，3 个群接上了：甲群、乙群、丙群。"})
        self.assertEqual(self.m.did, ["测试", "停", "改配置", "起"])      # 两件活写了同一个脚本，只跑一遍
        self.assertEqual(json.loads((self.root / "待上线.json").read_text(encoding="utf-8")), [])
        done = [p for p in (self.root / "上线记录").glob("2*.json")]
        self.assertEqual(len(json.loads(done[0].read_text(encoding="utf-8"))["items"]), 2)
        self.assertEqual(self.live().good()[1]["files"], self.managed())      # 这一份成了新的“好的那版”
        self.assertIn("没有要上的东西", self.look()["why"])

    def test_刚看过的不用再测一遍(self):
        version = self.look()["version"]
        L.write_json(self.root / "上线记录/看过.json", {"version": version})
        self.go(version)
        self.assertEqual(self.m.did[0], "停")

    def test_看完又变了就不上_机器人没停(self):
        version = self.look()["version"]
        self.put("SiverWXbot_plus/agent_glue.py", "又改了")
        got = self.go(version)
        self.assertEqual((got["ok"], self.m.did, self.m.running), (False, [], True))
        self.assertIn("看过以后又改了，再看一遍", got["say"])

    def test_等着停的时候又变了_也不上(self):
        self.m.log("群组 甲群 消息：小黑 画只猫")
        self.m.on_wait = lambda m: self.put("SiverWXbot_plus/agent_glue.py", "又改了")
        got = self.go()
        self.assertEqual((got["ok"], self.m.did, self.m.running), (False, ["测试"], True))

    def test_有活停着等人点头_等回完再上(self):
        version, self.m.asks = self.look()["version"], "群里有件活停着等派活的人点头"
        got = self.live().go(version, self.result)
        self.assertEqual((got["ok"], "等派活的人点头，等回完再上" in got["say"], "停" in self.m.did), (False, True, False))
        self.m.asks = ""
        self.assertTrue(self.live().go(version, self.result)["ok"])

    def test_临上锁了屏就不上(self):
        version = self.look()["version"]
        self.m.locked = True
        got = self.go(version)
        self.assertEqual((got["ok"], self.m.did), (False, []))
        self.assertIn("锁着屏", got["say"])

    def test_新版起不来就退回(self):
        self.m.dead = ("新",)
        got = self.go()
        self.assertEqual(self.m.did, ["测试", "停", "改配置", "起", "停", "起"])
        self.assertIn("现在能用，2 个群接上了：甲群、乙群", got["say"])
        self.rolled_back(got, "接不上微信")

    def test_退回以后单改了配置_还是不能上(self):
        self.m.dead = ("新",)
        self.assertNotIn("后来单独改过", self.go()["say"])      # 这次上线自己加的场合文件，不算他单独改过的
        self.put(f"{L.CONF}/agent.json", json.dumps({**AGENT, "hush": ["甲群"]}, ensure_ascii=False))
        self.assertIn("上回没上成", self.look()["why"])
        self.put("SiverWXbot_plus/wxbot_core.py", "新")          # 修好放回来了
        self.assertTrue(self.look()["ok"])

    def test_单独改过的配置也退了_要说一声(self):
        self.put(f"{L.CONF}/agent.json", json.dumps({**AGENT, "hush": ["甲群"]}, ensure_ascii=False))
        self.m.dead = ("新",)
        got = self.go()
        self.assertIn("后来单独改过的几处要再改一遍", got["say"])
        self.rolled_back(got, "接不上微信")
        kept = next((self.root / "_备份").glob("*-上之前")) / "文件" / L.CONF / "agent.json"
        self.assertIn("hush", kept.read_text(encoding="utf-8"))

    def test_窗口收进托盘_点启动之前先叫出来(self):
        stop = self.m.stop
        self.m.stop = lambda s: (setattr(self.m, "hidden", True), stop(s))[1]
        self.assertTrue(self.go()["ok"])
        self.assertEqual(self.m.did, ["测试", "停", "改配置", "起", "叫窗口"])

    def test_有人的权限读不出来_新版不起(self):
        self.m.unread = ["乙号"]
        got = self.go()
        self.assertEqual(self.m.did, ["测试", "停", "改配置", "停", "起"])          # 起的那回是退回去的旧版
        self.rolled_back(got, "乙号的权限读不出来")

    def test_少接一个群就退回(self):
        self.m.skip = ("乙群",)
        self.rolled_back(self.go(), "少接了乙群")

    def test_日志里有报错就退回(self):
        self.m.errors = ("「丙群」：出错，[KeyError]",)
        self.rolled_back(self.go(), "1 条报错")

    def test_改配置跑到一半出错就退回(self):
        self.m.half = True
        self.rolled_back(self.go(), "改配置那一步出错")

    def test_上着的时候有人改代码就退回(self):
        start = self.m.start
        self.m.start = lambda: (start(), self.m.starts == 1 and self.put("SiverWXbot_plus/agent_glue.py", "又改了"))
        got = self.go()
        self.assertIn("又有人改了代码", got["say"])
        self.assertEqual(self.managed(), self.old)

    def test_退回去也起不来_说清楚要人去看(self):
        self.m.dead = ("新", "旧")
        got = self.go()
        self.assertFalse(got["ok"])
        self.assertIn("机器人现在用不了，要人去 Windows 上看", got["say"])
        self.assertEqual(self.managed(), self.old)

    def test_面板起不来(self):
        self.m.panel = False
        self.assertIn("要人去 Windows 上看", self.go()["say"])

    def test_旧版停不下来_什么都不改(self):
        before, self.m.stops = self.managed(), False
        got = self.go()
        self.assertFalse(got["ok"])
        self.assertIn("让它接着跑了", got["say"])
        self.assertEqual(self.managed(), before)
        self.assertNotIn("改配置", self.m.did)

    def test_哪一步冒出没想到的错都写结果(self):
        for step in ("stop", "config", "start", "begin", "logs", "up"):
            with self.subTest(step):
                shutil.rmtree(self.root.parent)
                self.setUp()
                version, real = self.look()["version"], getattr(self.m, step)
                left = [1 if step != "config" else 2]

                def boom(*a, **k):
                    left[0] -= 1
                    if left[0] == 0:
                        raise RuntimeError("没想到")
                    return real(*a, **k)
                setattr(self.m, step, boom)
                got = self.go(version)
                self.assertFalse(got["ok"])
                self.assertTrue(self.m.running)              # 要么没动，要么退回来在跑

    def test_小助手连不上不算上好(self):
        self.m.helped = False
        self.assertIn("小助手连不上", self.go()["say"])

    def test_整个过程在十二分钟里(self):
        self.m.dead = ("新", "旧")
        self.m.log("群组 甲群 消息：小黑 在吗")
        start, begin = self.m.clock, self.m.begin
        self.m.begin = lambda: setattr(self.m, "running", True)      # 起了可一直没接好，等到头
        self.m.start = lambda real=self.m.start: (self.m.sleep(20), real())
        self.go()
        self.assertLess(self.m.clock - start, 720)

    def test_上的时候有人往清单里加了一条_留着下回(self):
        def add(m):
            items = json.loads((self.root / "待上线.json").read_text(encoding="utf-8"))
            if m.starts and len(items) == 2:
                L.write_json(self.root / "待上线.json", [*items, {"id": "c", "what": "下回的"}])
        self.m.on_wait = add
        self.assertTrue(self.go()["ok"])
        self.assertEqual([i["id"] for i in json.loads((self.root / "待上线.json").read_text(encoding="utf-8"))], ["c"])


class One(Tmp):
    def test_同时跑两个_第二个直接说已经在上(self):
        version = self.look()["version"]
        gate, first = threading.Event(), {}
        stop = self.m.stop
        self.m.stop = lambda s: (inside.set(), gate.wait(10), stop(s))[2]
        inside = threading.Event()
        t = threading.Thread(target=lambda: first.update(self.live().go(version, self.result)))
        t.start()
        self.assertTrue(inside.wait(20))
        other = self.result.with_name("另一个.json")
        for where in (other, self.result):
            self.assertIn("已经在上", self.live().go(version, where)["say"])
        self.assertIn("已经在上", json.loads(other.read_text(encoding="utf-8"))["say"])
        self.assertFalse(self.result.exists())               # 别替头一个写结果
        self.assertIn("已经在上", self.look()["why"])
        gate.set()
        t.join(20)
        self.assertTrue(first["ok"])
        self.assertTrue(json.loads(self.result.read_text(encoding="utf-8"))["ok"])


class Wake(Tmp):
    """--查、--拉起。盘上一直是“写好了还没上”的新代码，起来的得是好的那版。"""

    def setUp(self):
        super().setUp()
        self.mine = self.managed()
        begin = self.m.begin
        self.m.begin = lambda: (setattr(self, "ran", self.m.core()), begin())[1]

    def wake(self, ok, did, *words, after=None):
        start = self.m.clock
        got = self.live().wake()
        self.assertEqual((got["ok"], got["did"]), (ok, did), got)
        for w in words:
            self.assertIn(w, got["say"])
        self.assertLess(self.m.clock - start, 420)
        self.assertEqual((self.managed(), self.others()), (after or self.mine, self.data))      # 盘上的一个字没变
        self.assertFalse((self.root / "_备份/挪开的.json").exists())
        self.assertFalse(list(self.root.rglob("*.tmp")))
        return got["say"]

    def still(self, ok, *words):
        self.wake(ok, False, *words)
        self.assertEqual(self.m.did, [])

    def test_查(self):
        self.assertEqual(self.live().glance(), {"login": True, "locked": False, "up": True})
        self.m.logged, self.m.locked, self.m.running = None, True, None
        self.assertEqual(self.live().glance(), {"login": None, "locked": True, "up": False})
        self.m.screen = self.m.status = mock.Mock(side_effect=RuntimeError("看不了"))
        self.m.running = True
        self.assertEqual(self.live().glance(), {"login": None, "locked": False, "up": False})
        self.assertEqual((self.m.did, self.managed()), ([], self.mine))

    def test_查的时候在不在跑按面板说的(self):
        for state, up in (({"bot_state": "running"}, True), ({"bot_state": "running", "beat": 200}, True), ({"bot_state": "running", "beat": 301}, False),
                          ({"bot_state": "running", "callback_is_die": True}, False), ({"bot_state": "starting"}, False), ({}, False)):
            self.m.status = lambda state=state: state
            self.assertEqual(self.live().glance()["up"], up, state)

    def test_好好在跑_不动(self):
        self.still(True, "好好在跑")

    def test_正在上线_正在拉_不动(self):
        for note, word in (({"result": "x"}, "正在上线"), ({"waking": True}, "已经在拉了")):
            (self.root / "上线记录").mkdir(exist_ok=True)
            with open(self.root / "上线记录/正在上.lock", "a+") as f:
                self.assertTrue(self.live().hold(f, **note))
                self.m.running = None
                self.still(True, word)
                if note.get("waking"):
                    self.assertIn("正在拉起来", self.look()["why"])
                    self.assertIn("正在拉起来", self.live().go("v", self.result)["say"])

    def test_他自己点了停止的不动_掉登录自己停的不算(self):
        self.m.running, self.m.stopped_by = False, "面板停止"
        self.still(True, "你在面板上点的停止")
        self.m.stopped_by = "定时停止"
        self.still(True, "定时停止")
        self.m.stopped_by, self.m.logged = None, False
        self.still(False, "要扫码")
        self.m.logged = True                    # 扫上了
        self.wake(True, True, "已经拉起来")

    def test_上线脚本停的不算他点的(self):
        self.m.running, self.m.stopped_by = False, "上线脚本"
        self.wake(True, True)

    def test_掉登录_锁屏_不动(self):
        for running in (None, True):
            self.m.running, self.m.logged, self.m.locked = running, False, False
            self.still(False, "掉登录", "扫码")
            self.m.logged, self.m.locked = True, True
            self.still(False, "锁着屏")

    def test_真死了_起的是好的那版_改到一半的原样放回(self):
        when = {f: (self.root / f).stat().st_mtime for f in self.mine}
        (self.root / "SiverWXbot_plus/tests/test_a.py").unlink()      # 人家删掉的
        del self.mine["SiverWXbot_plus/tests/test_a.py"]
        self.m.running = None
        say = self.wake(True, True, "已经拉起来", "2 个群接上了：甲群、乙群", "改到一半的代码没带起来，已经原样放回去了。")
        self.assertNotIn("又有人改过", say)
        self.assertEqual((self.ran, self.m.did), ("旧", ["停", "起"]))
        self.assertEqual({f: (self.root / f).stat().st_mtime for f in self.mine}, {f: when[f] for f in self.mine})
        self.assertIn("群里的小黑换成 Claude", self.look()["what"])      # 写好的那版还能照常上

    def test_盘上就是好的那版_不用挪(self):
        good, sheet, _ = self.live().good()
        self.live().restore(good, sheet, self.root / "_备份/别处")
        self.m.running, had = None, len(list((self.root / "_备份").iterdir()))
        self.assertNotIn("改到一半", self.wake(True, True, after=self.old))
        self.assertEqual((self.ran, len(list((self.root / "_备份").iterdir()))), ("旧", had))

    def test_配置不动(self):
        self.put(f"{L.CONF}/agent.json", json.dumps({**AGENT, "hush": ["甲群"]}, ensure_ascii=False))
        self.mine, self.m.running = self.managed(), None
        start = self.m.start
        self.m.start = lambda: (self.assertIn("hush", (self.root / L.CONF / "agent.json").read_text(encoding="utf-8")), start())
        self.wake(True, True)

    def test_卡死的也算死(self):
        self.m.beat = 400
        self.wake(True, True)
        self.assertEqual(self.m.did, ["停", "起"])

    def test_正在启动的等它起来(self):
        real, left = self.m.status, [3]

        def status():
            left[0] -= 1
            return {"bot_state": "starting"} if left[0] > 0 else real()
        self.m.status = status
        self.still(True, "好好在跑")

    def test_一次没问到_不当成死了(self):
        real, left = self.m.up, [2]
        self.m.up = lambda: (left.__setitem__(0, left[0] - 1), left[0] < 0 and real())[1]
        self.still(True, "好好在跑")

    def test_窗口收进托盘的先叫出来(self):
        self.m.hidden = True
        self.still(True, "好好在跑")            # 在跑就别去碰他的窗口
        self.m.running = None
        self.wake(True, True)
        self.assertEqual(self.m.did, ["叫窗口", "停", "起"])

    def test_叫出来一看是掉登录了(self):
        self.m.hidden, self.m.running = True, None
        self.m.logged = None
        self.m.show = lambda: setattr(self.m, "logged", False)
        self.still(False, "要扫码")

    def test_起不来_说卡在哪_改到一半的照样放回(self):
        for how, word in ((dict(dead=("旧",)), "接不上微信"), (dict(panel=False), "面板没起来"), (dict(stops=False), "旧进程关不掉"), (dict(word=None), "密码对不上")):
            with self.subTest(word):
                self.m.running = None
                was = {k: getattr(self.m, k) for k in how}
                self.m.__dict__.update(how)
                self.wake(False, False, word)
                self.m.__dict__.update(was)
        self.m.running, self.m.begin = None, lambda: None          # 点了启动没动静
        self.wake(False, False, "没拉起来", "还没接好")

    def test_样样都慢_也在七分钟里(self):
        self.m.running, stop, start, screen = None, self.m.stop, self.m.start, self.m.screen
        self.m.stop = lambda s: (self.m.sleep(60), stop(s))[1]
        self.m.start = lambda: (self.m.sleep(28), start(), setattr(self.m, "up", lambda at=self.m.clock + 55: self.m.clock > at))
        self.m.screen = lambda: (self.m.sleep(15), screen())[1]
        self.m.begin = lambda: None
        self.wake(False, False, "还没接好")          # 里面核对了时间

    def test_没存着好的那版_不敢起(self):
        self.m.running = None
        self.put("_备份/第一份/文件/SiverWXbot_plus/wxbot_core.py", "被人改了")
        self.still(False, "没存着好的那版")

    def test_哪一步冒出没想到的错都有话_文件都放回(self):
        for step in ("stop", "start", "begin", "logs"):
            with self.subTest(step):
                self.m.running, real = None, getattr(self.m, step)
                setattr(self.m, step, mock.Mock(side_effect=RuntimeError("没想到")))
                self.wake(False, False, "没拉起来", "RuntimeError")
                setattr(self.m, step, real)

    def test_这几分钟里又有人改过的_两份都在(self):
        self.m.running, begin = None, self.m.begin
        self.m.begin = lambda: (self.put("SiverWXbot_plus/wxbot_core.py", "又改的"), self.put("SiverWXbot_plus/agent_glue.py", "没挪过的，新改的"), self.put("SiverWXbot_plus/刚加的.py", "刚加的"), begin())
        after = {**self.mine, "SiverWXbot_plus/agent_glue.py": None, "SiverWXbot_plus/刚加的.py": None}
        got = self.live().wake()
        self.assertIn("1 个文件这几分钟里又有人改过", got["say"])
        now = self.managed()
        self.assertEqual({f: h for f, h in now.items() if after[f]}, {f: h for f, h in after.items() if h})
        read = lambda f: (self.root / f).read_text(encoding="utf-8")
        self.assertEqual((read("SiverWXbot_plus/wxbot_core.py"), read("SiverWXbot_plus/agent_glue.py"), read("SiverWXbot_plus/刚加的.py")), ("新", "没挪过的，新改的", "刚加的"))
        self.assertEqual([p.read_text(encoding="utf-8") for p in (self.root / "_备份").glob("*-拉起之前/又改的/SiverWXbot_plus/*")], ["又改的"])

    def test_半路断了电_下回先放回去(self):
        live, self.m.running = self.live(), None
        with mock.patch.object(L.Live, "give_back", lambda self: ""):
            self.assertTrue(live.wake()["ok"])
        self.assertEqual(self.m.core(), "旧")               # 改到一半的还在备份里
        self.assertIn("还没放回去", self.look()["why"])
        self.m.did.clear()
        self.still(True, "好好在跑")                        # 里面核对了盘上跟原来一样


class Idle(Tmp):
    def waited(self, wechat=False):
        start = self.m.clock
        self.live().idle(wechat)
        return self.m.clock - start

    def later(self, seconds, *messages):
        at, todo = self.m.clock + seconds, list(messages)

        def wait(m):
            while todo and m.clock >= at:
                m.log(todo.pop(0))
        self.m.on_wait = wait

    def test_手上没事就停(self):
        self.assertLess(self.waited(), 5)

    def test_等话和图都发出去(self):
        self.m.log("群组 甲群 消息：小黑 画只猫")
        self.later(40, "小黑在「甲群」答完 张：三：send_picture×1，13.2 秒，Claude 答的", "2026/12/25 22:22:33 类型：text 属性：self 窗口：甲群 发送人：小黑 - 消息：在画", "「甲群」：图发出去 1 样，24.8 秒")
        self.assertTrue(40 <= self.waited() < 48)

    def test_一直弄不完最多九十秒(self):
        self.m.log("小黑在「甲群」答完 张三：send_picture×1，13.2 秒")
        self.assertTrue(88 <= self.waited() <= 96)

    def test_几分钟前没弄成的不等(self):
        self.m.log("群组 甲群 消息：小黑 在吗")
        self.m.clock += 400
        self.assertLess(self.waited(), 5)

    def test_官方私聊不等个人号回话(self):
        self.assertLess(self.waited(True), 5)

    def test_机器人没在跑就不等(self):
        self.m.running = None
        self.assertEqual(self.waited(True), 0)

    def job(self, ago=3600):
        self.put(f"{L.CONF}/agent_tasks.json", json.dumps([{"id": "a1", "state": "干完", "result": "好了\n发文件：/甲.xlsx\n发文件：/乙.zip"}, {"id": "b2", "state": "干完", "result": "查完了"}], ensure_ascii=False), ago)

    def test_结果说完了_等文件都发出去(self):
        self.job()
        self.m.log("派活 a1：干完，结果发到「甲群」，1 段发出去 1 段")
        self.later(50, "派活 a1：文件发出去了", "派活 a1：文件没发，太大了")
        self.assertTrue(50 + L.TAIL <= self.waited() < 60 + L.TAIL)
        self.m.on_wait = None
        self.m.log("派活 b2：干完，结果发到「甲群」，1 段发出去 1 段")      # 没带文件的不等
        self.assertLess(self.waited(), 5)

    def test_账刚动过的_等一等再停(self):
        self.job(0)                                        # 私聊里说的结果，日志里看不出后面跟着文件
        self.assertTrue(L.TAIL - 3 <= self.waited() < L.TAIL + 6)


class Panel(BaseHTTPRequestHandler):
    """假面板，只认对的密码，登录成了跳走。"""
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        if "password=" + "a%2Fb" in body and "username=admin" in body:
            self.send_response(302)
            self.send_header("Location", "/dashboard")
            self.send_header("Set-Cookie", "session=ok; Path=/")
        else:
            self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        self.server.seen.append(self.path)
        data = json.dumps({"data": {"bot_state": "running"}, "logs": [{"id": 1}]} if "session=ok" in (self.headers.get("Cookie") or "") or "check" in self.path else {}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class Outside(unittest.TestCase):
    """Machine 里不碰 Windows 的那几样。"""

    def setUp(self):
        self.s = HTTPServer(("127.0.0.1", 0), Panel)
        self.s.seen = []
        threading.Thread(target=self.s.serve_forever, daemon=True).start()
        self.addCleanup(self.s.server_close)
        self.addCleanup(self.s.shutdown)
        p = mock.patch.object(L, "PANEL", f"http://127.0.0.1:{self.s.server_port}")
        p.start()
        self.addCleanup(p.stop)
        self.m = L.Machine(HERE)

    def test_登录后问得到状态_不跟去首页(self):
        self.m.login_word = lambda: ("admin", "a/b")
        self.assertTrue(self.m.up())
        self.assertEqual(self.m.status(), {})
        self.assertTrue(self.m.login())
        self.assertEqual((self.m.status()["bot_state"], len(self.m.logs())), ("running", 1))
        self.assertNotIn("/dashboard", self.s.seen)

    def test_系统代理关着才单独带上(self):
        with tempfile.TemporaryDirectory() as d:
            m = L.Machine(Path(d))
            for reg, url, want in (("1 1.2.3.4:80", L.PANEL, ""), ("0 1.2.3.4:80", L.PANEL, "http://1.2.3.4:80"), ("0 http=5.6.7.8:80;https=1.2.3.4:80", L.PANEL, "http://1.2.3.4:80"),
                                   ("0 ", L.PANEL, ""), ("0 1.2.3.4:80", "http://127.0.0.1:1/", "")):       # 最后一样：带上也不通，就不带
                L.write_json(Path(d) / L.CONF / "config.json", {"api_configs": [{"url": url}]})
                m._ps = lambda script, reg=reg: reg
                self.assertEqual(m._proxy(), want, reg)

    def test_密码不对(self):
        self.assertTrue(self.m.up())
        for word in (("admin", "错"), None):
            self.m.login_word = lambda word=word: word
            self.assertFalse(self.m.login())

    def test_密码先跟哈希对(self):
        import hashlib
        with tempfile.TemporaryDirectory() as d:
            note, admin = Path(d) / "note.md", Path(d) / L.CONF / "admin.json"
            value = os.urandom(16).hex()
            note.write_text(value, encoding="utf-8")
            m = L.Machine(Path(d))
            with mock.patch.object(L, "PASSWORD", note):
                self.assertIsNone(m.login_word())
                digest = hashlib.pbkdf2_hmac("sha256", value.encode(), "盐".encode(), 1000).hex()
                L.write_json(admin, {"username": "demo", "password_hash": f"pbkdf2:sha256:1000$盐${digest}"})
                self.assertEqual(m.login_word(), ("demo", value))
                note.write_text("different", encoding="utf-8")
                self.assertIsNone(m.login_word())

    def test_认的那几句日志没改过(self):
        text = (HERE / "SiverWXbot_plus/wxbot_core.py").read_text(encoding="utf-8")
        for one in (L.READY, L.BROKEN, "监听完成", "以下对象初始化监听重试失败", '群组 {chat.who} 消息：'):
            self.assertIn(one, text)
        glue = (HERE / "SiverWXbot_plus/agent_glue.py").read_text(encoding="utf-8")
        for one in ('"beat": ', '"callback_is_die": '):
            self.assertIn(one, text)
        panel = (HERE / "SiverWXbot_plus/web_server.py").read_text(encoding="utf-8")
        for one in ("'stopped_by': snap['last_stop_reason']", "request.form.get('by') or '面板停止'"):
            self.assertIn(one, panel)
        for one in ("发出去 {sent} 样", "启动命令已接收", "派活 {j['id']}：{j['state']}，结果发到「{group}」，{len(parts)} 段发出去 {n} 段", "派活 {j['id']}：文件{"):
            self.assertIn(one, glue + (HERE / "SiverWXbot_plus/web_server.py").read_text(encoding="utf-8") + (HERE / "SiverWXbot_plus/bot_lifecycle.py").read_text(encoding="utf-8"))
        core = (HERE / "SiverWXbot_plus/agent_core.py").read_text(encoding="utf-8")
        self.assertIn("」答完 {", core)


if __name__ == "__main__":
    unittest.main()
