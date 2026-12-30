"""离线实走官方收件、假微信发送、工作通知和重启，全部身份、内容、回执为合成数据。"""
import json
import re
import time
from datetime import datetime
from unittest.mock import patch

from base import Case, until
from ilink import text_item
from fake import PRIMARY, SECONDARY, MEMBER_E, TOK
import agent_core
import friend_relay
import ilink
import official_private as official
import private_updates
import relay
import smalltalk

ASK = "给好友「示例戊」带句话：下午带把伞。"
RULES = relay.MEMORY_HEADER + "\n" + relay.PRIVATE_HEADER


class BoundCase(Case):
    def setUp(self):
        super().setUp()
        self.h = self.go("甲号", "乙号", "示例戊")
        self.a, self.l, self.f = [self.h.chats[k] for k in (PRIMARY, SECONDARY, MEMBER_E)]
        self.assertTrue(until(lambda: all(c.state == "通着" for c in (self.a, self.l, self.f))))
        for c in (self.a, self.l, self.f):
            with c.lock:
                c.d.update(context="已开口"+c.name, private_bound=official.identity(c))
                c.save()
        self.rule = patch.object(self.h.agent, "now", return_value=RULES)
        self.rules = self.rule.start()
        self.addCleanup(self.rule.stop)
        self.w.brain = lambda *_: "知道了。"

    def ask(self, words=ASK):
        self.w.say("甲号", words)
        self.assertTrue(until(lambda: self.a.friend_pending is not None or self.w.to("甲号")))
        self.assertTrue(until(lambda: not self.a.d["inbox"]))
        # 模拟来信取整到毫秒，确认消息的时间必须晚于预览成功时间。
        pending = self.a.friend_pending
        if pending is not None:
            self.assertTrue(until(lambda: int(time.time() * 1000) > int(pending.start * 1000)))
        shown = self.w.to("甲号")[-1]
        self.assertIn("收件人是「示例戊」", shown)
        self.assertIn("下午带把伞。", shown)
        return re.search(r"回“([0-9]{6})”", shown)[1]


class OfficialPrivate(BoundCase):
    def test_send_only_on_next_explicit_confirmation(self):
        code = self.ask()
        self.assertEqual(self.w.to("示例戊"), [])
        self.w.say("甲号", code, id=3023)
        self.assertIn("已发到", self.heard("甲号", 2)[1])
        self.w.say("甲号", code, id=3023)
        self.w.say("甲号", code)
        self.heard("甲号", 3)
        self.assertEqual(self.w.to("示例戊"), ["下午带把伞。"])
        self.assertEqual(self.w.sent[1], (TOK["示例戊"], "示例戊@im.wechat", "下午带把伞。", "已开口示例戊"))
        self.assertEqual(self.f.d["used"], 1)
        self.assertEqual(self.rules.call_count, 2)
        self.assertEqual(self.rules.call_args.args, (agent_core.OWNER, relay.FRIEND_RULES))
        self.assertFalse(self.w.asked or self.w.given or self.f.d["out"] or self.a.rows())
        self.assertNotIn(code, str(self.f.d))

    def test_interrupted_or_quoted(self):
        code = self.ask()
        self.w.say("甲号", items=[{**ilink.text_item(code), "ref_msg":{"title":"引用"}}])
        self.heard("甲号", 2)
        self.w.say("甲号", code)
        self.heard("甲号", 3)
        self.assertFalse(self.w.asked or self.w.to("示例戊") or self.a.friend_pending)

    def test_unauthorized_foreign_or_old(self):
        self.w.say("乙号", ASK)
        self.assertEqual(self.heard("乙号"), [friend_relay.DENIED])
        self.w.say("甲号", ASK, forwarded=True)
        self.w.say("甲号", ASK, ago=250)
        self.w.say("甲号", "给好友「这里没人」发微信：问好。")
        self.assertEqual(self.heard("甲号", 3), [friend_relay.NO, friend_relay.NO, official.UNBOUND])
        self.assertFalse(self.w.asked or self.w.to("示例戊") or self.a.friend_pending)

    def test_change_privacy_before_confirm(self):
        code = self.ask()
        self.rules.return_value = RULES + "\n- 带把伞"
        self.w.say("甲号", code)
        self.heard("甲号", 2)
        self.assertFalse(self.w.asked or self.w.to("示例戊") or self.a.friend_pending)

    def test_changed_binding(self):
        code = self.ask()
        self.bind("示例戊", user="换绑")
        self.w.say("甲号", code)
        self.heard("甲号", 2)
        self.assertFalse(self.w.to("示例戊") or self.a.friend_pending)

    def test_budget_no_queue(self):
        self.f.d["used"] = 10
        self.w.say("甲号", ASK)
        self.assertEqual(self.heard("甲号"), [official.UNAVAILABLE])
        self.assertFalse(self.f.d["out"] or self.w.to("示例戊") or self.a.friend_pending)

    def test_loss_is_not_retried(self):
        code = self.ask()
        self.w.refuse.add(self.f.d["context"])
        self.w.say("甲号", code)
        self.heard("甲号", 2)
        self.h.flush()
        self.assertTrue(self.f.d["closed"])
        self.assertFalse(self.f.d["out"] or self.w.to("示例戊") or self.a.friend_pending)
        self.assertEqual(len([x for x in self.w.tried if x["to_user_id"] == self.f.d["user"]]), 1)

    def test_progress_owner_only(self):
        self.w.say("甲号", "帮我对一下昨天的数")
        self.heard("甲号")
        self.assertTrue(until(lambda: not self.a.d["inbox"]))
        self.assertGreater(self.a.card_until, time.monotonic())
        item = dict(id="123abc", at=datetime.fromtimestamp(time.time()-180).isoformat(),
                    project="报表", minutes=3, step="正在核对。")
        self.a.card_after = 0
        with patch.object(self.h.tasks, "_call", return_value=dict(active=True, cards=[item])):
            private_updates.check_progress(self.h, time)
            self.a.card_after = 0
            private_updates.check_progress(self.h, time)
        self.assertEqual(len(self.w.to("甲号")), 2)
        self.assertTrue(self.w.to("甲号")[1].startswith("【任务进度】"))
        self.assertEqual(self.a.d["used"], 2)
        self.assertFalse(self.w.to("乙号") or self.a.d["out"])

    def test_smalltalk_one_no_repeat(self):
        (self.home / "允许主动闲聊").touch()
        now = time.time()
        state = smalltalk.state(self.l, now)
        state["due"] = now - 2
        self.l.polled = time.monotonic()
        with patch.object(smalltalk, "daytime", return_value=True):
            self.h.port.greet()
            self.h.port.greet()
        self.assertTrue(state["waiting"])
        self.assertIn(self.w.to("乙号")[0], smalltalk.LINES)
        self.assertEqual(len(self.w.to("乙号")), 1)
        self.assertEqual(self.l.d["used"], 1)
        self.assertFalse(self.l.d["out"] or self.w.asked)

    def test_stop_stays_until_new_direct_text(self):
        self.w.say("乙号", "小黑你太烦了")
        self.heard("乙号")
        s = self.l.d["smalltalk"]
        self.assertTrue(s["stopped"])
        for kw in ({"forwarded": True}, {"ago": 121}, {"items":[dict(type=3, voice_item={"text":"可以主动找我聊天了"})]},
                   {"items":[dict(ilink.text_item("可以主动找我聊天了"), ref_msg={"title":"转述"})]}):
            self.w.say("乙号", "可以主动找我聊天了", **kw)
        self.heard("乙号", 5)
        self.assertTrue(s["stopped"])
        self.w.say("乙号", "可以主动找我聊天了")
        self.heard("乙号", 6)
        self.assertFalse(s["stopped"])

    def test_short_paragraphs_cost_one(self):
        sentence = "一路都很顺利，到了以后我先去找你。"
        self.a.say(sentence * 20, "通知 假")
        self.assertEqual(len(self.w.to("甲号")), 1)
        self.assertIn("\n", self.w.to("甲号")[0])
        self.assertEqual(self.w.to("甲号")[0].replace("\n", ""), sentence*20)

    def test_ignored_card_does_not_trigger_chat_or_confirm(self):
        code = self.ask()
        self.w.say("甲号", items=[dict(type=99, record_item={"text":code})])
        self.assertIn("分条", self.heard("甲号", 2)[1])
        self.w.say("甲号", code)
        self.heard("甲号", 3)
        self.assertFalse(self.w.asked or self.w.to("示例戊"))

    def test_timed_out(self):
        code = self.ask()
        from dataclasses import replace
        self.a.friend_pending = replace(self.a.friend_pending, expires=time.monotonic()-1)
        self.w.say("甲号", code)
        self.heard("甲号", 2)
        self.assertFalse(self.w.asked or self.w.to("示例戊") or self.a.friend_pending)

    def test_reboot_does_not_restore_authority(self):
        code = self.ask()
        self.halt(self.h)
        self.h = self.go()
        self.w.say("甲号", code)
        self.heard("甲号", 2)
        self.assertFalse(self.w.to("示例戊") or self.w.asked)

    def test_interruption_cancels_without_blocking_new_work(self):
        code = self.ask()
        self.w.say("甲号", "下午几点走")
        self.heard("甲号", 2)
        self.w.say("甲号", code)
        self.heard("甲号", 3)
        self.assertEqual(len(self.w.asked), 1)
        self.assertFalse(self.w.to("示例戊") or self.a.friend_pending)

    def test_friend_failure_no_retry_even_if_receipt_lost(self):
        code = self.ask()
        send = self.h.net.send
        def lose(login, *args, **kw):
            sent = send(login, *args, **kw)
            if login == self.f._session:
                raise ilink.Offline("假回执丢失")
            return sent
        with patch.object(self.h.net, "send", side_effect=lose):
            self.w.say("甲号", code)
            self.assertEqual(self.heard("甲号", 2)[1], friend_relay.UNSURE)
            self.h.flush()
        self.assertEqual(self.w.to("示例戊"), ["下午带把伞。"])
        self.assertFalse(self.f.d["out"] or self.a.friend_pending)

    def test_proactive_reserves_room_for_real_work(self):
        (self.home / "允许主动闲聊").touch()
        self.l.d["used"] = 8
        s = smalltalk.state(self.l, time.time())
        s["due"] = time.time() - 1
        self.l.polled = time.monotonic()
        with patch.object(smalltalk, "daytime", return_value=True):
            self.h.port.greet()
        self.assertFalse(self.w.to("乙号") or self.l.d["out"] or s["waiting"])

    def test_stopped_silences_only_casual_checkins(self):
        self.w.say("乙号", "别再主动找我了。")
        self.heard("乙号")
        s = self.l.d["smalltalk"]
        self.assertTrue(s["stopped"])
        self.w.say("乙号", "在吗")
        self.assertEqual(self.heard("乙号", 2)[1], "知道了。")
        self.assertTrue(s["stopped"])

    def test_replies_are_paced_separately(self):
        self.a.say("一路平安。"*40, "回 1")
        self.a.say("路上慢点。"*40, "回 2")
        self.f.say("我在。", "回 3")
        self.assertEqual(len(self.w.to("甲号")), 1)
        self.assertEqual(self.w.to("示例戊"), ["我在。"])
        self.a.last_long = time.monotonic() - 1
        self.assertEqual(len(self.heard("甲号", 2)), 2)

    def test_nested_forward_and_missing_source_cannot_authorize(self):
        code = self.ask()
        self.w.say("甲号", items=[dict(type=1, text_item={"text":code, "forward_info":{}})])
        self.heard("甲号", 2)
        self.w.say("甲号", items=[dict(ilink.text_item(ASK), ref_msg={})])
        self.heard("甲号", 3)
        self.assertFalse(self.w.asked or self.w.to("示例戊") or self.a.friend_pending)

    def test_reply_to_greeting_can_stop_but_not_resume(self):
        for words in ("小黑你太烦了", "可以主动找我聊天了"):
            self.w.say("乙号", items=[dict(ilink.text_item(words), ref_msg={"title":"问好"})])
        self.heard("乙号", 2)
        self.assertTrue(self.l.d["smalltalk"]["stopped"])

    def test_quote_of_preview_never_reaches_model(self):
        self.ask()
        shown = self.w.to("甲号")[0]
        self.w.say("甲号", items=[dict(ilink.text_item("发吧"), ref_msg={"title":shown})])
        self.heard("甲号", 2)
        self.assertFalse(self.w.asked or self.w.to("示例戊"))

    def test_no_authority_on_rebind(self):
        self.f.d.pop("private_bound")
        self.w.say("甲号", ASK)
        self.assertEqual(self.heard("甲号"), [official.UNBOUND])
        self.assertFalse(self.w.to("示例戊") or self.a.friend_pending)


A,F = '甲号','示例戊'


class PreviewChecks(BoundCase):
    def refused(self, transform):
        code = self.ask()
        self.w.say(A, **transform(code))
        self.assertTrue(until(lambda: int(self.a.d['buf'])>=2 and not self.a.d['inbox']))
        self.assertFalse(self.a.friend_pending or self.w.asked)
        self.assertFalse(self.w.to(F), '假收件人收到了投递')

    def test_mixed_record(self):
        self.refused(lambda x: dict(items=[dict(text_item(x),record_item={'text':'合并'})]))

    def test_unknown_record_info(self):
        self.refused(lambda x: dict(items=[dict(text_item(x),record_info={'item_count': 1})]))

    def test_wrong_bot(self):
        self.refused(lambda x:dict(text=x, to_user_id='ERROR-OTHER-BOT'))

    def test_incomplete(self):
        self.refused(lambda x:dict(text=x,message_state=1,items=[dict(text_item(x),is_completed=False)]))

    def test_broken_ref(self):
        self.refused(lambda x:dict(items=[dict(text_item(x),ref_msg={})]))

    def test_bad_id(self):
        self.refused(lambda x:dict(text=x,id='  '))

    def test_preview_missing_receipt(self):
        original = self.w.ilink
        def blank(h, what, q, body):
            if what=='sendmessage' and '发送原文' in str(body):
                return {}
            return original(h,what,q,body)
        with patch.object(self.w,'ilink', side_effect=blank):
            self.w.say(A,ASK)
            self.assertTrue(until(lambda: self.a.d['seen'] and not self.a.d['inbox']))
            self.assertFalse(self.a.friend_pending,'没有回执仍建确认')

    def test_repeat_code(self):
        with patch.object(official.secrets, 'randbelow', return_value=123456):
            first=self.ask()
            self.w.say(A,ASK.replace('下午带把伞。','第二条。'))
            self.assertTrue(until(lambda: len(self.w.to(A))>=2 and not self.a.d['inbox']))
            self.w.say(A,first)
            self.heard(A,3)
            self.assertFalse(self.w.to(F),'旧码可确认新内容')

    def test_duplicate_binding_sender(self):
        self.bind('乙号', bot=self.a.d['bot'])
        self.l.login()
        self.w.say(A,ASK)
        self.assertTrue(until(lambda: self.a.d['seen'] and not self.a.d['inbox']))
        self.assertFalse(self.a.friend_pending,'源bot与其他绑定重复，仍可发起')

    def test_wrong_sender(self):
        code=self.ask()
        self.w.say(A,code,sender='other')
        self.assertTrue(until(lambda: int(self.a.d['buf']) >= 2))
        self.assertFalse(self.w.to(F))

    def test_wrong_target_after_preview(self):
        code=self.ask()
        self.f.d['private_bound']=[]
        self.w.say(A,code)
        self.heard(A,2)
        self.assertFalse(self.w.to(F))

    def test_intervening_message_same_batch(self):
        code=self.ask()
        with self.w.lock:
            self.w.say(A,"取消")
            self.w.say(A,code)
        self.heard(A,3)
        self.assertFalse(self.w.to(F))

    def test_wrong_sequence(self):
        self.w.say(A,ASK,seq=5)
        self.assertTrue(until(lambda: self.a.friend_pending and not self.a.d['inbox']))
        self.w.say(A,self.a.friend_pending.code,seq=3)
        self.heard(A,2)
        self.assertFalse(self.w.to(F),'服务端顺序倒退仍投递')

    def test_target_after_login_change_back(self):
        code=self.ask()
        self.bind(F, user='NEWUSER')
        self.f.login()
        self.bind(F)
        self.f.login()
        self.w.say(F,'换绑再回来')
        self.assertTrue(until(lambda: self.f.d['context'] and not self.f.d['inbox']))
        before=list(self.w.to(F))
        self.w.say(A,code)
        self.heard(A,2)
        self.assertEqual(self.w.to(F),before,'换绑再绑回后旧预览仍有效')

    def test_quoted_preview_excerpt(self):
        code=self.ask()
        preview=self.w.to(A)[0]
        excerpt=preview.split("——原文结束")[0]
        self.w.say(A,items=[dict(text_item('这个行吗'),ref_msg={'title':excerpt})])
        self.heard(A,2)
        self.assertFalse("带把伞" in str(self.w.asked),'预览摘录到了假模型')

    def test_quoted_preview_code(self):
        code=self.ask()
        preview=self.w.to(A)[0]
        excerpt=preview.split("——原文结束——")[-1]
        self.w.say(A,items=[dict(text_item('这个行吗'),ref_msg={'title':excerpt})])
        self.heard(A,2)
        self.assertFalse(code in str(self.w.asked),'预览六码到了假模型')

    def test_target_missing_receipt(self):
        code=self.ask()
        original = self.w.ilink
        def blank(h, what, q, body):
            if what=='sendmessage' and body['msg'].get('to_user_id')==self.f.d['user']:
                return {}
            return original(h,what,q,body)
        with patch.object(self.w,'ilink', side_effect=blank):
            self.w.say(A,code)
            self.assertTrue(until(lambda: len(self.w.to(A))>1 and not self.a.d['inbox']))
            self.assertFalse(self.w.to(F))
            self.assertFalse('已发到' in self.w.to(A)[-1],'对方无回执仍报告发出')

    def test_reply_after_trailing_spaces(self):
        self.refused(lambda x:dict(text=x+"  "))

    def test_mixed_receipt_and_reuse(self):
        first=self.ask()
        with patch.object(official.secrets,'randbelow', return_value=int(first)):
            self.w.say(A,ASK.replace('下午带把伞。','另一条。'))
            self.assertTrue(until(lambda:len(self.w.to(A))>=2 and not self.a.d['inbox']))
            self.w.say(A,first)
            self.heard(A,3)
            self.assertFalse(self.w.to(F),'旧码能确认新内容')

    def test_missing_receipt_and_old_code(self):
        first=self.ask()
        original = self.w.ilink
        def blank(h, what, q, body):
            if what=='sendmessage' and '发送原文' in str(body):
                return {}
            return original(h,what,q,body)
        with patch.object(self.w,'ilink', side_effect=blank), patch.object(official.secrets,'randbelow', return_value=int(first)):
            self.w.say(A,ASK.replace('下午带把伞。','未预览的另一条。'))
            self.assertTrue(until(lambda: int(self.a.d['buf'])>=2 and not self.a.d['inbox']))
            self.assertEqual(self.w.to(A)[1:], [friend_relay.NO])
            self.assertFalse(self.a.friend_pending)
            self.w.say(A,first)
            self.heard(A,3)
            self.assertFalse(self.w.to(F),'未预览投递')

    def test_ret_zero_without_preview_id(self):
        original = self.w.ilink
        def blank(h, what, q, body):
            response=original(h,what,q,body)
            if what=='sendmessage' and '发送原文' in str(body):
                return {"ret":0}
            return response
        with patch.object(self.w,'ilink', side_effect=blank), patch.object(official.secrets,'randbelow',return_value=409213):
            self.w.say(A,ASK)
            self.assertTrue(until(lambda: len(self.w.to(A))>=2 and not self.a.d["inbox"]))
            self.assertEqual(self.w.to(A)[1],official.PREVIEW_UNKNOWN)
            self.assertFalse(self.a.friend_pending)
            self.assertEqual(self.a.d["used"],2)
            self.w.say(A,"409213")
            self.assertTrue(until(lambda: len(self.w.to(A))==3 and not self.a.d["inbox"]))
            self.h.flush()
            self.assertFalse(self.w.to(F) or self.w.asked or self.a.d["out"])

    def test_preview_id_after_restart(self):
        self.ask()
        key=self.a.d["friend_previews"][-1]
        self.halt(self.h)
        self.h=self.go()
        self.w.say(A,items=[dict(text_item("真的吗"),ref_msg={"svr_id":key,"title":"下午带把伞。"})])
        self.heard(A,2)
        self.assertFalse(self.w.asked or self.w.to(F))

    def test_binding_changed_during_rule_check(self):
        code=self.ask()
        def switched(*a):
            self.bind(A,user="changed")
            return RULES
        self.rules.side_effect=switched
        self.w.say(A,code)
        self.assertTrue(until(lambda:self.rules.call_count==2 and not self.a.d["inbox"]))
        self.assertFalse(self.w.to(F))

    def test_order_number_is_not_a_command(self):
        self.w.say(A,'核一下订单123456的日期')
        self.heard(A)
        self.assertEqual(len(self.w.asked),1)
        self.assertFalse(self.w.to(F) or self.a.friend_pending)

    def test_code_in_sentence_stays_private(self):
        code=self.ask()
        self.w.say(A,'这个'+code+'对吗')
        self.heard(A,2)
        self.assertFalse(self.w.asked or self.w.to(F) or self.a.friend_pending)

    def test_same_bot_file_before_reload(self):
        self.bind('乙号',bot=self.a.d['bot'])
        self.assertFalse(official.verified(self.a))

    def test_final_source_recheck(self):
        code=self.ask()
        original=official.send_once
        def revoke(c,*args,**kwargs):
            if c is self.f:
                self.a.d['private_revoked']=True
            return original(c,*args,**kwargs)
        with patch.object(official,'send_once',side_effect=revoke):
            self.w.say(A,code)
            self.heard(A,2)
        self.assertFalse(self.w.to(F) or self.a.friend_pending or self.w.asked)


class GreetingChecks(Case):
    def setUp(self):
        super().setUp()
        self.h=self.go("乙号")
        self.l=self.h.chats[SECONDARY]
        self.w.brain=lambda *_: "好的。"
        self.assertTrue(until(lambda: self.l.state=="通着" and self.l._session))
        with self.l.lock:
            self.l.d.update(context='fake',private_bound=official.identity(self.l))
            self.s=smalltalk.state(self.l,time.time())
            self.l.save()

    def receive(self,text,**kw):
        uid=self.w.say("乙号",text,**kw)
        self.assertTrue(until(lambda: str(uid) in self.l.d['seen'] and not self.l.d['inbox']))
        self.assertEqual(json.loads(self.l.file.read_text())['smalltalk']['stopped'], self.s['stopped'])

    def setup_greet(self):
        (self.home/"允许主动闲聊").touch()
        self.s.update(due=time.time()-1)
        self.l.polled=time.monotonic()

    def tick(self):
        with patch.object(smalltalk,'daytime',return_value=True):
            self.h.port.greet()

    def test_quote_my_own_stop(self):
        self.s.update(waiting=True)
        self.receive('',items=[dict(ilink.text_item('小黑你太烦了，别再找我了'),ref_msg={'title':smalltalk.LINES[0]})])
        self.assertTrue(self.s['stopped'])

    def test_quote_stop_not_from_me(self):
        self.receive('',items=[dict(ilink.text_item('知道了'),ref_msg={'title':'别打扰我'})])
        self.assertFalse(self.s['stopped'])

    def test_explicit_decline(self):
        self.s.update(waiting=True)
        self.receive('别再主动闲聊了')
        self.assertTrue(self.s['stopped'],f"waiting={self.s['waiting']}")

    def test_complaint(self):
        self.s.update(waiting=True)
        self.receive('你今天怎么这么烦')
        self.assertTrue(self.s['stopped'])

    def test_multi_text_with_confirmation(self):
        self.receive('',items=[ilink.text_item('好'),ilink.text_item('你太烦了，别再找我了')])
        self.assertTrue(self.s['stopped'])

    def test_fresh_voice(self):
        self.receive('',items=[dict(type=3,voice_item={'text':'别再找我了'})])
        self.assertTrue(self.s['stopped'])

    def test_delayed_voice_without_text(self):
        with patch.object(self.h.media,'voice',return_value='别再找我了') as listen:
            self.receive('',items=[dict(type=3,voice_item={})],ago=620)
            self.assertTrue(self.s['stopped'], f'calls={listen.call_count}')

    def test_forged_recovery(self):
        self.s.update(stopped=True)
        self.receive('可以主动找我聊天了',to_user_id='wrong-bot')
        self.assertTrue(self.s['stopped'])

    def test_missing_state_stays_off(self):
        with self.l.lock:
            del self.l.d['smalltalk']
        self.w.say("乙号","你好")
        self.assertTrue(until(lambda:self.l.d["seen"] and not self.l.d["inbox"]))
        self.assertTrue(self.l.d.get("smalltalk",{}).get("stopped",True))

    def test_in_flight_prior_to_port(self):
        self.setup_greet()
        send=self.h.port.send
        def before(*args,**kw):
            self.w.say('乙号','不要打扰我')
            self.assertTrue(until(lambda: self.s['stopped']))
            return send(*args,**kw)
        with patch.object(self.h.port,'send',side_effect=before):
            self.tick()
        self.assertTrue(self.s['stopped'])
        self.assertFalse(set(self.w.to('乙号')).intersection(smalltalk.LINES))

    def test_rebind_before_port(self):
        self.setup_greet()
        send=self.h.port.send
        def before(*args,**kw):
            self.bind("乙号",user="new")
            return send(*args,**kw)
        with patch.object(self.h.port,'send',side_effect=before):
            self.tick()
        self.assertFalse(self.w.sent)

    def test_lost_receipt(self):
        self.setup_greet()
        send=self.h.net.send
        def unknown(*args,**kw):
            send(*args,**kw)
            raise ilink.Offline('lost')
        with patch.object(self.h.net,'send',side_effect=unknown):
            self.tick()
            self.tick()
        self.assertEqual(len(self.w.sent),1)
        self.assertTrue(self.s['waiting'])
        self.assertFalse(self.l.d["out"])
        self.assertEqual(self.l.d['used'],1)

    def test_old_sent_history_not_copied_after_rebind(self):
        self.setup_greet()
        original=self.h.port.send
        def swap(*a):
            status=original(*a)
            self.assertEqual(status,'sent')
            self.bind('乙号', user='new')
            self.l.login()
            return status
        with patch.object(self.h.port, 'send', side_effect=swap):
            self.tick()
        self.assertEqual(self.l.d['user'], 'new')
        self.assertEqual(len(self.w.sent), 1)
        self.assertEqual(len(self.l.d['rows']), 0)

    def test_bound_change_requires_reverification_even_after_return(self):
        self.setup_greet()
        self.bind('乙号', user='other')
        self.l.login()
        self.bind('乙号')
        self.l.login()
        with self.l.lock:
            self.l.d.update(context='fake')
        self.tick()
        self.assertEqual(len(self.w.sent),0)

    def test_bad_stop_timestamp(self):
        m={'message_id':3000,'message_type':1,'from_user_id':self.l.d['user'],
           'create_time_ms':'oops','item_list':[ilink.text_item('别来找我了')]}
        self.l.take({'msgs':[m]}, self.l._session)
        self.assertTrue(self.s['stopped'])

    def test_inflight_stop_no_restore(self):
        self.setup_greet()
        send=self.h.net.send
        def greet_first(*args,**kw):
            result=send(*args,**kw)
            self.w.say('乙号','别再主动来找我了')
            self.assertTrue(until(lambda: self.s['stopped']))
            return result
        with patch.object(self.h.net,'send',side_effect=greet_first):
            self.tick()
        self.assertTrue(self.s['stopped'])
        self.assertFalse(self.s['waiting'])

    def test_restart_does_not_let_pre_restart_text_resume(self):
        self.s.update(stopped=True,stopped_at=time.time()-90)
        self.l.save()
        self.halt(self.h)
        self.h=self.go()
        self.l=self.h.chats[SECONDARY]
        self.s=self.l.d['smalltalk']
        self.receive('可以主动找我聊天了',ago=55)
        self.assertTrue(self.s['stopped'])

    def test_stop_at_final_check(self):
        self.setup_greet()
        original = official.send_once
        def stop(*args, **kwargs):
            with self.l.lock:
                self.s.update(stopped=True, waiting=False)
                self.l.save()
            return original(*args, **kwargs)
        with patch.object(official,'send_once', side_effect=stop):
            self.tick()
        self.assertTrue(self.s['stopped'])
        self.assertFalse(self.w.sent or self.l.d['out'])


class UpdateChecks(Case):
    def setUp(self):
        super().setUp()
        self.w.brain = lambda *_: "知道了。"
        self.h = self.go("甲号")
        self.a = self.h.chats[PRIMARY]
        self.assertTrue(until(lambda:self.a.state=="通着"))
        with self.a.lock:
            self.a.d.update(context="fake", private_bound=official.identity(self.a))
            self.a.save()

    def progress(self):
        self.a.card_after = 0
        card = dict(id="12abcf", at=datetime.fromtimestamp(time.time()-180).isoformat(),
                    project="测试", minutes=3, step="正在核对。")
        with patch.object(self.h.tasks, "_call", return_value=dict(active=True, cards=[card])):
            private_updates.check_progress(self.h, time)

    def test_binding_change_should_not_receive_owner_progress(self):
        self.bind("甲号",user="change@im.wechat",bot="new")
        self.a.login()
        self.assertNotEqual(self.a.d["private_bound"], official.identity(self.a))
        self.w.say("甲号","测试",sender="change@im.wechat")
        self.assertTrue(until(lambda: self.w.to("甲号") and not self.a.d["inbox"]))
        self.assertGreater(self.a.card_until,time.monotonic())
        self.progress()
        self.assertFalse(any(text.startswith("【任务进度】") and to=="change@im.wechat" for tok,to,text,ctx in self.w.sent), "换绑后仍向新账号发出了甲号的进展")

    def test_old_record_cannot_refresh_budget(self):
        with self.a.lock:
            self.a.d.update(used=10, closed=True)
        self.w.say("甲号",items=[dict(type=99,record_item={"text":"测试"})],ago=3600)
        self.assertTrue(until(lambda:self.a.d["seen"] and not self.a.d["inbox"]))
        self.assertEqual(self.a.d["used"], 10, "一小时前合并记录触发清额度并回复")

    def test_old_record_cannot_release_real_queue(self):
        with self.a.lock:
            self.a.d.update(used=10, closed=True)
            self.a.d["win_jobs"]={"fake":dict(by=self.a.wxid,user=self.a.d["user"],project="示例")}
        self.a.say("积压消息","活 fake")
        self.assertEqual(len(self.a.d["out"]),1)
        self.w.say("甲号",items=[dict(type=99,record_item={"text":"测试"})],ago=3600)
        self.assertTrue(until(lambda:self.a.d["seen"] and not self.a.d["inbox"]))
        self.assertEqual((len(self.a.d["out"]),self.a.d["used"],len(self.w.sent)),(1,10,0),"旧记录不应释放积压消息并回复")

    def test_first_reply_after_budget_full(self):
        with self.a.lock:
            self.a.d.update(used=10)
            self.a.d["win_jobs"]={str(n):dict(by=self.a.wxid,user=self.a.d["user"],project="示例") for n in range(10)}
        for num in range(10):
            self.a.say("任务结果"+str(num),"活 "+str(num))
        self.assertFalse(self.w.sent)
        self.w.say("甲号","新说的话")
        self.assertTrue(until(lambda:self.a.d["seen"] and not self.a.d["inbox"]))
        self.assertLessEqual(len(self.w.sent),10)
        self.assertTrue(any("知道了。" in t for t in self.w.to("甲号")), "十份积压任务耗尽全部额度，新回复一直滞留")

    def test_timeout_is_not_a_poll_success(self):
        send=self.h.net.call
        def timeout(base,path,*a,**kw):
            if path.endswith("/getupdates"):
                raise ilink.requests.ReadTimeout("假收件超时")
            return send(base,path,*a,**kw)
        with patch.object(self.h.net,'call',side_effect=timeout):
            self.hold(.4)
            self.a.heard = 0
            self.assertTrue(until(lambda:self.a.heard>0 or self.a.state!="通着",seconds=2.6))
            self.assertFalse(official.online(self.a),"收件仅读超时仍许可临时发送")

    def test_lost_response_dedup_budget_restart(self):
        self.w.say("甲号", "正常输入")
        self.assertTrue(until(lambda: self.w.to("甲号") and not self.a.d["inbox"]))
        self.a.d.update(used=8)
        self.progress()
        self.assertEqual(len(self.w.to("甲号")),1)
        self.a.d.update(used=7)
        send = self.h.net.send
        def lose(*a, **k):
            send(*a, **k)
            raise ilink.Offline("假丢回执")
        with patch.object(self.h.net, "send", side_effect=lose):
            self.progress()
            self.progress()
        self.assertEqual(len(self.w.to("甲号")),2)
        self.assertEqual(self.a.d["used"], 8)
        self.assertFalse(self.a.d["out"])
        self.halt(self.h)
        self.h = self.go()
        self.a = self.h.chats[PRIMARY]
        self.assertTrue(until(lambda:self.a.state=="通着"))
        self.w.say("甲号","新输入")
        self.assertTrue(until(lambda: len(self.w.to("甲号"))==3 and not self.a.d["inbox"]))
        self.progress()
        self.assertEqual(len(self.w.to("甲号")),3)

    def test_quote_only_should_not_enable_owner_progress(self):
        self.w.say("甲号", items=[dict(type=1, text_item={"text":"看看"}, forwarded=True)])
        self.assertTrue(until(lambda:self.w.to("甲号") and not self.a.d["inbox"]))
        self.assertEqual(self.a.card_until,0,"条目级转发仍能开启任务进展")


    def test_near_limit_addendum_kept_in_size(self):
        self.a.d.update(used=8)
        self.a.say('a'*1500,"回 1")
        self.assertLessEqual(len(self.w.to("甲号")[0]),1500)

    def test_unverified_notification_state_should_yield(self):
        self.w.say("甲号","测一轮")
        self.assertTrue(until(lambda: self.w.to("甲号") and not self.a.d["inbox"]))
        with self.a.lock:
            self.a.polled = time.monotonic()-150
            self.progress()
        self.assertEqual(len(self.w.to("甲号")),1,"通知超过两分钟未取到仍发进展")
