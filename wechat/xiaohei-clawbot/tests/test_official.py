"""只用本机假微信、假小助手和临时文件。慢操作用事件控制，不连真实 CDN、模型或听写。"""
import hashlib
import io
import os
import threading
import time
import wave
from pathlib import Path
from unittest.mock import patch

from base import Case, until
from fake import MEMBER_C, PRIMARY, TOK
from test_media import pictures, png, words

import ilink
import job_files
import mac_delivery
import media
import relay
import reply_progress as rp
from wx_common import progress_label

A, B, G, K, F = '甲号', '乙号', '示例丙', 'Demo', '示例戊'
MP4 = b'\0\0\0\x18ftypisom\0\0\x02\0isommp42\0\0\0\x0cmdatdata'
SILK = b'\x02#!SILK_V3\x03\0abc'
PCM = b'\x01\0' * 1600


def voice(text='', **more):
    return {'type': 3, 'voice_item': {'text': text, **more}}


def quote(text, **ref):
    return {**ilink.text_item(text), 'ref_msg': ref}


def assign(project='示例项目甲'):
    return 'assign_task', {'project': project, 'kind': '查', 'reply': '我去看看。', 'gist': '查示例'}


class Signals(Case):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(rp, 'RENEW', .06))
        self.enterContext(patch.object(rp, 'SLOW', .07))
        self.w.tickets = {TOK[n]: '只给' + n for n in (G, K, A, B)}

    def statuses(self, name):
        return [d['status'] for tok, d in self.w.typing if tok == TOK[name]]

    def test_cache_renew_cancel_and_failure(self):
        def think(*_):
            time.sleep(.23)
            raise ValueError('合成异常')
        self.think = think
        self.go(G, K)
        for n in range(2):
            for name in (G, K):
                self.w.say(name, '问一句', context=f'c{n}-{name}')
            for name in (G, K):
                self.assertIn('没弄成', self.heard(name, n+1)[-1])
                self.assertTrue(until(lambda: self.statuses(name).count(2) == n+1))
        for name in (G, K):
            config, = [body for what, tok, body, _ in self.w.calls if what == 'getconfig' and tok == TOK[name]]
            self.assertEqual(config, {'ilink_user_id': name+'@im.wechat', 'context_token': 'c0-'+name, 'base_info': ilink.BASE})
            self.assertGreaterEqual(self.statuses(name).count(1), 4)
            self.assertEqual(self.statuses(name)[-1], 2)
            for tok, body in self.w.typing:
                if tok == TOK[name]:
                    self.assertEqual(body, {'ilink_user_id': name+'@im.wechat', 'typing_ticket': '只给'+name, 'status': body['status'], 'base_info': ilink.BASE})
        self.assertFalse(self.w.progress)

    def test_slow_config_does_not_block_or_start_after_text(self):
        entered, release = threading.Event(), threading.Event()
        h = self.go(A)
        def slow(*_):
            entered.set()
            release.wait(4)
            return {'ret': 0, 'typing_ticket': '旧的'}
        h.net.getconfig = slow
        self.w.brain = lambda *_: '好了' if entered.wait(2) else '没开始'
        self.w.say(A, '一')
        try:
            self.assertEqual(self.heard(A, seconds=2), ['好了'])
            self.assertTrue(until(lambda: not h.chats[PRIMARY].d['inbox']))
        finally:
            release.set()
        self.hold(.12)
        self.assertFalse(self.w.typing)

    def test_no_ticket_and_backoff(self):
        h = self.go(G)
        seen = []
        def fail(login, context):
            seen.append(context)
            raise ilink.Stale('仅状态接口过期')
        h.net.getconfig = fail
        for n in range(2):
            self.w.say(G, '一', context='c'+str(n))
            self.assertEqual(self.heard(G, n+1), ['嗯，我在。']*(n+1))
        self.assertEqual((seen, self.w.typing, h.chats[MEMBER_C].dead), (['c0'], [], ''))
        self.assertFalse(h.chats[MEMBER_C].d['closed'])

    def test_missing_context_never_borrows_old_status_context(self):
        h = self.slow_read()
        self.w.say(G,items=[self.w.file('合成.txt',b'hello')],context='first')
        self.heard(G)
        self.assertTrue(until(lambda: len(self.w.progress)==2 and 2 in self.statuses(G)))
        before = list(self.statuses(G))
        msg = dict(self.w.queue[TOK[G]][0],message_id='none',context_token='')
        self.w.queue[TOK[G]].append(msg)
        self.heard(G,2)
        self.assertTrue(until(lambda: not h.chats[MEMBER_C].d['inbox']))
        self.assertEqual((self.statuses(G),len(self.w.progress)),(before,2))

    def test_new_login_does_not_reuse_ticket(self):
        self.think = lambda *_: time.sleep(.13) or '答'
        h = self.go(G)
        self.w.say(G, '一')
        self.assertTrue(until(lambda: 2 in self.statuses(G)))
        self.w.tickets['new'] = '新票'
        self.bind(G, bot='新 bot', token='new')
        self.w.queue['new'].append(dict(self.w.queue[TOK[G]][0], message_id='fresh', context_token='new-c'))
        self.assertTrue(until(lambda: any(tok == 'new' and d['status'] == 2 for tok, d in self.w.typing)))
        self.assertEqual({b['typing_ticket'] for t, b in self.w.typing if t == 'new'}, {'新票'})
        self.assertNotIn('新票', str(h.chats[MEMBER_C].d))

    def slow_read(self):
        self.think = lambda said, tools, out: '看过了' if out else ('look', {'numbers':[1], 'question':'私有参数 XYZ-123'})
        h = self.go(G)
        old = h.media.open
        def slow(*args):
            time.sleep(.22)
            return old(*args)
        h.media.open = slow
        return h

    def test_paired_tool_and_no_sensitive_data(self):
        h = self.slow_read()
        self.w.say(G, items=[self.w.file('绝密资料.txt', b'XYZ-123')], context='c')
        self.assertEqual(self.heard(G), ['看过了'])
        self.assertTrue(until(lambda: len(self.w.progress) == 2))
        a, b = [msg for _, msg in self.w.progress]
        self.assertEqual((a['run_id'], b['run_id']), (b['run_id'], self.w.tried[0]['run_id']))
        self.assertNotEqual(a['client_id'], b['client_id'])
        start, result = a['item_list'][0], b['item_list'][0]
        self.assertEqual((start['type'], start['is_completed'], result['type'], result['is_completed']), (11, False, 12, True))
        self.assertGreaterEqual(result['create_time_ms'], start['create_time_ms'])
        first = start['tool_call_start_item']
        self.assertEqual(first, {'tool_call_id':first['tool_call_id'], 'tool_name':progress_label('read')})
        self.assertEqual(result['tool_call_result_item'], dict(first, status='completed'))
        for msg in (a, b):
            self.assertEqual((msg['to_user_id'],msg['context_token'],msg['message_type'],msg['message_state']), (G+'@im.wechat','c',2,2))
            for bad in ('XYZ-123','绝密资料', '私有参数', self.tmp.name, '看过了'):
                self.assertNotIn(bad, str(msg))
        self.assertTrue(until(lambda: not h.chats[MEMBER_C].d['out'] and not h.chats[MEMBER_C].d['inbox']))
        self.assertNotIn('tool_call', str(h.chats[MEMBER_C].d))

    def test_three_errors_open_only_this_turn_next_turn_recovers(self):
        h = self.go(A)
        original = h.media.open
        def slow(*args):
            time.sleep(.18)
            return original(*args)
        h.media.open = slow
        self.w.brain = lambda *_: '看过了'
        self.w.progress_ret = -2
        self.w.say(A, items=[self.w.image(png()) for _ in range(5)])
        self.assertEqual(self.heard(A), ['看过了'])
        self.assertEqual([m['item_list'][0]['type'] for _,m in self.w.progress], [11]*3)
        self.assertFalse(h.chats[PRIMARY].d['closed'] or h.chats[PRIMARY].again)
        self.w.progress_ret = 0
        self.w.say(A, items=[self.w.file('下一回.txt',b'hello')])
        self.assertEqual(self.heard(A,2), ['看过了']*2)
        self.assertTrue(until(lambda: len(self.w.progress)==5))
        self.assertEqual([m['item_list'][0]['type'] for _,m in self.w.progress[3:]], [11,12])
        self.assertNotEqual(self.w.progress[0][1]['run_id'], self.w.progress[-1][1]['run_id'])

    def test_late_progress_never_reuses_context(self):
        h = self.slow_read()
        self.w.say(G, items=[self.w.file('合成.txt', b'test')], context='old')
        self.assertTrue(until(lambda: self.w.progress))
        self.think = lambda *_: '新话'
        self.w.say(G, '新问题', context='new')
        self.assertTrue(until(lambda: h.chats[MEMBER_C].d['context'] == 'new'))
        self.heard(G, 2)
        self.assertEqual([m['item_list'][0]['type'] for _, m in self.w.progress], [11])
        self.assertEqual([m['context_token'] for m in self.w.tried], ['new', 'new'])

    def test_tool_error_reports_failure_without_error_text(self):
        h = self.go(A)
        def broken(*args):
            time.sleep(.18)
            raise ValueError('不可公开的内容')
        h.media.open = broken
        self.w.say(A,items=[self.w.file('秘密.txt',b'private')])
        self.heard(A)
        self.assertTrue(until(lambda: len(self.w.progress)==2))
        result = self.w.progress[-1][1]['item_list'][0]['tool_call_result_item']
        self.assertEqual(result['status'], 'failed')
        self.assertNotIn('不可公开',str(self.w.progress))
        self.assertNotIn('秘密',str(self.w.progress))

    def test_short_tool_and_slow_plain_chat_are_silent(self):
        self.enterContext(patch.object(rp, 'SLOW', .35))
        self.think = lambda said, tools, out: '答' if out else ('list_reminders', {})
        self.w.brain = lambda *_: time.sleep(.45) or '答'
        self.go(G, A)
        for n in (G, A):
            self.w.say(n, '在吗')
            self.assertEqual(self.heard(n), ['答'])
        self.assertFalse(self.w.progress)

    def test_stalled_progress_cannot_block_or_repeat_give(self):
        h = self.go(G)
        self.think = lambda *_: assign()
        original, send = h.tasks.give, h.net.send
        entered, release = threading.Event(), threading.Event()
        def delayed(*args):
            entered.wait(2)
            return original(*args)
        def blocked(login, ctx, item, *args, **kwargs):
            if item['type'] == 11:
                entered.set()
                release.wait(4)
                raise ilink.Offline('超时')
            return send(login, ctx, item, *args, **kwargs)
        h.net.send, h.tasks.give = blocked, delayed
        try:
            self.w.say(G, '查示例')
            self.assertEqual(self.heard(G, seconds=2), ['我去看看。'])
            self.assertTrue(entered.is_set())
        finally:
            release.set()
        self.assertTrue(until(lambda: not h.chats[MEMBER_C].d['inbox']))
        h.flush()
        self.assertEqual((len(self.w.given), len(self.w.tried)), (1, 1))


class AudioQuote(Case):
    def test_text_priority_silk_and_temporary_cleanup(self):
        self.go(A)
        source = self.w.media(SILK, hexed=False)
        self.w.say(A, items=[voice('  现成的字  ', media=source)])
        self.heard(A)
        self.assertEqual((self.w.gets, self.w.listened), ([], []))
        self.assertEqual(self.w.asked[-1][1], '[语音：现成的字]')
        paths = []
        def decode(path):
            paths.append(path)
            self.assertEqual(path.read_bytes(), SILK)
            return PCM
        with patch.object(media, '_silk', decode):
            self.w.say(A, items=[voice(media=source, encode_type=6)])
            self.heard(A, 2)
        self.assertEqual(self.w.asked[-1][1], '[语音：录音里说的话]')
        self.assertEqual((len(self.w.gets), len(self.w.listened)), (1, 1))
        with wave.open(io.BytesIO(self.w.listened[0])) as w:
            self.assertEqual((w.getnchannels(),w.getsampwidth(),w.getframerate(),w.readframes(1600)), (1,2,16000,PCM))
        self.assertFalse(paths[0].parent.exists())
        self.assertFalse(list(self.box.rglob('*')))
        self.assertNotIn(source['aes_key'], str(self.hubs[0].chats[PRIMARY].d))

    def test_existing_wsl_decoder_with_synthetic_frames(self):
        # 不是录音；仅检验本机可执行文件、UNC 路径、采样率和假听写。没有依赖时不假装测过。
        if not media.SILKDEC.is_file() or not Path('/usr/bin/wslpath').is_file():
            self.skipTest('没有项目原有的 WSL 解码器')
        self.go(A)
        raw = b'\x02#!SILK_V3' + (b'\x06\0'+bytes(6))*5
        self.w.say(A,items=[voice(media=self.w.media(raw),encode_type=6)])
        self.heard(A, seconds=12)
        wav, = self.w.listened
        with wave.open(io.BytesIO(wav)) as w:
            self.assertEqual((w.getnchannels(),w.getframerate(),w.getsampwidth(),w.getnframes()),(1,16000,2,1600))
        self.assertIn('录音里说的话',self.w.asked[-1][1])

    def test_mixed_commands_all_five_are_not_approval(self):
        self.think = lambda *_: assign()
        h = self.go(A, B, G, K, F)
        for name in (A,B,G,K,F):
            for text in ('可以','都可以','同意','对','小黑，好的，执行吧'):
                self.w.say(name, items=[voice(text)])
            self.w.say(name, items=[ilink.text_item('派活做个报告'), voice('可以')])
            self.w.say(name, items=[ilink.text_item('同意'),ilink.text_item('派给项目')])
            self.w.say(name, items=[self.w.image(png()),ilink.text_item('都可以')])
            self.w.say(name, items=[ilink.text_item('派活查项目'),ilink.text_item('去青叶群说：合成话')])
            self.w.say(name,'派活查项目；去青叶群说：合成话')
        for name in (A,B,G,K,F):
            got = self.heard(name,10)
            self.assertEqual(len(got),10)
            self.assertTrue(all('打字' in s for s in got[:8]))
            self.assertEqual(got[8:], [relay.NO if name in (A,B) else relay.DENIED]*2)
        self.assertFalse(self.w.asked or self.model.seen or self.w.answers or self.w.given)
        self.assertFalse(any('合成话' in r['own'] for c in h.chats.values() for r in c.rows()))

    def test_voice_confirmation_and_relay_never_reach_model(self):
        h = self.go(A, B, K)
        self.w.hear = '可以'
        self.w.say(A, items=[voice(media=self.w.media(PCM), encode_type=1, sample_rate=16000, bits_per_sample=16)])
        self.w.say(B, items=[voice('小黑，都可以。')])
        self.w.say(K, items=[voice('同意执行')])
        for n in (A,B,K):
            self.assertIn('打字', self.heard(n)[-1])
        self.w.hear = '去青叶群带句话：仅用于测试'
        self.w.say(A, items=[voice(media=self.w.media(PCM), encode_type=1, sample_rate=16000, bits_per_sample=16)])
        self.assertEqual(self.heard(A, 2)[-1], relay.NO)
        self.assertFalse(any('仅用于测试' in r['text'] for r in h.chats[PRIMARY].rows()))
        self.assertEqual((self.w.asked, self.model.seen, self.w.answers, self.w.given), ([], [], [], []))

    def test_voice_failure_falls_back_without_retrying_or_losing_image(self):
        self.go(A)
        self.w.say(A, items=[self.w.image(png())])
        self.w.say(A, items=[voice(media=self.w.media(b'unknown'))])
        self.heard(A)
        self.assertEqual(len(pictures(self.w.asked[0][1])), 1)
        self.assertIn('没听清', words(self.w.asked[0][1]))
        self.assertFalse(self.w.listened)
        self.w.hear = ''
        self.w.say(A, items=[voice(media=self.w.media(PCM), encode_type=1, sample_rate=16000, bits_per_sample=16)])
        self.assertIn('没听清', self.heard(A, 2)[-1])
        self.assertEqual((len(self.w.asked),len(self.w.listened)), (1,1))

    def test_selection_with_md5_and_bad_selection_fallback(self):
        self.go(A, B)
        text = '从甲到乙，🍏从丙到丁，最后到戊'
        id = str(self.w.say(A, text))
        self.heard(A)
        part = dict(start='从', end='到', startindex=1, endindex=1, quotemd5=hashlib.md5('从丙到丁，最后到'.encode()).hexdigest())
        for n, (name, meta, want) in enumerate(((A,part,'从丙到丁，最后到'), (A,dict(part,quotemd5='bad'),text), (B,part,'引用的那句没取到'))):
            self.w.say(name, items=[quote('选哪句', svr_id=id, partial_text=meta)])
            self.heard(name, n+2 if name==A else 1)
            self.assertIn(want, self.w.asked[-1][1])
            if n != 1:
                self.assertNotIn('从甲到乙', self.w.asked[-1][1])

    def test_broken_historical_media_does_not_kill_the_listener(self):
        self.go(A)
        broken = {'type':4,'file_item':{'file_name':'历史.txt', 'media':'格式已变'}}
        self.w.say(A,items=[quote('这次看新图', message_item=broken),self.w.image(png())])
        self.w.say(A,'再问一句')
        self.heard(A,2)
        self.assertEqual(len(pictures(self.w.asked[0][1])), 1)
        self.assertIn('引用的附件没取到', words(self.w.asked[0][1]))
        self.assertEqual(self.w.asked[1][1], '再问一句')

    def test_expired_reference_does_not_replace_new_image(self):
        self.go(A)
        old = self.w.file('旧.txt', b'old')
        new = self.w.image(png('blue'))
        del self.w.files[old['file_item']['media']['encrypt_query_param']]
        self.w.say(A, items=[quote('这个看得见吗', svr_id='old', message_item=old), new])
        self.heard(A)
        got = self.w.asked[-1][1]
        self.assertEqual(len(pictures(got)), 1)
        for s in ('这个看得见吗','发来的这张图','引用的这个文件','没取下来'):
            self.assertIn(s, words(got))


class NativeVideo(Case):
    def setUp(self):
        super().setUp()
        self.root = Path(self.tmp.name) / '发他'
        self.root.mkdir()
        self.enterContext(patch.object(job_files, 'FOR_HIM', str(self.root)))

    def test_win_job_and_notice_native_and_quoted(self):
        path = self.root / '验收.MP4'
        path.write_bytes(MP4)
        self.think = lambda *_: assign()
        self.panel = True
        h = self.go(A, G)
        self.w.say(G, '做个示例')
        self.heard(G)
        self.w.jobs['j1'].update(state='干完', result=f'做好了。\n发文件：{path}')
        self.assertEqual(self.w.got(self.heard(G, 3)[2]), (5,'',MP4))
        self.w.say(A,'早')
        self.heard(A, 2)
        self.w.notices = [dict(id='movie', text='视频好了', file=str(path))]
        self.assertTrue(until(lambda: 'movie' in self.w.done))
        self.assertEqual(self.w.got(self.w.to(A)[-1]), (5,'',MP4))
        self.assertEqual([body['media_type'] for body in self.w.uploads.values()], [2,2])
        self.assertEqual(set(self.w.beats), {'0'})
        r = next(r for r in h.chats[PRIMARY].rows() if r['kind']=='video')
        self.assertEqual(h.media.get(r['things'][0]).read_bytes(), MP4)
        self.assertEqual(set(r['things'][0]['video_item']), {'video_size','media'})
        self.assertFalse(self.w.gets)

    def test_mac_delivery_real_cdn_wire_with_fake_data(self):
        box = Path(self.tmp.name) / '微信交件'
        box.mkdir(mode=0o700)
        self.enterContext(patch.object(mac_delivery, 'BOX', box))
        self.w.places[mac_delivery.MAC] = ['示例乙']
        self.think = lambda *_: assign('示例乙')
        old = self.w.peer
        def peer(do, args):
            got = old(do, args)
            if do == 'give':
                self.w.jobs['abcdef'] = self.w.jobs.pop('j1') | args | {'id':'abcdef'}
                got['ok']['id'] = 'abcdef'
            return got
        self.w.peer = peer
        self.go(F, G)
        self.w.say(F, '做视频')
        self.heard(F)
        lines = []
        for i in range(6):
            code = f'abcdef-{i:032x}'
            folder = box / code
            folder.mkdir(mode=0o700)
            (folder/'合成.mp4').write_bytes(MP4 if i != 1 else b'fake')
            lines.append('Mac交件：'+code)
        self.w.jobs['abcdef'].update(state='干完', result='\n'.join([*lines,'好了。']))
        got = self.heard(F, 7)
        self.assertEqual(got[:2], ['我去看看。', '好了。'])
        self.assertEqual([self.w.got(x) for x in got[2:6]], [(5,'',MP4)]*4)
        self.assertIn('不是可识别的 MP4', got[-1])
        self.assertIn('最多 5 个', got[-1])
        self.assertNotIn('abcdef-', str(got))
        self.assertEqual(self.w.to(G), [])
        self.assertEqual([body['media_type'] for body in self.w.uploads.values()], [2]*4)

    def test_invalid_size_type_path_and_staged_copy(self):
        h = self.go(A)
        p = self.root / '测试.mp4'
        for content in (b'fake', b'\0\0\0\x10ftypavif\0\0\0\0', b'\0\0\0\x40ftypisom'):
            p.write_bytes(content)
            self.assertIn('MP4', h.media.for_him(str(p))['text'])
        p.write_bytes(MP4)
        os.truncate(p, job_files.BYTES_MAX+1)
        self.assertIn('30MB', h.media.for_him(str(p))['text'])
        p.write_bytes(MP4)
        for link, target in ((self.root/'别名.mp4',p), (Path(self.tmp.name)/'外面.mp4',p)):
            link.symlink_to(target)
            self.assertIn('没发成', h.media.for_him(str(link))['text'])
        part = h.media.for_him(str(p))
        Path(part['path']).write_bytes(b'invalid')
        with self.assertRaises(ilink.NotSent):
            h.media.item(h.login(A), part)
        self.assertFalse(self.w.uploads)

    def test_incoming_video_still_downloads_and_opens(self):
        h = self.go(A)
        with patch.object(h.media, '_read', return_value=('合成视频说明', [png()])):
            self.w.say(A, items=[{'type':5,'video_item':{'media': self.w.media(MP4)}}])
            self.heard(A)
        self.assertEqual(next(self.box.glob('*/视频.mp4')).read_bytes(), MP4)
        self.assertIn('合成视频说明', words(self.w.asked[-1][1]))
        self.assertEqual(len(pictures(self.w.asked[-1][1])),1)
