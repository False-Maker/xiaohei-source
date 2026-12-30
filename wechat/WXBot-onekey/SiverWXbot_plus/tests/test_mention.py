# -*- coding: utf-8 -*-
"""群里真艾特。假的微信窗口：打“@”会弹名单、点了才变成真的 @、全选删除就没了，发出去的那条记着艾特了谁。驱动、发送层、分几条发的都是真代码。"""
import contextlib
import os
import sys
import unittest
from datetime import datetime
from types import SimpleNamespace as NS
from unittest import mock

sys.path[:0] = [os.path.dirname(os.path.dirname(os.path.abspath(__file__))), os.path.dirname(os.path.abspath(__file__))]
import agent_glue as G
import job_asks
import mention
import wx_content
import wxauto_compat as X
import wxbot_core
from table import settings
from wechatauto.uia_driver import WeChatUIA

ROOM, SAY = "g@chatroom", "模拟提及消息"
JOIN = """<sysmsg type="sysmsgtemplate"><sysmsgtemplate><content_template type="tmpl_type_profile"><plain><![CDATA[]]></plain><template><![CDATA[{}]]></template><link_list>
<link name="{}" type="link_profile"><memberlist><member><username><![CDATA[invite_demo]]></username><nickname><![CDATA[邀请人]]></nickname></member></memberlist></link>
<link name="{}" type="link_profile"><memberlist>{}</memberlist></link></link_list></content_template></sysmsgtemplate></sysmsg>"""
NEW = "<member><username><![CDATA[{}]]></username><nickname><![CDATA[{}]]></nickname></member>"


class Ctl:
    """一个控件。"""

    def __init__(self, kind, aid="", name="", kids=()):
        self.ControlTypeName, self.AutomationId, self.Name, self.ClassName, self.kids, self.next, self.NativeWindowHandle = kind, aid, name, "", list(kids), None, 7
        for a, b in zip(self.kids, self.kids[1:]):
            a.next = b

    def GetRuntimeId(self):
        return [id(self)]

    def GetChildren(self):
        return self.kids

    def GetFirstChildControl(self):
        return self.kids[0] if self.kids else None

    def GetNextSiblingControl(self):
        return self.next


class Window(WeChatUIA):
    """开着一个群的微信窗口。shown：名单上能看到的 [(显示的名字, 点了变成 @谁, 编号)]。"""

    def __init__(self, shown):
        self.shown, self.value, self.clip, self.at, self.sent, self.chat, self.rows, self.keys = shown, "", "", (), [], "群", None, []
        self.pops, self.apart, self.enters, self.stuck, self.on_gate = True, False, 0, 0, None
        self.box = Ctl("EditControl", "chat_input_field")
        self.box.SendKeys, self.box.SetFocus, self.box.GetValuePattern = self.press, lambda: None, lambda: NS(Value=self.value)
        self._send_attempted = False

    @property
    def _win(self):
        return Ctl("WindowControl", kids=[Ctl("PaneControl", kids=[self.box]), *([self.popup()] if self.rows and not self.apart else [])])

    def popup(self):
        return Ctl("WindowControl", "MentionPopover", kids=[Ctl("ListControl", "chat_mention_list", kids=[Ctl("ListItemControl", name=r[0]) for r in self.rows])])

    def press(self, keys, waitTime=0):
        self.keys.append(keys)
        if keys == "{Ctrl}a{Delete}":
            if self.stuck:
                self.stuck -= 1
                return
            self.value, self.at, self.rows = "", (), None
        elif keys == "{Enter}":
            self.enters -= 1
            if self.enters < 0:                    # enters：头几下回车没反应
                self.sent.append((self.chat, self.value, self.at))
                self.value, self.at = "", ()
        elif keys.endswith("{Ctrl}v"):
            self.value += self.clip
        else:
            self.value += keys
            self.rows = [r for r in self.shown if keys[1:] in r[0]] if self.pops else None

    def _click_ctrl(self, ctrl, right=False):
        for r in self.rows or ():
            if ctrl.Name == r[0] and ctrl is not self.box:
                self.value, self.at, self.rows = f"@{r[1]}\u2005", self.at + (r[2],), None
                return True
        return True

    def _clip_set(self, text):
        self.clip = text

    ensure_window = lambda self: True
    open_chat = lambda self, name: setattr(self, "chat", name) or True
    current_chat = lambda self: self.chat
    _chat_input = lambda self, win=None: self.box
    _pid_from_hwnd = lambda self, hwnd: 1
    _search_popup_hwnds = lambda self, hwnd, pid: [9] if self.rows and self.apart else []


def person(wxid, *names):
    return {"wxid": wxid, "me": False, "names": list(names)}


class Mention(unittest.TestCase):
    def setUp(self):
        self.logs, self.people = [], [person("boss", "DemoA"), person("k", "Demo"), person("me", "小黑")]
        self.win = win = Window([("DemoA", "DemoA", "boss"), ("Demo", "Demo", "k")])
        w = self.w = X.WeChat.__new__(X.WeChat)
        w._self_wxid, w._name2user, w._user2name, w._listen_users, w._members, w._keepalive = "me", {"群": ROOM}, {}, {ROOM}, {}, NS(on=lambda cold: contextlib.nullcontext())
        w._db = NS(get_nickname=lambda u: "群", search_contact=lambda n: [], _contact_conn=lambda: NS(close=lambda: None),
                   get_messages=lambda user, limit: [{"sender_username": "me", "local_id": n, "shard": "0", "type": "文本", "at": at} for n, (_, _, at) in enumerate(win.sent)][::-1])
        w._gui = NS(is_alive=lambda: True, _get_uia=lambda: win, _last_input_box=None)
        b = self.b = G.AgentMixin()
        b.agent_set, b.wx, b._half, b._half_path = settings(("群",)), w, {}, ""
        b.config = NS(group=["群"], group_switch=True, split_long_text=lambda t, n: [t[i:i + n] for i in range(0, len(t), n)])
        b.reply_count_store = NS(was_send_success=bool, send_result_message=lambda r: r.get("message"))
        log = lambda level="INFO", message="", *a, **k: self.logs.append(message)
        for p in (mock.patch.object(X.group_people, "members", lambda conn, room, me: self.people), mock.patch.object(X, "log", log), mock.patch.object(G, "log", log), mock.patch.object(mention, "POP_SECONDS", 0.3),
                  mock.patch.object(mention.auto, "ControlFromHandle", lambda h: win.popup()), mock.patch.object(X, "LANDED_SECONDS", 0.1), mock.patch.object(G, "OPEN_AGAIN", (0,)), mock.patch.object(b, "_mark", lambda *a: None),
                  mock.patch.object(X.rhythm, "gate", lambda kind: win.on_gate and win.on_gate()), mock.patch.object(X.rhythm, "nap", lambda s: None), mock.patch.object(X.send_turn, "LINE", None),
                  mock.patch.object(X.send_turn, "LINE", NS(turn=lambda who: contextlib.nullcontext()))):
            p.start()
            self.addCleanup(p.stop)

    def say(self, wxid="boss", name="DemoA", msg=SAY):
        self.got = self.w.send_at(msg, "群", wxid, name)
        return self.win.sent

    def plain(self, why, name="DemoA", **k):
        """没艾特上：只有一条，名字在开头，没有剩下的半截，也没艾特到别人，日志写了为什么。"""
        self.assertEqual(self.say(name=name, **k), [("群", f"{name}，{SAY}", ())])
        self.assertTrue(self.got)
        self.assertEqual(sum("没艾特上" in m for m in self.logs), 1)
        self.assertIn(why, next(m for m in self.logs if "没艾特上" in m))
        self.assertEqual((self.win.value, self.win.rows), ("", None))

    def test_真艾特上_正文不再写名字_只发一条(self):
        self.assertEqual(self.say(), [("群", f"@DemoA\u2005{SAY}", ("boss",))])
        self.assertTrue(self.got)
        self.assertEqual(self.logs, ["「群」：艾特 DemoA，真艾特上了"])

    def test_名单单开一个小窗口的也认(self):
        self.win.apart = True
        self.assertEqual(self.say()[0][2], ("boss",))

    def test_认编号_用现在显示的名字_改了名也对(self):
        self.people[0] = person("boss", "甲号")
        self.win.shown[0] = ("甲号", "甲号", "boss")
        self.assertEqual(self.say(name="DemoA"), [("群", f"@甲号\u2005{SAY}", ("boss",))])

    def test_有备注的_名单上写哪个都认(self):
        self.people[0] = person("boss", "备注名", "DemoA")
        for shown in ("备注名", "DemoA"):
            self.win.sent.clear()
            self.win.shown[0] = (shown, "DemoA", "boss")
            self.assertEqual(self.say()[0][2], ("boss",))

    def test_名字带表情空格的(self):
        self.people[0] = person("boss", "🌱 样例  Test.")
        self.win.shown[0] = ("🌱 样例  Test.", "🌱 样例  Test.", "boss")
        self.assertEqual(self.say()[0][2], ("boss",))

    def test_群里没这个人(self):
        self.plain("群里没找到这个人", wxid="走了的", name="某人")
        self.assertNotIn("@", "".join(self.win.keys))

    def test_不知道编号的不拿昵称去凑(self):
        self.plain("群里没找到这个人", wxid="")

    def test_名单上没有(self):
        self.win.shown = [("Demo", "Demo", "k"), ("DemoA2", "DemoA2", "x")]
        self.plain("名单上没有 TA")

    def test_群里有人重名_一下都不点(self):
        self.people.append(person("x", "别的", "DemoA"))
        self.plain("重名")
        self.assertNotIn("@", "".join(self.win.keys))

    def test_名单上有两行一样的(self):
        self.win.shown.append(("DemoA", "DemoA", "x"))
        self.plain("重名")

    def test_叫所有人的不点(self):
        self.people[0] = person("boss", "所有人")
        self.win.shown = [("所有人", "所有人", "全群")]
        self.plain("分不清", name="所有人")

    def test_名单没弹出来(self):
        self.win.pops = False
        self.plain("名单没弹出来")

    def test_点歪了点成别人_清掉_不发给别人(self):
        self.win.shown = [("DemoA", "Demo", "k")]
        self.plain("输入框里却是")

    def test_点了没反应(self):
        with mock.patch.object(self.win, "_click_ctrl", lambda c: True):
            self.plain("输入框里却是")

    def test_中间出错也照样发(self):
        with mock.patch.object(mention, "_rows", side_effect=OSError("断了")):
            self.plain("出错了")

    def test_清一遍没清掉的再清(self):
        self.win.pops, self.win.value, self.win.stuck = False, "上回剩的", 2
        self.plain("名单没弹出来")

    def test_怎么都清不掉就不发_免得带着半截字(self):
        self.win.value, self.win.stuck = "@As", 99
        self.assertEqual((self.say(), bool(self.got)), ([], False))
        self.win.stuck = 7                                                 # 等一等再来，清得掉了就补上
        self.assertTrue(self.b._write("群", SAY, at=("boss", "DemoA")))
        self.assertEqual(self.win.sent, [("群", f"@DemoA\u2005{SAY}", ("boss",))])

    def test_头一下回车没反应_补一次_只有一条(self):
        self.win.enters = 1
        self.assertEqual(self.say(), [("群", f"@DemoA\u2005{SAY}", ("boss",))])

    def test_回车报错但其实发了_不发第二遍(self):
        press = self.win.press

        def bad(keys, waitTime=0):
            press(keys)
            if keys == "{Enter}":
                raise OSError("断了")
        self.win.box.SendKeys = bad
        self.assertEqual(self.say(), [("群", f"@DemoA\u2005{SAY}", ("boss",))])
        self.win.sent.clear()
        self.win.pops = False
        self.assertEqual(self.say(), [("群", f"DemoA，{SAY}", ())])

    def test_回车前被人点开别的群_不发到那儿_重新打开再来(self):
        def moved():
            self.win.chat, self.win.on_gate = "别的群", None
        self.win.on_gate = moved
        self.assertTrue(self.b._write("群", SAY, at=("boss", "DemoA")))
        self.assertEqual(self.win.sent, [("群", f"@DemoA\u2005{SAY}", ("boss",))])

    def test_分几条的只有头一条艾特(self):
        self.assertTrue(self.b._write("群", "一" * 1500 + "二" * 1500 + "三", at=("boss", "DemoA")))
        self.assertEqual([(t[:8], at) for _, t, at in self.win.sent], [("@DemoA\u2005一", ("boss",)), ("二" * 8, ()), ("三", ())])

    def test_断过接着发的不再艾特(self):
        self.b._half = {"k": 1}
        self.assertTrue(self.b._write("群", "一" * 1500 + "二", key="k", at=("boss", "DemoA")))
        self.assertEqual(self.win.sent, [("群", "二", ())])

    def test_平时回话不艾特(self):
        self.assertTrue(self.b._tell_group("群", "好的"))
        self.assertEqual(self.win.sent, [("群", "好的", ())])

    def test_提醒到点艾特定的人(self):
        self.b._fire_reminder({"id": 1, "group": "群", "by": "k", "by_name": "K", "text": "交电费", "action": "say"})
        self.assertEqual(self.win.sent, [("群", "@Demo\u2005⏰ 提醒：交电费", ("k",))])

    def test_停下来问本人(self):
        q, j = {"id": "q1", "why": "删东西", "what": "删旧日志"}, {"id": "j1", "group": "群", "room": "群@chatroom", "by": "k", "by_name": "K", "project": "示例项目甲"}
        self.b.job_asks = NS(fresh=lambda items, jobs: [("群", "k", q, j)], asked=lambda *a: None, back=())
        with mock.patch.object(G.agent_core, "asks", lambda cfg: []):
            self.b._ask_them([])
        (_, text, at), = self.win.sent
        self.assertTrue(text.startswith("@Demo\u2005「示例项目甲」那件我停下来了，要你点头（删东西）"))
        self.assertEqual(at, ("k",))

    def welcome(self, template, first, second, new):
        b = self.b
        m = wx_content.parse(f"{ROOM}:\n" + JOIN.format(template, first, second, "".join(NEW.format(*one) for one in new)), ROOM)
        b.config.group_welcome_msg, b.config.group_welcome_random = "欢迎", 1
        b.find_new_group_friend = lambda text, flag: wxbot_core.WXBot.find_new_group_friend(b, text, flag)
        b._send_group_welcome_once = lambda *a: wxbot_core.WXBot._send_group_welcome_once(b, *a)
        with mock.patch.object(wxbot_core.time, "sleep"), mock.patch.object(wxbot_core, "log"):
            return wxbot_core.WXBot.send_group_welcome_msg(b, NS(who="群"), NS(content=m.full, joined=m.joined))

    def test_欢迎新人(self):
        self.people.append(person("demo_new", "Mr.Demo"))
        self.win.shown.append(("Mr.Demo", "Mr.Demo", "demo_new"))
        for template, first, second in (('"$username$"邀请"$names$"加入了群聊', "username", "names"), ('"$adder$"通过扫描"$from$"分享的二维码加入群聊', "from", "adder")):
            self.win.sent.clear()
            self.assertTrue(self.welcome(template, first, second, [("demo_new", "Mr.Demo")]))
            self.assertEqual(self.win.sent, [("群", "@Mr.Demo\u2005欢迎", ("demo_new",))])

    def test_一次进来好几个的写名字(self):
        self.assertTrue(self.welcome('"$username$"邀请"$names$"加入了群聊', "username", "names", [("a", "甲"), ("b", "乙")]))
        self.assertEqual(self.win.sent, [("群", "甲、乙，欢迎", ())])

    def test_别的系统消息不算进群(self):
        self.assertEqual(wx_content.parse("""<sysmsg type="revokemsg"><revokemsg><content>撤回了</content></revokemsg></sysmsg>""").joined, ())
        self.assertTrue(self.welcome('"$username$"修改群名为“$names$”', "username", "names", [("a", "甲")]))
        self.assertEqual(self.win.sent, [])


if __name__ == "__main__":
    unittest.main()
