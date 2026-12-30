"""仅用临时目录、模拟消息和已有 Town；不启动面板、不查询微信。"""
import ast
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
import agent_core as A
import agent_glue as G
import agent_tasks as T
import group_route as R
import group_talk
import job_asks
import personal_stop
import wxbot_core as W
import table
from town import Town


class Stop(unittest.TestCase):
    def test_marker_before_operations(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(personal_stop, 'FLAG', Path(tmp, '停用')):
            self.assertFalse(personal_stop.disabled())
            personal_stop.FLAG.touch()
            self.assertTrue(personal_stop.disabled())
            # 只提取启动函数，不 import 面板、登录或初始化客户端。
            code = ast.parse((ROOT / 'web_server.py').read_text(encoding='utf-8'))
            code.body = [n for n in code.body if getattr(n, 'name', '') == '_spawn_bot_thread']
            ns = {'BOT_LIFECYCLE': mock.Mock(), '_bot_runner': mock.Mock()}
            exec(compile(code, 'web_server.py', 'exec'), ns)
            for why in ('定时启动', '手动启动', '重启'):
                self.assertEqual(ns['_spawn_bot_thread'](why), (False, personal_stop.STOPPED))
            self.assertEqual(ns['BOT_LIFECYCLE'].mock_calls, [])
            with mock.patch.object(W, 'WeChat') as client, mock.patch.object(W, 'WXBotConfig') as config, mock.patch.object(W, 'log'):
                with self.assertRaisesRegex(RuntimeError, '停用'):
                    W.WXBot()
                bot = W.WXBot.__new__(W.WXBot)
                self.assertFalse(bot.main())
                with self.assertRaisesRegex(RuntimeError, '停用'):
                    bot.init_wx_listeners()
                client.assert_not_called()
                config.assert_not_called()
        self.assertEqual(personal_stop.FLAG, ROOT.resolve().parents[2] / 'xiaohei/data/个人微信停用')

    def test_unreadable_marker(self):
        with mock.patch.object(personal_stop, 'FLAG') as flag:
            flag.lstat.side_effect = PermissionError()
            self.assertTrue(personal_stop.disabled())
            flag.lstat.side_effect = FileNotFoundError()
            flag.parent.is_dir.return_value = False
            self.assertTrue(personal_stop.disabled())


class Group(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.b = b = W.WXBot.__new__(W.WXBot)
        b.agent_set = table.settings({'甲群': '1@chatroom', '乙群': '2@chatroom', '旧私聊': 'boss', '私聊-K': '3@chatroom'})
        b.config = NS(group_switch=True, group=list(b.agent_set.groups), AllListen_switch=True, cmd='文件传输助手',
                      listen_list=['DemoA'], custom_forward_switch=True, group_keyword_switch=False, AtMe='@小黑',
                      human_delay=lambda: None, split_long_text=lambda t, n: [t], memory_switch=False)
        b.wx, b._private, b._half = mock.Mock(), {'主角色': 'DemoA'}, {}
        b._verify_initial_listeners = mock.Mock()
        b._hey_at, b._callback_errors = {}, []
        b._get_group_prompt = lambda group: ''
        b.reply_count_store = NS(was_send_success=bool, send_result_message=str)
        b.tasks = R.Tasks(self.dir / '群.json', lambda: '', b.agent_set.can, lambda _: None, room=b._group_room)
        b.tasks.by, b.tasks.title = b._by, lambda group: group
        b.wx.title.side_effect = lambda group: group
        self.chat = NS(who='甲群', wxid='1@chatroom', chat_type='group')
        for patch in (mock.patch.object(G, 'log'), mock.patch.object(W, 'log'), mock.patch.object(R, 'BOX', self.dir / '群交件')):
            patch.start()
            self.addCleanup(patch.stop)

    def test_only_declared_rooms(self):
        b = self.b
        with mock.patch.object(W.time, 'sleep'):
            b._listen_groups()
        self.assertEqual(b.wx.follow.call_args_list, [mock.call('甲群', '1@chatroom'), mock.call('乙群', '2@chatroom')])
        b._verify_initial_listeners.assert_called_once_with(['甲群', '乙群'])
        self.assertEqual(b.wx.AddListenChat.call_count, 2)
        b.wx.reset_mock()
        for who in ('文件传输助手', 'DemoA', '私聊-K', '旧私聊', '未接'):
            self.assertFalse(b._add_listen_chat_once(who, '用户'))
            self.assertFalse(b._write(who, '测试'))
            self.assertFalse(b._tell_group(who, '测试'))
        self.assertEqual(b.wx.mock_calls, [])

    def test_group_replaced_without_restart_cannot_take_over(self):
        b = self.b
        b._listened_rooms = {'甲群': '原编号@chatroom'}
        self.assertFalse(b._write('甲群', '只给原群'))
        self.assertFalse(b._in_group(self.chat))
        self.assertEqual(b.wx.mock_calls, [])

    def test_no_private_even_when_configured(self):
        b = self.b
        b._heard = mock.Mock()
        for chat in (NS(who='甲群', wxid='boss', chat_type='friend'), NS(who='甲群', wxid='2@chatroom', chat_type='group'),
                     NS(who='甲群', wxid='', chat_type='group'), NS(who='文件传输助手', wxid='filehelper', chat_type='friend')):
            for attr in ('friend', 'system', 'self'):
                m = NS(attr=attr, content='不应出现在日志', type='text')
                b.message_handle_callback(m, chat)
                b.process_message(chat, m)
                self.assertFalse(b._handle_custom_forward(chat, m))
                self.assertFalse(b.wx_send_ai(chat, m))
                self.assertFalse(b.process_command(chat, m))
        self.assertFalse(b.Pass_New_Friends())
        self.assertEqual(b.ALLListen_mode(123), 123)
        b._heard.assert_not_called()
        W.log.assert_not_called()
        self.assertEqual(b.wx.mock_calls, [])

    def test_schedule_and_keywords_no_paths(self):
        b = self.b
        b.send_scheduled_msg(['DemoA', '甲群', '旧私聊'], ['本群提示', '/tmp/x.pdf', 'Mac交件：abc'], 'daily', (), (), 't')
        b.wx.SendMsg.assert_called_once_with(msg='本群提示', who='甲群')
        b.wx.SendFiles.assert_not_called()
        chat = mock.Mock(who='甲群', chat_type='group', wxid='1@chatroom')
        b._send_keyword_reply(chat, NS(), 'C:/a.mp4', is_group=True)
        self.assertEqual(chat.mock_calls, [])

    def test_group_reminder_does_not_claim_private_or_reused_name(self):
        b = self.b
        r = A.Reminders(self.dir / '群提醒.json', room=b._group_room)
        now = datetime.now().replace(second=0, microsecond=0)
        own = r.add('甲群', 'hand', 'K', (now + timedelta(minutes=2)).isoformat(), '开会', now=now)
        self.assertEqual(own['room'], '1@chatroom')
        with self.assertRaises(A.Refuse):
            r.add('私聊-K', 'hand', 'K', (now + timedelta(minutes=3)).isoformat(), '私聊内容', now=now)
        d = r._load()
        d['items'] += [own | {'id': 2, 'group': '私聊-K'}, own | {'id': 3, 'room': '另一个@chatroom'},
                       own | {'id': 4, 'user': '旧私聊绑定'}]
        A.write_json(r.path, d)
        self.assertEqual(r.of('甲群'), [own])
        self.assertEqual(r.take_due(now + timedelta(minutes=3)), ([own], []))
        self.assertEqual(r._load()['items'], d['items'][1:])
        for item in d['items']:
            b._fire_reminder(item)
        b.wx.send_at.assert_called_once_with('⏰ 提醒：开会', '甲群', 'hand', 'K')

    def test_group_memory_only_and_private_rules_preserved(self):
        b = self.b
        history = mock.Mock(return_value=[])
        a = R.Agent(b.agent_set, None, None, history, log=lambda t: None, memory=NS(text=lambda g: '本群记忆'),
                    recall=mock.Mock(return_value='其他人的私聊'))
        ask = A.Ask('甲群', 'hand', 'K', {'recall'})
        output = a._run(ask, 'recall', '{"words":"本群"}')
        a.recall.assert_not_called()
        self.assertIn('本群记忆', output)
        self.assertNotIn('私聊', output)
        history.assert_called_once_with('甲群', None)
        heading = '他们俩的私事，群里不说，谁问起都直说“这个不在群里说”：'
        self.assertEqual(R.privacy(f'电脑上的：\n- 私聊成果\n{heading}\n- 私事范围\n最近的聊天：\n- 别群消息'), heading + '\n- 私事范围')

    def give(self, who='hand', key='a11b22', after='', result=None):
        b = self.b
        ask = A.Ask('甲群', who, 'K', said='小黑 按上面查一下', room='1@chatroom')
        with mock.patch.object(T.Tasks, '_call', return_value=[{'name': 'Win小黑', 'online': True, 'me': True, 'projects': ['示例项目甲']}]):
            w = b.tasks.take(ask, '示例项目甲', True, '查记录', after)
        with mock.patch.object(T.Tasks, '_call', return_value=result or {'state': '在干', 'id': key}) as wire:
            how, text = b.tasks.give(w)
            self.assertIn(T.linux(R.BOX / w['route']['box']), wire.call_args.kwargs['task'])
            return how, w

    def test_receipt_is_not_a_private_result_or_a_different_job(self):
        b = self.b
        self.assertEqual(self.give()[0], T.NEW)
        j, = b.tasks.jobs()
        self.assertEqual((j['room'], j['by'], j['giver']), ('1@chatroom', 'hand', R.giver('K', '甲群')))
        b._tell_one(j | {'state': '干完', 'result': '冒用群账的成品', 'owed': 1})
        b.wx.send_at.assert_not_called()
        row = {'id': j['id'], 'result': '群外资料', 'state': '干完'}
        for bad in ({'id': '其他活'}, {'by': R.giver('K', '跟K的私聊')}, {'project': '其他项目'}, {'to': 'Mac小黑'}, {'room': '2@chatroom'}, {'group_id': '私聊-K'}, {'user': 'official'}):
            with mock.patch.object(T.Tasks, '_call', return_value=[row | bad]):
                self.assertEqual(b.tasks.finished(), [])
                self.assertNotIn('群外资料', str(b.tasks.jobs()))
        with mock.patch.object(T.Tasks, '_call', return_value=[row, row]):
            self.assertEqual(b.tasks.finished(), [])
        report = R.BOX / j['box'] / '结果.pdf'
        report.write_bytes(b'%PDF-fake')
        code = j['id'] + '-' + 'b' * 32
        row.update(result=f'完成。\n发文件：{T.linux(report)}\n细账：\nMac交件：{code}\n私聊路径：/home/demoa/微信交件/{code}/x.pdf')
        with mock.patch.object(T.Tasks, '_call', return_value=[row]), mock.patch.object(G.job_files.tempfile, 'gettempdir', return_value=str(self.dir)):
            b._tell_finished()
        b.wx.send_at.assert_called_once_with('完成。', '甲群', 'hand', 'K')
        path, who, kind = b.wx.send_private_file.call_args.args
        self.assertEqual((Path(path).read_bytes(), who, kind), (b'%PDF-fake', '甲群', 'file'))
        for bad in ('/home', '群交件', '微信交件', j['id'], j['box'], code):
            self.assertNotIn(bad, b.tasks.report('甲群', 'hand'))
        self.assertNotIn('完成。', b.tasks.report('乙群', 'boss'))
        self.assertNotIn('完成。', b.tasks.report('甲群', 'other'))

    def test_different_giver_cannot_claim_a_group_receipt(self):
        for bad in ({'by': R.giver('K', '跟K的私聊')}, {'user': 'official'}, {'to': 'Mac小黑'}):
            self.assertFalse(self.give(result={'state': '在干', 'id': 'q'} | bad)[0])
            self.assertEqual(self.b.tasks.jobs(), [])

    def test_malformed_receipt_fails_closed(self):
        self.assertFalse(self.give(result=1)[0])
        self.assertEqual(self.b.tasks.jobs(), [])

    def test_join_keeps_original_sender_and_multiple_boxes(self):
        self.give()
        first, = self.b.tasks.jobs()
        joined = {'state': '并进去了', 'joined': first['id']}
        how, w = self.give('boss', after=first['id'], result=joined)
        now, = self.b.tasks.jobs()
        self.assertEqual((how, now['by'], now['box'], now['extra_boxes']), (T.JOINED, 'hand', first['box'], [w['route']['box']]))
        self.assertFalse(self.give(result=joined | {'joined': '未知私聊'})[0])
        self.assertEqual(self.b.tasks.jobs(), [now])

    def test_legacy_and_private_queues_remain_untouched(self):
        b = self.b
        old = {'id': '旧私聊', 'by': 'hand', 'group': '甲群', 'state': '干完', 'owed': 2, 'result': '历史私聊', 'at': datetime.now().isoformat()}
        A.write_json(b.tasks.path, [old, old | {'id': '私聊-K', 'group': '私聊-K', 'room': '1@chatroom'}])
        original = b.tasks.path.read_bytes()
        b._tell_finished()
        b.wx.send_at.assert_not_called()
        b.wx.send_private_file.assert_not_called()
        self.assertEqual(b.tasks.path.read_bytes(), original)
        self.assertNotIn('历史私聊', b.tasks.report('甲群', 'boss'))

    def test_hardlink_and_wrong_box_rejected(self):
        self.give()
        j = self.b.tasks.jobs()[0] | {'state': '干完'}
        file = R.BOX / j['box'] / '别人的.pdf'
        other = self.dir / '原件.pdf'
        other.write_bytes(b'of another person')
        os.link(other, file)
        with mock.patch.object(G.job_files, 'copy') as copy:
            self.assertFalse(R.copy_attachment(j, str(file), 0)[0])
            self.assertFalse(R.copy_attachment(j | {'box': 'a' * 32}, str(file), 0)[0])
            copy.assert_not_called()

    def test_same_second_different_group_and_voice(self):
        b = self.b
        row = {'time': datetime.now(), 'wxid': 'hand', 'text': '同一句'}
        self.assertNotEqual(group_talk.key(row | {'group': '甲群'}), group_talk.key(row | {'group': '乙群'}))
        msg = NS(own_text=' 已识别的语音 ', content='[语音]', sender='K')
        b._listen_from = mock.Mock(side_effect=AssertionError('不得重复听写'))
        self.assertTrue(b._hear(self.chat, msg))
        self.assertEqual(msg.content, '已识别的语音')
        b._listen_from.assert_not_called()

    def test_expected_ask_identity_and_official_legacy_shape(self):
        a = job_asks.Asks(str(self.dir / '假私聊.json'))
        a.asked('私聊-K', 'hand', {'id': '甲'})
        first = a.now['私聊-K', 'hand']
        a.asked('私聊-K', 'hand', {'id': '乙'})
        send = mock.Mock(return_value=True)
        self.assertEqual(a.answer('私聊-K', 'hand', 'yes', '行', send, expected=first), job_asks.GONE)
        send.assert_not_called()
        a = job_asks.Asks(a.path)
        a.fresh([{'id': '乙', 'job': '私活'}], [{'id': '私活', 'group': '私聊-K', 'by': 'hand'}])
        current = a.now['私聊-K', 'hand']
        self.assertEqual(a.answer('私聊-K', 'hand', 'yes', '行', send, expected=current), job_asks.DONE['yes'])
        send.assert_called_once_with('乙', True, False, '')


class Sequence(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.t = t = Town(d.name, {'enabled': True, 'names': {'hand': 'K', 'other': 'K'}, 'people': table.PEOPLE,
                                  'rooms': table.rooms(('甲群', '乙群'))})
        self.addCleanup(t.close)
        self.room = t.room('甲群')
        self.chat = NS(who='甲群', wxid=self.room, chat_type='group', SendMsg=lambda msg: self.out.append(msg) or True)
        self.out = []

    def add(self, speaker, text, kind='文本'):
        self.t.put(self.room, speaker, text, kind)
        row = self.t.rows[self.room][-1]
        row['key'] = 'key' + str(row['local_id'])
        return self.t.w._message(row, self.room)

    def test_images_and_supplements_in_queue_order(self):
        t = self.t
        first = self.add('hand', '<msg><img/></msg>', '图片')
        second = self.add('hand', '<msg><img/></msg>', '图片')
        caption = self.add('hand', '@小黑 帮我看这两张')
        more = self.add('hand', '还有第二列')
        other = self.add('other', '@小黑 后来的人')
        later = self.add('hand', '还有下一个话题')
        first.behind = lambda: [second, caption, more, other, later]
        t.b.agent.to_me = lambda *a: True
        t.b.agent_set.data['talk_minutes'] = 60
        t.b._to_me = lambda *a: True
        seen = []
        t.b.agent.answer = lambda ask, text, persona, recent: seen.append((ask, text, recent)) or '看完了'
        for m in (first, second, caption, more):
            t.b.message_handle_callback(m, self.chat)
        self.assertEqual((self.out, len(seen), t.errors), (['看完了'], 1, []))
        ask, prompt, recent = seen[0]
        self.assertEqual(list(ask.things), [first.thing, second.thing])
        self.assertEqual(ask.said, '@小黑 帮我看这两张\n还有第二列')
        self.assertEqual([m['id'] for m in ask.asking], [1, 2, 3, 4])
        self.assertEqual((recent, other.note, later.note), ([], {}, {}))
        self.assertNotIn('后来的人', prompt)
        self.assertIn('[图片 1]', prompt)
        self.assertIn('[图片 2]', prompt)
        w = t.b.tasks.take(ask, '示例项目甲', True, '查记录')
        t.b._picture_from = lambda *a: lambda m: (str(m['id']).encode(), True)
        t.b._tell_group = lambda g, text: True
        t.b._deliver(w)
        given, = t.given
        self.assertTrue(given['task'].startswith('@小黑 帮我看这两张\n还有第二列\n'))
        self.assertNotIn('后来的人', given['task'])
        self.assertNotIn('还有下一个话题', given['task'])
        self.assertEqual(given['task'].count('还有第二列'), 1)
        self.assertLess(given['task'].index('K：[图1]'), given['task'].index('K：[图2]'))

    def test_other_person_images_and_cross_room_references_are_not_part_of_turn(self):
        t = self.t
        self.add('other', '<msg><img/></msg>', '图片')
        m = self.add('hand', '<msg><img/></msg>', '图片')
        caption = self.add('hand', '@小黑 看看这个')
        m.behind = lambda: [caption]
        t.b._to_me = lambda *a: True
        def act(ask, *args):
            ask.job = t.b.tasks.take(ask, '示例项目甲', True, '核对')
            return ''
        t.b.agent.answer = act
        t.b._tell_group = lambda *a: True
        got = []
        t.b._picture_from = lambda *a: lambda row: (got.append(row['id']) or b'jpeg', True)
        with mock.patch.object(t.b, '_deliver', wraps=t.b._deliver) as deliver:
            with mock.patch.object(G, 'threading', NS(Thread=lambda target, args, **k: NS(start=lambda: target(*args)))):
                t.b.message_handle_callback(m, self.chat)
            deliver.assert_called_once()
        self.assertEqual(got, [m.id])
        t.w.find = lambda *a: {'room': '乙群@chatroom', 'kind': 'image', 'id': 1}
        with self.assertRaises(G.owner_media.NoMedia):
            t.b._things_from('甲群')('key1', None, None)
        self.assertEqual(got, [m.id])

    def test_not_awake_no_reply_or_batch(self):
        t = self.t
        m = self.add('hand', '<msg><img/></msg>', '图片')
        caption = self.add('hand', '还有这张')
        m.behind = lambda: [caption]
        t.b.agent.answer = mock.Mock()
        t.b._to_me = lambda *a: False
        t.b.message_handle_callback(m, self.chat)
        self.assertFalse(caption.note)
        t.b.agent.answer.assert_not_called()
        self.assertEqual((self.out, t.errors), ([], []))


if __name__ == '__main__':
    unittest.main()
