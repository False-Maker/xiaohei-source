"""用安装好的 SDK 测真正的分群队列。窗口、输入、剪贴板和消息源全用替身。"""
from contextlib import nullcontext
from pathlib import Path
import sys
import threading
from types import SimpleNamespace as NS
import unittest
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from test_group_adapter import Reader, row, ROOM, OTHER, ME

if sys.platform == 'win32':
    import wxauto_compat as X
    import group_window as W


@unittest.skipUnless(sys.platform == 'win32', '使用 Windows SDK 的离线用例')
class AdapterTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(X.group_adapter.personal_stop, 'disabled', return_value=False))
        self.gui = self.enterContext(mock.patch.object(X, 'WeChatGUI'))
        self.db = Reader()
        self.wx = X.WeChat.for_groups(self.db, account=ME, rooms={'甲': ROOM})
        self.addCleanup(self.wx.StopListening)

    def test_registered_sdk_queue_and_real_mention(self):
        arrived, items = threading.Event(), []

        def show(msg, chat):
            items.append((msg.at_me, msg.own_text, chat.chat_type, chat.who, chat.wxid))
            arrived.set()

        self.wx.AddListenChat('甲', show)
        self.db.data[ROOM].extend([row(2, username=OTHER), row(3, sender_username=ME),
                                   row(4, at=(ME,), content='@示例账号\u2005你好')])
        self.wx.StartListening()
        self.assertTrue(arrived.wait(5))
        self.assertEqual(items, [(True, '@示例账号\u2005你好', 'group', '甲', ROOM)])
        self.assertFalse(self.wx._listener.watermark_file)
        self.assertEqual(self.wx.GetSubWindow('甲').wxid, ROOM)
        self.assertEqual([x.who for x in self.wx.GetAllSubWindow()], ['甲'])
        self.assertFalse(self.wx.SendMsg('只收', who='甲'))
        self.gui.assert_not_called()
        self.wx.StopListening()
        self.assertIsNone(self.wx.GetSubWindow('甲'))

    def test_no_private_or_unknown_room(self):
        with self.assertRaises(ValueError):
            self.wx.follow('甲', OTHER)
        with self.assertRaises(ValueError):
            self.wx.AddListenChat('guest', mock.Mock())
        with self.assertRaises(ValueError):
            self.wx.history('guest')
        self.assertFalse(self.wx.SendMsg('示例', who='guest'))
        self.assertFalse(self.wx.send_all('示例', '甲'))
        self.assertFalse(self.wx.kick('甲', 'guest'))
        self.gui.assert_not_called()

    def test_rejoin_does_not_reactivate_a_stale_window(self):
        self.wx.StartListening()
        self.wx.AddListenChat('甲', mock.Mock())
        stale = self.wx.GetSubWindow('甲')
        self.wx.RemoveListenChat('甲')
        self.wx.AddListenChat('甲', mock.Mock())
        window = self.wx._window = mock.Mock()
        self.assertFalse(stale.SendMsg('旧回调'))
        window.send.assert_not_called()

    def test_attach_to_bot_without_panel_or_live_account(self):
        import wxbot_core as core
        bot = core.WXBot.__new__(core.WXBot)
        bot.wx, bot._listening_started = None, False
        bot.config = NS(group=['甲', '乙'], group_switch=True)
        bot.agent_set = NS(on=lambda name: name == '甲',
                           data={'rooms': {ROOM: {'name': '甲'}, OTHER: {'name': '乙'}}})
        bot.attach_groups(self.db, account=ME)
        self.addCleanup(bot.wx.StopListening)
        self.assertEqual(bot.wx.groups.rooms, {'甲': ROOM})
        with self.assertRaises(RuntimeError):
            bot.attach_groups(self.db, account=ME)
        bot.wx.StartListening()
        with mock.patch.object(core, 'log'):
            bot._listen_groups()
        self.assertEqual(bot._listened_rooms, {'甲': ROOM})
        self.assertIsNone(bot.wx.GetSubWindow('乙'))
        self.gui.assert_not_called()

    def test_opt_in_switch_is_not_a_string(self):
        with self.assertRaises(ValueError):
            X.WeChat.for_groups(self.db, account=ME, rooms={'甲': ROOM}, allow_send='False')
        self.gui.assert_not_called()

    def test_click_outcome_unknown_is_not_retried(self):
        self.wx.StartListening()
        self.wx.AddListenChat('甲', mock.Mock())
        window = self.wx._window = mock.Mock()
        window.send.return_value = None
        with mock.patch.object(X.send_turn, 'LINE', NS(turn=lambda who: nullcontext())):
            result = self.wx.send_at('收到', '甲', 'guest', '演示成员')
            self.assertFalse(self.wx.SendMsg('示例', who='guest'))
        self.assertFalse(result)
        self.assertTrue(result['uncertain'])
        window.send.assert_called_once_with(self.wx.groups.active[ROOM], 'text', '演示成员，收到')


@unittest.skipUnless(sys.platform == 'win32', '模拟 Windows 独立窗口')
class WindowTest(unittest.TestCase):
    def setUp(self):
        # 不在测试里实例化真实 GUI。所有可改变桌面的函数都先替换。
        self.window = w = W.Windows.__new__(W.Windows)
        self.db = Reader()
        self.sub = NS(uid=ROOM)
        self.groups = mock.Mock()
        self.groups.title.return_value = '示例群'
        w.me = ME
        w.wx = NS(groups=self.groups, _db=self.db, _mine=lambda uid: set())
        w.account, w.hot = mock.Mock(), mock.Mock()
        w.linked = lambda: True
        w.input = lambda win: ((10, 1), (20, 2))
        w.button = lambda *a, **kw: (20, 2)
        w._dialogs = mock.Mock(return_value=[8])
        w.paste = mock.Mock(return_value=5)
        w.readback = mock.Mock(return_value=5)
        self.seq = mock.Mock(return_value=5)
        self.press = mock.Mock()
        for key, obj in dict(press=self.press, foreground=mock.Mock(), move=mock.Mock(),
                             ui=mock.Mock(), rhythm=mock.Mock(), time=mock.Mock(),
                             ctypes=NS(windll=NS(user32=NS(GetClipboardSequenceNumber=self.seq)))).items():
            self.enterContext(mock.patch.object(W, key, obj))
        W.time.monotonic.side_effect = [0, 1, 15]

    def test_receipt(self):
        self.db.data[ROOM].append(row(2, sender_username=ME))
        self.assertIs(self.window.send(self.sub, 'text', '收到'), True)
        self.assertEqual(self.press.call_args_list, [mock.call(8, (10, 1)), mock.call(8, (20, 2))])

    def test_duplicate_window(self):
        self.window._dialogs.return_value = [8, 9]
        self.assertIs(self.window.send(self.sub, 'text', '收到'), False)
        self.press.assert_not_called()

    def test_draft_is_left_alone(self):
        self.seq.side_effect = [4, 5]
        self.assertIs(self.window.send(self.sub, 'text', '收到'), False)
        self.window.paste.assert_not_called()
        self.press.assert_called_once_with(8, (10, 1))

    def test_group_changed_after_paste(self):
        def paste(*args):
            self.groups.bound.return_value = False
            return 5
        self.window.paste.side_effect = paste
        self.assertIs(self.window.send(self.sub, 'text', '收到'), False)
        self.press.assert_called_once_with(8, (10, 1))

    def test_window_changed_before_click(self):
        self.window.readback.side_effect = lambda *a: setattr(self.window._dialogs, 'return_value', [9]) or 5
        self.assertIs(self.window.send(self.sub, 'text', '收到'), False)
        self.press.assert_called_once_with(8, (10, 1))

    def test_unconfirmed_click(self):
        self.assertIsNone(self.window.send(self.sub, 'text', '收到'))
        self.assertEqual(self.press.call_count, 2)


if __name__ == '__main__':
    unittest.main()
