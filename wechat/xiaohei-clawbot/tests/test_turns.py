"""同一个私聊内排队、点头、任务来源和换绑。只用临时账号。"""
import threading
from datetime import datetime, timedelta
from unittest.mock import patch

from base import Case, until
from fake import MEMBER_C, MEMBER_D, PRIMARY, NAMES
from test_media import png, pictures, words
from test_official import A, B, G, K, F, PCM, assign, quote, voice

import agent_core
import chat
import ilink
import owner_media
import relay
import turns


class Batches(Case):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(turns, 'WAIT_IMAGE', .4))

    def test_different_polls_dedupe_order_and_isolation(self):
        h = self.go(A, B)
        red, blue = png('red'), png('blue')
        self.w.say(A, items=[self.w.image(red)], id=80, context='one')
        self.assertTrue(until(lambda: h.chats[PRIMARY].d['inbox']))
        self.w.say(B, '只给自己', id=80)
        self.w.say(A, items=[self.w.image(blue)], id=81, context='two')
        self.w.say(A, '对比这两张', id=82, context='three')
        self.w.say(A, items=[self.w.image(red)], id=80, context='stale')
        self.heard(A), self.heard(B)
        self.assertTrue(until(lambda: not h.chats[PRIMARY].d['inbox']))
        self.assertEqual(len(self.w.asked), 2)
        by = dict(self.w.asked)
        self.assertEqual(by[agent_core.AUNT], '只给自己')
        self.assertEqual(pictures(by[agent_core.OWNER]), [owner_media.jpeg(red),owner_media.jpeg(blue)])
        self.assertIn('对比这两张', words(by[agent_core.OWNER]))
        self.assertEqual(h.chats[PRIMARY].d['context'], 'three')
        self.assertEqual([r['id'] for r in h.chats[PRIMARY].rows() if not r['me']], ['80','81','82'])
        self.assertEqual(len(self.w.gets), 2)
        self.halt(h)
        self.go()
        self.hold(.25)
        self.assertEqual(len(self.w.asked), 2)

    def test_reply_queued_when_upgrading_cannot_use_old_voice_as_confirmation(self):
        h = self.go(A)
        self.w.say(A,'早')
        self.heard(A)
        self.halt(h)
        c = h.chats[PRIMARY]
        row = c._row(dict(item_list=[voice('可以')]), 'legacy')
        for k in ('single','mixed_confirm','standalone','voice'):
            row.pop(k,None)
        c.d['inbox'] = [row]
        c.save()
        self.go()
        self.assertIn('打字',self.heard(A,2)[1])
        self.assertEqual(len(self.w.asked),1)

    def test_busy_new_burst_and_its_own_followups(self):
        started, finish = threading.Event(), threading.Event()
        def brain(who, text):
            if text == '先问天气':
                started.set()
                finish.wait(3)
            return '回答'
        self.w.brain = brain
        c = self.go(A).chats[PRIMARY]
        self.w.say(A, '先问天气')
        self.assertTrue(started.wait(3))
        self.w.say(A, '算成本')
        self.w.say(A, '再加运费')
        self.w.say(A, items=[voice('也要加税')])
        self.w.say(A, '另一个问题')
        self.assertTrue(until(lambda: len(c.d['inbox']) == 5))
        finish.set()
        self.assertEqual(self.heard(A,3), ['回答']*3)
        self.assertEqual([x for _, x in self.w.asked], ['先问天气', '算成本\n再加运费\n[语音：也要加税]', '另一个问题'])

    def test_supplement_during_brain_only_sends_delta(self):
        started, finish = threading.Event(), threading.Event()
        def brain(who, said):
            if said == '统计示例':
                started.set()
                finish.wait(4)
                return '旧答'
            return '补完后的答'
        self.w.brain = brain
        c = self.go(A).chats[PRIMARY]
        self.w.say(A,'统计示例')
        self.assertTrue(started.wait(3))
        self.w.say(A,'再加成本')
        self.w.say(A,'以及税费')
        self.assertTrue(until(lambda: len(c.d['inbox']) == 3))
        finish.set()
        self.assertEqual(self.heard(A), ['旧答\n补完后的答'])
        self.assertEqual(len(self.w.asked),2)
        delta = self.w.asked[-1][1]
        self.assertIn('同一件事的补充', delta)
        self.assertIn('再加成本\n以及税费',delta)
        self.assertNotIn('统计示例',delta)
        self.assertEqual(self.w.given, [])

    def test_failed_supplement_does_not_swallow_previous_reply_or_picture(self):
        started, release = threading.Event(), threading.Event()
        h = self.go(A)
        seen = []
        def brain(cfg, said, who, offer):
            self.assertEqual(who, agent_core.OWNER)
            seen.append(said)
            if len(seen) == 1:
                started.set()
                release.wait(3)
                return '任务已收下。', [], None
            raise TimeoutError('模拟补充超时')
        with patch.object(agent_core, 'ask_brain', brain):
            self.w.say(A,items=[self.w.image(png('red'))])
            self.w.say(A,'照这张整理一下')
            self.assertTrue(started.wait(3))
            self.w.say(A,'补充：按月份分')
            self.assertTrue(until(lambda:len(h.chats[PRIMARY].d['inbox'])==3))
            release.set()
            answer, = self.heard(A)
        self.assertIn('任务已收下', answer)
        self.assertIn('补充的部分没答完', answer)
        self.assertEqual(len(seen),2)
        self.assertEqual(len(pictures(seen[0])),1)
        self.assertNotIn('照这张整理', words(seen[1]))
        self.assertFalse(self.w.given)

    def test_bad_image_between_valid_images_keeps_order_and_caption(self):
        self.go(A)
        for content in (png('red'), b'broken', png('blue')):
            self.w.say(A, items=[self.w.image(content)])
        self.w.say(A,'一起对比')
        self.heard(A)
        (_, seen), = self.w.asked
        self.assertEqual(pictures(seen),[owner_media.jpeg(png('red')),owner_media.jpeg(png('blue'))])
        self.assertIn('一起对比', words(seen))
        self.assertIn('没读出来', words(seen))

    def test_late_give_never_repeats_job_or_masks_success(self):
        entered, release = threading.Event(), threading.Event()
        self.think = lambda *_: assign()
        h = self.go(G)
        original = h.tasks.give
        def give(*args):
            result = original(*args)
            entered.set()
            release.wait(3)
            return result
        h.tasks.give = give
        self.w.say(G,'查示例')
        self.assertTrue(entered.wait(3))
        self.w.say(G,'补充：再加一列')
        self.assertTrue(until(lambda: len(h.chats[MEMBER_C].d['inbox']) == 2))
        release.set()
        answer, = self.heard(G)
        self.assertIn('我去看看。', answer)
        self.assertIn('没追加',answer)
        self.assertTrue(until(lambda: not h.chats[MEMBER_C].d['inbox']))
        self.assertEqual(len(self.w.given),1)

    def test_agent_shows_all_images_and_dispatches_once(self):
        self.think = lambda *_: assign()
        h = self.go(G, K)
        colors = ['red', 'blue', 'green']
        for n, color in enumerate(colors):
            self.w.say(G, items=[self.w.image(png(color))], id=100+n)
        self.w.say(G, items=[voice('对比一下这三张')])
        self.assertEqual(self.heard(G), ['我去看看。'])
        self.assertEqual(len(self.w.given),1)
        self.assertEqual(len(self.model.seen),1)
        shown = self.model.seen[0][-1]['content']
        self.assertLess(shown.index('[图片 1]'), shown.index('[图片 2]'))
        self.assertLess(shown.index('[图片 3]'), shown.index('对比一下'))
        self.assertEqual(self.w.given[0]['task'].count('对比一下这三张'), 1)
        self.assertEqual([p.read_bytes() for p in sorted(self.box.glob('活-*/*.jpg'))], [owner_media.jpeg(png(c)) for c in colors])
        self.assertFalse(self.w.to(K))
        self.assertEqual(len(h.tasks.jobs()), 1)

    def test_voice_fallback_classified_before_join(self):
        self.go(A)
        self.w.hear = '对比这两张'
        for color in ('green','red'):
            self.w.say(A, items=[self.w.image(png(color))])
        self.w.say(A, items=[voice(media=self.w.media(PCM), encode_type=1, sample_rate=16000, bits_per_sample=16)])
        self.assertEqual(len(self.heard(A, seconds=12)), 1)
        self.assertEqual((len(self.w.asked), len(self.w.listened)), (1,1))
        self.assertEqual(len(pictures(self.w.asked[0][1])), 2)
        self.assertIn('[语音：对比这两张]', words(self.w.asked[0][1]))
        self.w.hear = '可以'
        self.w.say(A,items=[self.w.image(png())])
        self.w.say(A,items=[voice(media=self.w.media(PCM), encode_type=1, sample_rate=16000, bits_per_sample=16)])
        self.assertIn('打字', self.heard(A, 3, seconds=20)[2])
        self.assertEqual(len(self.w.asked),2)
        self.assertNotIn('可以', words(self.w.asked[-1][1]))

    def test_supplement_during_analysis_not_a_second_job_or_future_data(self):
        start, release = threading.Event(), threading.Event()
        def think(said, *_):
            if '第一份' in said:
                start.set()
                release.wait(3)
                return assign()
            return '另答'
        self.think = think
        c = self.go(G).chats[MEMBER_C]
        self.w.say(G,'查第一份')
        self.assertTrue(start.wait(3))
        self.w.say(G,'再加成本')
        self.w.say(G,'以及运费')
        self.w.say(G,'明天提醒我看另一个订单')
        self.w.say(G,'去青叶群带句话：别带进任务')
        self.assertTrue(until(lambda: len(c.d['inbox']) == 5))
        release.set()
        self.assertEqual(self.heard(G,3), ['我去看看。','另答',relay.DENIED])
        job, = self.w.given
        for text in ('查第一份','再加成本','以及运费'):
            self.assertEqual(job['task'].count(text),1)
        self.assertNotIn('另一个订单',job['task'])
        self.assertNotIn('别带进任务',job['task'])

    def test_attachment_inflight_accepts_only_same_turn(self):
        start, release = threading.Event(), threading.Event()
        h = self.go(A)
        old = h.media.open
        def open_it(*a):
            start.set()
            release.wait(3)
            return old(*a)
        h.media.open = open_it
        self.w.say(A,items=[self.w.image(png())])
        self.assertTrue(start.wait(3))
        self.w.say(A,items=[self.w.image(png('blue'))])
        self.w.say(A,'一起比较')
        self.assertTrue(until(lambda: len(h.chats[PRIMARY].d['inbox']) == 3))
        release.set()
        self.heard(A)
        self.assertEqual(len(self.w.asked),1)
        self.assertEqual(len(pictures(self.w.asked[0][1])),2)
        self.assertIn('一起比较', words(self.w.asked[0][1]))

    def test_boundaries_and_no_fake_approval(self):
        h = self.go(A)
        c = h.chats[PRIMARY]
        def row(*items, session_id='one'):
            return c._row(dict(item_list=list(items), session_id=session_id),'1')
        image = row(self.w.image(png()))
        self.assertEqual(turns.size([image,dict(image,pending='刚收到的问题')], True),1)
        for r in [row(ilink.text_item(t)) for t in ('/status', '可以的', '同意', '取消', '点头', '准了', '确认发送', '小黑，都可以', '请派活', '去青叶群说：示例', '明天提醒我', '另外一件')] + [
                row(voice('以后都可以')), row(quote('一起看',title='历史')), row(self.w.file('图.txt',b'f')), row(voice('同意'),ilink.text_item('可以')), row(self.w.image(png()),session_id='two')]:
            self.assertEqual(turns.size([image,r,image], True),1,r['own'])
        self.w.say(A,items=[self.w.image(png())])
        self.w.say(A,'确认发送')
        self.w.say(A,'把刚才的结果发到青叶群')
        self.assertEqual(self.heard(A,3)[1:], [relay.NO, relay.OFF])
        self.assertEqual(len(self.w.asked),1)

    def test_interrupted_batch_only_one_recovery_and_no_replay(self):
        h = self.go(G)
        self.w.say(G,'你好')
        self.heard(G)
        self.halt(h)
        c = h.chats[MEMBER_C]
        c.d['inbox'] = [dict(id=str(n), own='合成', started=True, turn='1', late=False) for n in (1,2,3)]
        c.save()
        self.go()
        self.assertIn('没答完', self.heard(G,2)[-1])
        self.hold(.25)
        self.assertEqual(len(self.w.to(G)),2)
        self.assertFalse(self.model.seen or self.w.given)

    def test_binding_change_while_thinking_drops_old_answer(self):
        started, release = threading.Event(), threading.Event()
        def think(said,*_):
            if '旧内容' in said:
                started.set()
                release.wait(4)
                return assign()
            return '只答新号'
        self.think = think
        h = self.go(G)
        self.w.say(G, '旧内容', id=7)
        self.assertTrue(started.wait(3))
        self.bind(G, user='新号', token='new', bot='new-bot')
        self.w.queue['new'].append({'message_id':7,'from_user_id':'新号','context_token':'c','item_list':[ilink.text_item('新内容')]})
        self.assertTrue(until(lambda: h.chats[MEMBER_C].d['user'] == '新号'))
        release.set()
        self.assertTrue(until(lambda: self.w.sent))
        self.assertEqual([(to,text) for _,to,text,_ in self.w.sent], [('新号','只答新号')])
        self.assertFalse(self.w.given)


class PrivateRoutes(Case):
    def test_all_five_and_notices_even_with_group_active(self):
        self.panel = True
        h = self.go(*NAMES)
        for name in NAMES:
            self.w.say(name,'早')
        for name in NAMES:
            self.assertEqual(len(self.heard(name)),1)
        item = dict(id='n1',text='只给一人',to=agent_core.AUNT)
        self.w.notices = [item,item,dict(id='n2',text='旧版没有 to'),dict(id='skip',text='不该出现',group_id='群')]
        self.assertTrue(until(lambda: len(self.w.done) == 2))
        self.assertEqual(sorted(self.w.done), ['n1','n2'])
        self.assertEqual(self.w.to(A)[1:],['旧版没有 to'])
        self.assertEqual(self.w.to(B)[1:],['只给一人'])
        self.assertEqual([len(self.w.to(n)) for n in (G,K,F)], [1]*3)
        self.assertEqual(set(self.w.beats),{'0'})
        self.assertFalse(any(c.d['out'] for c in h.chats.values()))

    def test_new_account_cannot_take_old_notices_or_reminders(self):
        h = self.go(A, G)
        old = h.chats[MEMBER_C]
        self.assertTrue(until(lambda: old.d['user']))
        at = (datetime.now()+timedelta(minutes=5)).strftime('%Y-%m-%d %H:%M')
        r = h.reminders.add(old.group,MEMBER_C,G,at,'旧提醒')
        self.w.notices = [dict(id='old', text='旧通知')]
        self.assertTrue(until(lambda: h.chats[PRIMARY].has('通知 old')))
        for i, name in enumerate((A,G)):
            token = f'new{i}'
            self.bind(name,user='新账号'+name,bot='新绑定'+name,token=token)
            self.w.queue[token].append(dict(message_id=10,from_user_id='新账号'+name,context_token='c',item_list=[ilink.text_item('新话')]))
        self.assertTrue(until(lambda: len(self.w.sent)>=2))
        self.assertFalse(h.reminders.of(old.group))
        with self.assertRaises(agent_core.Refuse):
            h.reminders.change(old.group,r['id'],MEMBER_C,False,text='改')
        with patch.object(h.reminders, 'take_due',return_value=([r],[])):
            h.check_reminders()
            h.check_notices()
            self.hold(.25)
        self.assertFalse(self.w.done)
        self.assertNotIn('旧',str(self.w.sent))
        self.assertFalse(h.chats[PRIMARY].d['out'])

    def test_media_cache_is_bound_to_official_identity(self):
        h = self.go(A,B)
        item = self.w.image(png())
        self.w.say(A, items=[item,ilink.text_item('看看')])
        self.heard(A)
        self.w.files.clear()
        self.w.say(B, items=[item,ilink.text_item('看看')])
        self.heard(B)
        self.assertEqual(len(pictures(self.w.asked[0][1])),1)
        self.assertFalse(pictures(self.w.asked[1][1]))
        self.assertIn('没取下来',words(self.w.asked[1][1]))
        self.assertNotEqual(h.chats[PRIMARY].rows()[0]['thing'],h.chats[NAMES[B]].rows()[0]['thing'])

    def test_group_task_and_wrong_person_never_become_private(self):
        self.think = lambda *_: assign()
        h = self.go(G,K)
        self.w.say(G, '查测试')
        self.heard(G)
        self.think = lambda *_:'普通回复'
        self.w.waiting = [dict(id='g', job='unrelated', what='群里问的', at=1),
                          dict(id='unknown',job='j1',what='来源不明',at=1),
                          dict(id='mix',job='j1',what='群里问的',at=1,by=self.w.given[0]['by'],room='test@chatroom'),
                          dict(id='bad', job='j1', what='其他渠道', at=2, by={'who':'群里的人','place':'群聊','name':G})]
        self.hold(.4)
        self.assertEqual(len(self.w.to(G)),1)
        self.assertFalse(h.asks.now)
        self.w.jobs['j1'].update(state='干完',result='不能进私聊',by={'who':'群里的人','name':G,'place':'一个群'})
        self.assertTrue(until(lambda: len(self.w.to(G))>1))
        self.assertNotIn('不能进私聊',str(self.w.sent))
        self.assertNotIn('不能进私聊',h.tasks.report(h.chats[MEMBER_C].group,MEMBER_C))
        self.assertFalse(self.w.to(K) or self.w.answers)

    def test_exact_question_only_one_answer_and_no_voice(self):
        self.think = lambda *_: assign()
        h = self.go(G,K)
        self.w.say(G,'查测试')
        self.heard(G)
        self.think = lambda *_:'普通答'
        q = dict(id='a', job='j1', what='第一问', at=1, by=self.w.given[0]['by'])
        self.w.waiting = [q, dict(q,id='b',what='第二问',at=2)]
        self.assertIn('第一问',self.heard(G,2)[1])
        c = h.chats[MEMBER_C]
        qid = until(lambda: next((r['id'] for r in c.rows() if r.get('question')),None))
        self.w.say(K, '小黑，可以')
        self.w.say(G,items=[voice('可以')])
        self.w.say(G,items=[quote('可以',title='我停下来了，要你点头',svr_id='假的')])
        self.w.say(G,items=[ilink.text_item('可以'),self.w.image(png())])
        self.w.say(G,items=[voice(media=self.w.media(PCM), encode_type=1, sample_rate=16000, bits_per_sample=16)])
        self.heard(G,6)
        self.assertFalse(self.w.answers)
        self.w.say(G,items=[quote('不行',svr_id=qid)],id=111)
        self.w.say(G,items=[quote('不行',svr_id=qid)],id=111)
        self.assertTrue(until(lambda: any('第二问' in t for t in self.w.to(G))))
        self.w.say(G,items=[quote('可以',svr_id=qid)])
        self.hold(.35)
        self.assertEqual([(a['id'],a['ok']) for a in self.w.answers],[('a',False)])
        self.w.say(G,'小黑，可以')
        self.assertTrue(until(lambda: len(self.w.answers)==2))
        self.assertEqual([(a['id'],a['ok']) for a in self.w.answers],[('a',False),('b',True)])
        self.assertEqual(len(self.w.given),1)

    def test_reused_question_id_cannot_approve_new_task(self):
        self.think = lambda *_: assign()
        h = self.go(G)
        self.w.say(G,'查问题')
        self.heard(G)
        self.think = lambda *_: '这不是点头'
        c = h.chats[MEMBER_C]
        first = dict(id='same', job='j1', why='测试', what='第一次', at=1, by=self.w.given[0]['by'])
        self.w.waiting = [first]
        self.heard(G,2)
        previous = until(lambda:next((r['id'] for r in c.rows() if r.get('question')),None))
        self.w.waiting = [dict(first, at=2, what='第二次')]
        self.assertIn('第二次',self.heard(G,3)[2])
        self.w.say(G,items=[quote('可以',svr_id=previous)])
        self.assertEqual(self.heard(G,4)[3],'这不是点头')
        self.assertFalse(self.w.answers)
        self.w.say(G, '小黑，不行')
        self.assertTrue(until(lambda:len(self.w.answers)==1))
        self.assertFalse(self.w.answers[0]['ok'])

    def test_revoked_queued_win_result_does_not_upload(self):
        self.think = lambda *_: assign()
        h = self.go(G)
        self.w.say(G,'做文件')
        self.heard(G)
        c = h.chats[MEMBER_C]
        c.d['closed'] = True
        f = self.conf.with_name('示例.txt')
        f.write_text('不该进新号')
        self.w.jobs['j1'].update(state='干完',result=f'原来的结果\n发文件：{f}')
        self.assertTrue(until(lambda:c.has('活 j1')))
        h.set.people[MEMBER_C] = dict(h.set.people[MEMBER_C],can=['assign'])
        c.d['closed'] = False
        c.flush()
        self.assertFalse(self.w.uploads or c.d['out'])
        self.assertEqual(len(self.w.to(G)),1)

    def test_reminders_bound_to_author_and_group(self):
        h = self.go(G,K)
        self.w.say(K, '早')
        self.heard(K)
        k = h.chats[MEMBER_D]
        at = (datetime.now()-timedelta(seconds=5)).isoformat()
        r = dict(action='say', due=at, id=1, by=MEMBER_C, by_name=G, text='错人', group=k.group)
        with patch.object(h.reminders,'take_due',return_value=([r,dict(r,id=2,group='真群'),dict(r,id=3,by=MEMBER_D,by_name=K,text='给自己的')], [])):
            h.check_reminders()
            self.assertEqual(self.heard(K,2)[1:], ['⏰ 提醒：给自己的'])
            self.hold(.15)
        self.assertFalse(self.w.to(G))
        self.assertFalse(any('错人' in str(c.d) for c in h.chats.values()))


class Ten(Case):
    def test_hint_before_the_limit(self):
        """他开口一次只收十条：第九条带上一句提醒，只说一遍；他一回话，重新数。"""
        c = self.go(A).chats[PRIMARY]
        self.w.say(A, '早')
        self.heard(A)
        for n in range(11):
            c.say(f'第{n}件干完了', f'话 {n}')
        got = self.heard(A, 10)
        self.assertEqual(len(got), 10)
        self.assertEqual(len(c.d['out']), 2)
        self.assertEqual([i for i, t in enumerate(got, 1) if chat.NEARLY.strip() in t], [9])
        self.assertNotIn('连着发十条', str([r['own'] for r in c.rows()]))
        self.w.say(A, '好')
        self.assertEqual(len(self.heard(A, 13)), 13)
        self.assertTrue(until(lambda: c.d['used'] == 3))
        self.assertFalse(c.d['nearly'])
        self.assertFalse(c.d['out'])
        c.say('又干完一件', '话 又')
        self.assertNotIn('连着发十条', self.heard(A, 14)[-1])
