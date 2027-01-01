# -*- coding: utf-8 -*-
"""把小黑接到微信机器人上：只接群聊、原群任务和群提醒。私聊与主动通知由官方进程独占。

WXBot 继承这里的 AgentMixin；怎么想、怎么用工具、谁能用什么，都在 agent_core.py。
"""
import json
import os
import re
import sys
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import cached_property
from threading import Timer

from openai import OpenAI

import agent_core
import agent_tasks
import bundle
import chat_files
import claude_api
import day_poster
import group_make
import group_memory
import group_persona
import group_talk
import group_route
from wx_common import GROUP_BEAT, batch_size, progress_label, voice_text
import job_asks
import job_files
import known_people
import owner_media
import owner_send
import pass_on
import read_file
import record_media
import relay
import resend
import send_turn
import sticker
import sticker_box
import voices
from logger import log
from plain_text import plain

NAME = '小黑'
CALL = re.compile(NAME + '(?![子屋板盒])')    # 小黑子、小黑屋、小黑板、小黑盒，说的不是它
HEY = re.compile(rf'(?:{NAME}|在吗|在么|在嘛|在不在|在不|人呢|出来|\W)+')    # 光叫了一声，没说事
RECENT_ROWS, PICTURE_WAIT, FILE_WAIT = 200, 45, 60      # 派活时往前翻多少句；等大图、文件的秒数
SLOW = 10                    # 秒：派活时图和文件收了这么久还没齐，先跟他说一声
LOOK_WAIT = 15               # 秒：自己看东西时等微信下大图、下文件、下视频，工具一分钟内要有结果，等不到就看小图、看封面
PAT_SECONDS = 60             # 一个会话里多久接一回拍一拍，连着拍的不接
NEXT_SECONDS = 60            # 光叫一声的，多久以内的下一句也算跟它说的
TALK_LINES = 20              # 没喊名字的，看最近多少句来判断是不是跟它说的
STALE_SECONDS = 60           # 没喊名字的，晾了这么久就不接了，话头早过去了。自己想、发、等限速耽误的不算
ANSWERS = job_asks.YES | job_asks.ALWAYS | job_asks.NO
NOT_IN_TRY = {"reminder", "assign", "send_picture", "send_voice", "at_all"}      # “/试”和到点自己去办的，这些一概不给
NOT_OPEN = "没能确认打开的是"             # wxauto_compat 打不开会话时的说法，这时候一个字都没打，可以放心再来
OPEN_AGAIN = (6, 20)                     # 秒：多半是有人正在电脑上用微信，等一等再试
POSTER_AGAIN = (30, 90)                  # 秒：群总结没写成，隔多久再来，一共三次
SEND_AGAIN = (4, 8)                      # 秒：群里的图和语音没发出去，隔多久再来，一共三次
PRESSED = "微信里都没有这条"             # wxauto_compat 按过回车、库里却没有时的说法：说不准发没发，不敢再来
UNSURE, NOT_SENT = "说不准发没发出去，看一眼上面有没有", "微信没发出去"
NOTICE_EVERY, NOTICE_RETRY = 5, 60      # 秒：群心跳和失败退避


def _uncertain(result):
    return isinstance(result, dict) and result.get("uncertain") is True


def _short(ex):
    return f"[{type(ex).__name__}] {str(ex)[:300]}"


class AgentMixin:
    _half, _half_path = {}, ""       # {哪一份: 发到第几条了}，拆成几条的断了只补剩下的；存在哪
    _beat_at, _beat_busy = 0, False
    _asks_at, _asks_busy = 0, False
    _lost_at, _lost_busy = 0, False
    _pats = {}                       # {会话: 上回接拍一拍是什么时候}，只整个换，不在原地改

    @cached_property
    def talk(self):
        return group_talk.Talk()

    @cached_property
    def box(self):
        return sticker_box.Box()

    @cached_property
    def voices(self):
        return voices.Voices()

    @cached_property
    def job_asks(self):
        return job_asks.Asks()

    def _configured_room(self, group):
        """只认配置里的唯一群编号。别拿昵称、白名单、旧私聊绑定猜。"""
        if not group or not self.config.group_switch or group not in self.config.group or not self.agent_set.on(group):
            return ''
        rooms = [r for r, conf in self.agent_set.data['rooms'].items() if conf.get('name') == group]
        return rooms[0] if len(rooms) == 1 and rooms[0].endswith('@chatroom') and not group_route.PRIVATE.search(group) else ''

    def _group_room(self, group):
        room = self._configured_room(group)
        # 监听建立后，热改配置不能把原群名指给另一个群，更不能没绑定就按昵称找人。
        bound = getattr(self, '_listened_rooms', None)
        return room if bound is None or bound.get(group) == room else ''

    def _group_text(self, group, text):
        """群里不能念内部任务号；只对本群账上确实存在的编号做处理。"""
        text = group_route.public(text)
        if isinstance(getattr(self, 'tasks', None), group_route.Tasks):
            for j in self.tasks.jobs():
                if j.get('group') == group and j.get('id') and j['id'] in text:
                    text = group_route.public(text, j['id'])
        return text

    def _in_group(self, chat):
        return bool(getattr(chat, 'chat_type', '') == 'group' and getattr(chat, 'wxid', '')
                    and chat.wxid == self._group_room(chat.who))

    def _init_agent(self):
        here = os.path.join(os.path.dirname(sys.executable) if hasattr(sys, '_MEIPASS') else os.path.abspath("."), 'config')
        self._hey_at = {}            # 光叫了一声的人：{(群, 编号): 时刻}
        self._callback_errors = []   # 最近几次回调出错的时刻
        send_turn.private = lambda: ()
        self._character_at, self._character_busy = 0, False
        self._random_sent_path = os.path.join(here, 'random_msg_sent.json')
        self._half = {}
        self._half_path = os.path.join(here, 'group_half_sent.json')  # 不读、不回写旧私聊的断点
        self.job_asks = job_asks.Asks(os.path.join(here, 'job_asks.json'))
        try:
            with open(self._half_path, encoding='utf-8') as f:
                self._half = json.load(f)
        except (OSError, ValueError):
            pass
        self.agent_set = agent_core.Settings(os.path.join(here, 'agent.json'), lambda m: log("WARNING", m))
        self.reminders = agent_core.Reminders(os.path.join(here, 'agent_reminders.json'),
                                              cap=lambda: int(self.agent_set.data["reminder_max_per_group"]), room=self._group_room)
        self.tasks = group_route.Tasks(os.path.join(here, 'agent_tasks.json'), lambda: self.agent_set.data["brain"]["url"],
                                       self.agent_set.can, lambda m: log("INFO", m), room=self._group_room)
        self.tasks.by, self.tasks.key = self._by, lambda: agent_core.brain_key(self.agent_set.data["brain"])
        self.tasks.rule, self.tasks.title = self._red_line, self._title
        info = lambda m: log("INFO", m)
        self.voices = voices.Voices(os.path.join(here, 'voices.json'))

        def history(group, hours):
            if not (room := self._group_room(group)):
                return []
            return self.voices.fill([m for m in self.wx.history(group, hours) if group_route.local_row(m, group, room)])

        self.character = group_persona.Character(os.path.join(here, 'character.txt'),
                                                 lambda: agent_core.character(self.agent_set.data["brain"]), info)
        self.known = known_people.Known(os.path.join(here, 'known_people.json'), lambda: agent_core.people(self.agent_set.data["brain"]), info)
        self.maker = group_make.Maker(self.agent_set, group_make.Used(os.path.join(here, 'agent_used.json')), lambda: self.character.new)
        self.memory = group_memory.GroupMemory(os.path.join(here, '本群记忆'),
                                               os.path.join(here, 'group_memory.json'), self.agent_set, self._answer_api, history, info)
        for group in self.agent_set.groups:      # 停机期间说的也要整理：当成刚攒了几条，等静下来去翻一次库
            self.memory.heard(group, group_memory.FEW)
        self.stickers = sticker.Stickers(os.path.join(here, 'stickers.json'), self._quick_api, lambda m: log("WARNING", m))
        self.box = sticker_box.Box(os.path.join(here, '表情包'), self.stickers)
        self._claude_rest, self._quick_rest = (claude_api.Rest(lambda m: log("WARNING", m)) for _ in range(2))
        self.agent = group_route.Agent(self.agent_set, self.reminders, self._quick_api, history, info, self.tasks,
                                      self._answer_api, self.maker, self.memory,
                                      None,  # 旧 /memory 不按群隔离。群记录、群记忆、群任务各用自己的账。
                                      lambda who, group: group_route.privacy(agent_core.now(self.agent_set.data["brain"], who, self._title(group))),
                                      lambda group: self.wx.members(group), None, self._things_from, self._title,
                                      lambda who, group, text: agent_core.share(self.agent_set.data["brain"], who, self._title(group), text),
                                      lambda: self.known.rows, self._meet)
        self.tasks.asks = self.agent.asks

    def _agent_api(self):
        """面板里的默认接口，Claude 没成时的退路：(OpenAI 客户端, 模型名, 思考强度)。"""
        if not hasattr(self.api, 'THINKING_EFFORT'):
            raise RuntimeError("默认接口不是 OpenAI 兼容格式，用不了工具")
        return self.api.client, self.api.DS_NOW_MOD, self.api.THINKING_EFFORT

    def _quick_api(self):
        """判断是不是跟它说、看图、认表情用的：跟回话同一个模型，浅想。歇不歇单算，免得它们等不及的几回连累了回话。"""
        client, model, effort = self._answer_api(self._quick_rest)
        return client, model, "low" if isinstance(client, claude_api.ClaudeFirst) else effort

    def _answer_api(self, rest=None):
        """群里回话、整理群记忆、写群总结用哪个，每句问一次：agent.json 的 answer 写了 claude 就先借电脑上的 Claude Code，没成换默认的；
        指到面板里第几个接口就用那个，没填好也用默认的。"""
        pick = self.agent_set.data["answer"] or {}
        n = int(pick.get("api") or 0)
        if pick.get("format") == "claude" and not n:
            brain = self.agent_set.data["brain"]
            return claude_api.ClaudeFirst(lambda: claude_api.Claude(brain["url"], agent_core.brain_key(brain)), self._agent_api,
                                          rest or self._claude_rest, lambda m: log("WARNING", m)), claude_api.MODEL, ""
        cfg = self.config.api_configs[n - 1] if 0 < n <= len(self.config.api_configs) else {}
        if not (cfg.get("url") and cfg.get("key") and cfg.get("model")):
            if n:
                log("WARNING", f"agent.json 的 answer 指到第 {n} 个接口，那个没填好，先用默认的")
            return self._agent_api()
        if pick.get("format") == "claude":
            return claude_api.Claude(cfg["url"], cfg["key"]), cfg["model"], ""
        return OpenAI(api_key=cfg["key"], base_url=cfg["url"], timeout=180, max_retries=2), cfg["model"], "high"

    def _sent(self, result):
        return self.reply_count_store.was_send_success(result)

    def _callback_failed(self):
        """一条消息处理出错不至于停机；10 分钟内连错 5 次才停，多半是微信或环境真坏了。"""
        now = time.monotonic()
        self._callback_errors = [t for t in self._callback_errors if now - t < 600] + [now]
        return len(self._callback_errors) >= 5

    # ---- 群里 ----
    def _agent_reply(self, chat, message, text):
        """返回 None 表示这个群没开或出错了，调用方退回原来的问答。"""
        if not self.agent_set.on(chat.who):
            return None
        wxid = getattr(message, 'sender_wxid', '') or ''
        ask = agent_core.Ask(chat.who, wxid, message.sender, self.agent_set.tools(wxid),
                             getattr(message, 'own_text', text), asked=self.talk.last(chat.who, wxid), room=getattr(chat, 'wxid', ''))
        if message.type == 'quote':
            # 个人号只提供完整引用，没有独立选区元数据。只去掉一层外壳，保留 [图片] 等内层括号。
            quote = message.content[len(ask.said):].strip()
            ask.quote = quote.removeprefix('[引用 ').removesuffix(']') if quote.startswith('[引用 ') else ''
        try:
            pending = self.job_asks.now.get((chat.who, wxid))
            if how := self._nod(chat, message):
                return self._answer_ask(chat.who, wxid, how, ask.said, pending)
            if job := self.maker.again(chat.who, wxid, ask.said):
                log("INFO", f"「{chat.who}」：{message.sender} 要的图还留着，直接发，不重画")
                self._start(job)
                return ""
            # 上下文直接读微信库：机器人停着时的、排队这会儿刚说的都在里面
            recent = self._recent(chat.who, int(self.agent_set.data["context_messages"]))
            now = {"time": getattr(message, 'time', None) or datetime.now(), "sender": message.sender, "wxid": wxid, "text": text, "at": getattr(message, 'at', None),
                   "sticker": getattr(message, 'sticker', ()), "thing": getattr(message, 'thing', ''), "kind": message.type}
            if message.type == 'voice':
                now["text"] = f"[语音：{text}]"
            elif message.type == 'merge':      # 刚发来的这份，里面的图也编上号
                now |= {k: v for k, v in (self.wx.find(chat.who, message.thing) or {}).items() if k in ("own", "record", "card")}
            if any(m.get("sticker") for m in (*recent, now)):
                *recent, now = self.stickers.fill([*recent, now])
            more = self._along(chat, message)
            now.update(own=ask.said, id=getattr(message, 'id', None), shard=getattr(message, 'shard', None))
            ask.asking = [now, *({'time': m.time, 'sender': m.sender, 'wxid': wxid, 'text': self._said(m), 'own': m.own_text,
                                  'kind': m.type, 'at': getattr(m, 'at', {}), 'thing': getattr(m, 'thing', ''),
                                  'id': m.id, 'shard': m.shard} for m in more)]
            ask.at = ask.asking[-1]['time']
            if more:
                ask.said = '\n'.join(m['own'] for m in ask.asking if m['kind'] == 'text') or ask.said
                message.note['batch'] = more
            # 旧端的 recent 可能已经含有队尾的命令、引用、其他人的图。不能让它们反过来参与本轮。
            recent = group_route.before(recent, now)
            ask.offer = self.box.offer(chat.who)
            lines = self.agent.lines([*recent, *ask.asking], ask, agent_core.RESULT_MAX)
            prompt = '\n'.join(lines[-len(ask.asking):])
            said = self.agent.answer(ask, "现在要你回的是这一句：\n" + prompt, self._get_group_prompt(chat.who), recent)
            if more and (ask.job or ask.picture or ask.voice or ask.at_all or ask.sticker and not said or ask.kept):
                self._complete_batch(message)
            if ask.at_all:
                threading.Thread(target=self._at_everyone, args=(chat.who, ask.at_all, wxid, ask.said), daemon=True, name="at_all").start()
                return ""
            if ask.voice:
                ask.voice["said"] = ask.said
            for job in filter(None, (ask.picture, ask.voice)):
                self._start(job)
            if ask.job:
                threading.Thread(target=self._deliver, args=(ask.job,), daemon=True, name="deliver").start()
                return ""
            if ask.voice or ask.picture and (ask.picture.get("ready") or self.talk.drawing(chat.who, wxid, said, send_turn.tight())):
                return ""
            if ask.sticker and not said:
                self._send_sticker(chat.who, ask.sticker)
                return ""
            if ask.sticker:
                message.note["sticker"] = ask.sticker        # 话发出去了才发，见 _then_sticker
            self.talk.said(chat.who, wxid, said)
            if ask.picture and send_turn.stopped():      # 正限着速：跟图搭着的这句算补充的，另开一条线程等着发，不堵后面的人
                threading.Thread(target=send_turn.rank(send_turn.MORE)(lambda: self._tell_group(chat.who, said) and self._write_back(chat.who, wxid, ask.said, said)), daemon=True, name="make").start()
                return ""
            return said
        except Exception as ex:
            getattr(message, 'note', {}).pop('batch', None)
            for job in filter(None, (ask.picture, ask.voice)):
                self.maker.finish(job)
                if job.get("ready"):
                    self.maker.keep(job, job["ready"])
            print(traceback.format_exc())
            log("WARNING", f"agent 没答成，退回普通问答，由默认接口答：{_short(ex)}")
            return None

    def _then_sticker(self, group, message):
        """话发出去了，挑好的那张表情包跟上。快发满了就省了这张，留给要紧的。"""
        self._complete_batch(message)
        n = getattr(message, 'note', {}).pop("sticker", 0)
        if n and not send_turn.tight():
            self._send_sticker(group, n)

    @send_turn.rank(send_turn.MORE)
    def _send_sticker(self, who, n):
        """只发本群可用的表情包，没成就算了。"""
        try:
            if not self._group_room(who) or not (body := self.box.body(n)):
                return False
            result = self.wx.send_private_file(owner_send.put(body, "sticker", "gif"), who, "sticker")
            why = "" if self._sent(result) else self.reply_count_store.send_result_message(result) or "没发出去"
        except Exception as ex:
            why = _short(ex)
        if not why:
            self.box.sent(who, n)
        log("WARNING" if why else "INFO", f"「{who}」：表情包 {n} 号" + (f"没发出去，{why}" if why else "发出去了"))
        return not why

    def _batch_row(self, chat, m):
        """只读现有队列，按本群编号和发送人编号取连续前缀；不读私聊，不额外等待。"""
        who, kind = getattr(m, 'sender_wxid', ''), m.type
        own = getattr(m, 'own_text', m.content)
        note = getattr(m, 'note', {})
        control = (agent_tasks.bare(own).lower() in ANSWERS or relay.parse(own) or pass_on.parse(own)
                   or re.search(r'派活|叫停|艾特全体|@所有人|提醒|定时|取消|重发|带话|转发|确认发送|(?:^|\s)[/／!！]', own)
                   or re.fullmatch(r'(?:别|不)?派\d*', agent_tasks.bare(own))
                   or (chat.who, who) in self.job_asks.now or self._shout(m)
                   or group_route.internal(own) or getattr(m, 'standalone', False)
                   or getattr(self.config, 'group_keyword_switch', False) and any(k in m.content for k in self.config.keyword_dict))
        return {'kind': kind, 'own': own, 'wxid': who, 'group': getattr(m, 'group', chat.wxid), 'time': getattr(m, 'time', None),
                'quote': kind == 'quote' or getattr(m, 'quotes_me', False), 'note': any(k != 'to_me' for k in note),
                'me': getattr(m, 'attr', '') != 'friend', 'late': getattr(m, 'late', False), 'started': getattr(m, 'started', False),
                'standalone': bool(control or kind == 'voice' or (kind == 'image' and not getattr(m, 'thing', '')))}

    def _along(self, chat, message):
        """先由 _called 认定要答，再带这一人紧接的图、说明或补充。被随机插话选中的不借机合并。"""
        if not getattr(message, 'note', {}).get('wake') or not self._in_group(chat):
            return []
        try:
            waiting = message.behind()[:9]
            if not waiting:
                return []
            first = self._batch_row(chat, message)
            first['note'] = any(k not in ('to_me', 'wake') for k in message.note)
            if first['group'] != chat.wxid or first['standalone'] or first['quote'] or first['note']:
                return []
            rows = [first]
            for m in waiting:
                row = self._batch_row(chat, m)
                if row['group'] != chat.wxid or row['wxid'] != first['wxid'] or row['kind'] not in ('text', 'image'):
                    break
                if batch_size([*rows, row], busy=True) != len(rows) + 1:
                    break
                if row['kind'] == 'text' and (getattr(m, 'at', {}) and not getattr(m, 'at_me', False)
                        or self._named(row['own']) and not self._sure(m) and not self._to_me(chat, m, row['own'])):
                    break
                rows.append(row)
            return waiting[:len(rows) - 1]
        except Exception as ex:
            log('WARNING', f'后面的消息没看成，单独回：{type(ex).__name__}')
            return []

    @staticmethod
    def _complete_batch(message):
        # 后续回调仍负责逐条记忆。发送失败就不占下后面的消息。
        for m in getattr(message, 'note', {}).pop('batch', ()):
            m.note['along'] = '回过了'

    def _write_back(self, group, wxid, text, reply):
        """回他俩的一句真发出去了：另开线程把原话和回话记回去，私聊、桌上马上接得上。别人的不送；没送成只记一声，不耽误回话。"""
        who = self.agent_set.who(wxid)
        if not (who in agent_core.PRIVATE and reply.strip() and self.agent_set.on(group)) or group_route.internal(text) or group_route.internal(reply):
            return

        def go():
            try:
                agent_core.said(self.agent_set.data["brain"], who, self._title(group), text, reply)
            except Exception as ex:
                log("WARNING", f"「{group}」：回{who}的那句没记回去，{type(ex).__name__}")
        threading.Thread(target=go, daemon=True, name="said").start()

    def _deliver(self, w):
        """收最近的群聊、图、语音、文件，跟他的原话一起交过去。交成了才说模型写好的那句，没成说为什么。"""
        group, room, name, start = w["group"], w["room"], w["by_name"], time.monotonic()
        say = lambda text: room == self._group_room(group) and self._tell_group(group, self._group_text(group, text))
        slow = Timer(SLOW, say, (progress_label("read") + "，图和文件还在下，齐了就开始。",))
        slow.daemon = True
        try:
            if not room or room != self._group_room(group):
                return
            rows = self.wx.recent(group, RECENT_ROWS)
            if w.get('end'):
                rows = group_route.before(rows, w['end'], include=True)
            rows = [m for m in rows if group_route.local_row(m, group, room) and not relay.parse(m.get('own', ''))]
            if w.get('images'):
                # 这轮明确有连续图：不能再从半小时的本群资料里附上另一人的图，打乱图号。
                rows = [m for m in rows if m.get('kind') not in ('image', 'merge', 'file', 'voice', 'video') or
                        (m.get('kind') == 'image' and m.get('wxid') == w['by'] and (m.get('shard'), m.get('id')) in w['images'])]
            w["seen"] = rows[-1]["time"] if rows else datetime.now()
            rows = bundle.pick(rows, w["at"], w["by"], w["quote"], w["since"], w["said"])
            if any(m["kind"] in ("image", "voice", "file", "merge") for m in rows):
                slow.start()
            pack = bundle.collect(self.stickers.fill(rows), self._picture_from(group, room), self._listen_from(room), lambda m: log("WARNING", m), self._file_from(room))
            slow.cancel()
            how, text = self.tasks.give(w, pack)
            log("INFO", f"「{group}」：替 {name} 带了 {len(pack.lines)} 行、{len(pack.pictures)} 张图、{len(pack.papers)} 个文件，{time.monotonic() - start:.1f} 秒")
            if not how:
                say(f"{name}，{text}")
            elif say("\n".join(filter(None, (text, (lost := pack.lost()) and f"有没带上的：{lost}。")))):
                self._write_back(group, w["by"], w["said"][-1]["own"], text)
        except Exception as ex:
            log("ERROR", f"「{group}」：活没交过去，{_short(ex)}")
            say(f"{name}，刚才那件没去成，过会儿再喊我一次。")
        finally:
            slow.cancel()
            self.tasks.taken.pop((group, w["by"]), None)

    def _recent(self, group, count):
        """群里最近的 count 条，转过字的语音写上了说的什么。"""
        room = getattr(self.agent_set, 'groups', {}).get(group, '')
        return self.voices.fill([m for m in self.wx.recent(group, count) if group_route.local_row(m, group, room)])

    def _things_from(self, group):
        """小黑自己要打开群里的东西看，按编号到微信库里找。"""
        room = self.agent_set.groups.get(group, "")
        if not room.endswith('@chatroom'):
            raise owner_media.NoMedia("这不是本群的附件")
        opened = self._opener(group, room)

        def one(key, inside, number):
            m = inside or self.wx.find(group, key)
            if not m or not group_route.local_row(m.get('inside') or m, group, room):
                raise owner_media.NoMedia("微信里翻不到这样了")
            if m["kind"] != "merge":
                return opened(m)
            when = lambda x: f'{x["time"]:%m-%d %H:%M} ' if x.get("time") else ""
            return "\n".join(f'{when(x)}{x["sender"]}：{number(x, m) if x["kind"] in ("image", "file") else x["text"]}' for x in m["record"]), []
        return one

    def _opener(self, who, room, wait=LOOK_WAIT):
        """打开本群的一样东西看里面是什么：给出 get(微信库里的那一条) → (里面的字, [JPEG])，看不成就抛异常。"""
        picture, listen, end = self._picture_from(who, room, wait), self._listen_from(room), time.monotonic() + wait

        def get(m):
            if m["kind"] == "image":
                jpeg, big = picture(m)
                return "" if big else "（只有缩略图，看不清的照实说）", [jpeg]
            if m["kind"] == "voice":
                return listen(m), []
            if m["kind"] == "video":
                path, cover = self._clip(who, room, m, end)
                return self._read(path) if path else ("（视频没下到电脑上，只看得到封面，照实说）", [cover])
            with tempfile.TemporaryDirectory(prefix="xh_") as tmp:
                return self._read(chat_files.save_inside(self.wx.media, m, tmp) if m.get("inside") else chat_files.save(self.wx.media, room, m, tmp, end))
        return get

    def _clip(self, who, room, m, end):
        """→ (视频在哪, 封面的 JPEG)，有前一个就不给后一个。没下过的到微信里点开那一条，让它去下。"""
        path, cover = chat_files.video(self.wx.media, room, m)
        if not path:
            if why := self.wx.open_video(who, m["text"], lambda: chat_files.video(self.wx.media, room, m)[0], max(end - time.monotonic(), 5)):
                log("WARNING", f"「{who}」：视频没下成，{why}")
            path, cover = chat_files.video(self.wx.media, room, m)
        if path:
            return path, None
        if not cover:
            raise owner_media.NoMedia("视频没下到电脑上")
        with open(cover, "rb") as f:
            return "", owner_media.jpeg(f.read())

    def _read(self, path):
        """一个文件里的字和图，里面的声音转成字接在后面。"""
        def hear(wav):
            try:
                return agent_core.listen(self.agent_set.data["brain"], wav)
            except Exception as ex:
                log("WARNING", f"文件、视频里的声音没转成字，{_short(ex)}")
        seen = read_file.open_it(path)
        with ThreadPoolExecutor(2) as pool:                  # 小助手同时最多听两条
            heard = " ".join(filter(None, pool.map(hear, seen.sounds)))
        return "\n".join(filter(None, (seen.text, heard and f"里面说的话（转的字，可能有错）：{heard}"))) or "（里面没有字，也没听见说话）" * (not seen.shots), seen.shots

    def _picture_from(self, group, room, wait=PICTURE_WAIT):
        """取群里一张图。大图要把群窗口打开微信才去下，一回只开一次；等得太久就先用小图。"""
        opened, end, inside, cards = [], time.monotonic() + wait, record_media.Pictures(self.wx.media, room), set()

        def show():
            if not opened:
                opened.append(self.wx.show_private(group))
            return opened[0]

        def forwarded(m):
            """转发的记录里的：电脑上有就直接拿，没有就把那张卡片点开，一张卡片只点一回。"""
            card, data = m["inside"].get("card") or (), inside.full(m)
            if not data and card and card not in cards and time.monotonic() < end:
                cards.add(card)
                want = [one for one in m["inside"]["record"] if one["kind"] == "image" and one["md5"]]
                if why := self.wx.open_record(group, *card, lambda: all(map(inside.full, want))):
                    log("WARNING", f"「{group}」：转发的记录没点开，{why}")
                data = inside.full(m)
            small = None if data else inside.small(m)
            if not (data or small):
                raise owner_media.NoMedia("转发的记录里这张没下到")
            return owner_media.jpeg(data or small), bool(data)

        def get(m):
            if m.get("inside"):
                return forwarded(m)
            return owner_media.image(self.wx.media, room, m["id"], m["shard"], show=show, wait=min(12, max(end - time.monotonic(), 0)))
        return get

    def _listen_from(self, room):
        def get(m):
            if m.get("inside"):
                raise owner_media.NoMedia("转发记录里的语音取不了")
            return self.voices.hear(m.get("thing"), lambda: agent_core.listen(self.agent_set.data["brain"], owner_media.voice(self.wx.media, room, m["id"], m["shard"])))
        return get

    def _file_from(self, room):
        """把群里一个文件复制到这件活自己的目录里。还在传的等一会儿，几个文件合起来最多等 FILE_WAIT。"""
        to, end = self.tasks.folder(), time.monotonic() + FILE_WAIT
        return lambda m: chat_files.save_inside(self.wx.media, m, to) if m.get("inside") else chat_files.save(self.wx.media, room, m, to, end)

    def _nod(self, chat, message):
        """他这句是不是在答“停下来要你点头”的那件，怎么答的见 job_asks。只看他自己打的字。"""
        if message.type not in ('text', 'quote'):
            return None
        if message.type == 'quote' and not getattr(message, 'quotes_me', False):
            return None  # 引用其他群友时说的“行”不是给这个问题的点头
        said, wxid = getattr(message, 'own_text', message.content), getattr(message, 'sender_wxid', '')
        named = NAME in said or self.config.AtMe in said or getattr(message, 'quotes_me', False)
        return self.job_asks.heard(chat.who, wxid, said, named, getattr(message, 'time', None))

    def _answer_ask(self, group, wxid, how, said, pending):
        if not pending or not pending.get('job'):
            return job_asks.GONE
        cfg = self.agent_set.data["brain"]

        def send(key, *args):
            # 断线、重启、编号复用、换群或撤权都不能沿用之前看到的那一份。
            jobs = self._asking_jobs()
            fresh = group_route.questions(agent_core.asks(cfg), jobs)
            for q in fresh:
                if (q["id"] == key and q["job"] == pending["job"] and
                        any(j["id"] == q["job"] and (j["group"], j["by"]) == (group, wxid) for j in jobs)):
                    return agent_core.asks_answer(cfg, q['remote'], *args)
            return False

        text = self.job_asks.answer(group, wxid, how, said, send, expected=pending)
        log("INFO", f"「{group}」：停下来那件，派活的人答了 {how}：{text}")
        return text

    def _named(self, said):
        """他自己说的话里带没带“小黑”，手打的“@小黑”也是。引用里的、图片和链接标题里的不看。"""
        return self.config.AtMe in said or bool(CALL.search(said))

    def _shout(self, message):
        """光叫了我一声，没说事。"""
        return bool((getattr(message, 'at_me', False) or self._named(message.content)) and HEY.fullmatch(message.content))

    def _sure(self, message):
        """不用判断就算叫我的：真艾特了我的号（按编号认，显示成什么都行），光叫了我一声，引用我的话又没去 @ 别人。"""
        return getattr(message, 'at_me', False) or self._shout(message) or getattr(message, 'quotes_me', False) and '@' not in getattr(message, 'own_text', message.content)

    def _called(self, chat, message):
        """是不是在跟我说话。

        _sure 那几样直接算；刚光叫了一声的人，接着说的那句也算；剩下的看前文判断（_to_me）：话里带“小黑”的、没叫名字的、只发了个表情或一张图的。
        """
        if message.type == 'pat':
            return self._patted(chat.who)
        if (thing := getattr(message, 'thing', '')) and message.type != 'quote' and self.agent.look_key(chat.who, thing) in self.agent.looked:
            return False                     # 答 TA 前面那句时已经看过这样了
        if message.type in ('emotion', 'image', 'video', 'file', 'merge'):
            return self._to_me(chat, message, message.content.partition(']')[0])      # 文件名、标题里带“小黑”的不算喊
        if message.type not in ('text', 'quote') and not (message.type == 'voice' and self._hear(chat, message)):
            return False
        who, said = (chat.who, getattr(message, 'sender_wxid', '')), getattr(message, 'own_text', message.content)
        t = self._hey_at.pop(who, None)
        if self._nod(chat, message):         # 在答复停下来要点头的那件，不用再喊小黑
            return True
        if self._shout(message):
            self._hey_at[who] = time.monotonic()
        if self._sure(message) or (t is not None and time.monotonic() - t < NEXT_SECONDS):
            return True
        return self._to_me(chat, message, said)

    def _hear(self, chat, message):
        """群里的语音转成字，后面都当他打的字看。没转成的当没听见。"""
        if not self.agent_set.on(chat.who):
            return False
        try:
            existing = getattr(message, 'own_text', '')
            if voices.BLANK.fullmatch(existing or ''):
                existing = ''
            text = voice_text(existing, lambda: self._listen_from(chat.wxid)({"id": message.id, "shard": message.shard, "thing": message.thing}))
            message.content = message.own_text = voices.tidy(text)
        except Exception as ex:
            log("WARNING", f"群组 {chat.who}：{message.sender} 的语音没转成字，当没听见，{_short(ex)}")
            return False
        return bool(message.content)

    def _patted(self, who):
        """拍了拍小黑，接不接：连着拍的只接头一下。"""
        now, last = time.monotonic(), self._pats.get(who)
        if last is not None and now - last < PAT_SECONDS:
            return False
        self._pats = {**self._pats, who: now}
        return True

    def _to_me(self, chat, message, said):
        """让模型看着前文判断这句是不是跟我说的。

        话里带“小黑”的，隔多久都判，没判成当是，免得喊了没人理。没带的，我刚说过话、或者提到“机器人”才判，没判成当不是。
        判过的记在这一条上：排着队时看过了，轮到时不再问。
        """
        note = getattr(message, 'note', None)
        if note and "to_me" in note:
            return note["to_me"]
        named, minutes, at = self._named(said), self.agent_set.data["talk_minutes"], getattr(message, 'time', None) or datetime.now()
        if not named and (not (minutes and said.strip() and self.agent_set.on(chat.who)) or self.talk.late(at) > STALE_SECONDS):
            return False
        try:
            recent = self._recent(chat.who, TALK_LINES)
            near = minutes and any(m["me"] and (at - m["time"]).total_seconds() < minutes * 60 for m in recent)
            if not (named or near or '机器人' in said):
                return False
            if getattr(message, 'type', '') == 'emotion':        # 先看明白画的什么，没看成的不猜；看成了就当那是他说的话
                seen = self._see(message, at)
                if not seen:
                    return False
                message.content = message.own_text = seen
            this = {"time": at, "sender": message.sender, "text": message.content, "wxid": getattr(message, 'sender_wxid', ''), "at": getattr(message, 'at', None)}
            def also(m):                 # 后面排着的，轮到时也得判的，顺手一起问了
                if m["time"] <= at or m["me"] or m.get("kind") not in ("text", "quote") or m.get("at_me"):
                    return False
                return not HEY.fullmatch(m["text"]) if self._named(m.get("own", "")) else near
            this['group'] = chat.who
            later = [m | {'group': chat.who} for m in filter(also, recent)]
            yes = self.talk.judge(lambda one: self.agent.to_me(one, recent), this, later)
        except Exception as ex:
            log("WARNING", f"没判断成这句是不是跟小黑说的，当{'是' if named else '不是'}：{_short(ex)}")
            yes = named
        if note is not None:
            note["to_me"] = yes
        if yes or named:
            log("INFO", f"群组 {chat.who}：{message.sender} {'提到小黑' if named else '没喊名字'}，看前文{'是' if yes else '不是'}在跟小黑说")
        return yes

    def _see(self, message, at):
        """他发的、引用的表情看成字，返回写上了画面的那句；没看成是空的。"""
        row = {"time": at, "text": message.content, "sticker": getattr(message, 'sticker', ())}
        text = self.stickers.fill([row], sticker.ALONE)[0]["text"] if row["sticker"] else ""
        return text if text != message.content else ""

    def _said(self, message):
        """他说的话，“@小黑”就当成喊了声“小黑”。"""
        return message.content.replace(self.config.AtMe, NAME).replace("\u2005", " ").strip()

    def _agent_try(self, text):
        """文件传输助手里的 “/试 问题”：按第一个群的人设和工具回答，不碰提醒，也不往群里发。"""
        group, wxid = next(iter(self.agent_set.groups), ""), self.agent_set.private.get(agent_core.OWNER, {}).get("wxid", "")
        ask = agent_core.Ask(group, wxid, agent_core.called(agent_core.OWNER), self.agent_set.tools(wxid) - NOT_IN_TRY)
        try:
            return self._clean_reply_for_send(self.agent.answer(ask, text, self._get_group_prompt(group)))[:1500]
        except Exception as ex:
            return f"没答成：{_short(ex)}"

    # ---- 性格、记忆 ----
    def _title(self, group):
        """这个群微信里现在叫什么。跟人说、写进提示词用这个；记东西、写日志用 agent.json 里的叫法，改了群名也对得上。"""
        return self.wx.title(group)

    def _scene_persona(self, group):
        """这个群的人设：同一份性格 + 这个群的场合。没接的、两份场合都没有的返回空，用面板里默认的。"""
        scene = group_persona.scene(self.config.prompt_dir, self.agent_set.room(group).get("scene")) if self.agent_set.on(group) else ""
        return self.character.persona(scene, self.agent_set.marks()) if scene else ""

    def _red_line(self, group):
        return group_persona.red_line(self.config.prompt_dir, self.agent_set.room(group).get("scene"))

    def _check_character(self):
        """主循环每秒叫一次，隔几分钟真去取一回。"""
        cfg, now = self.agent_set.data["brain"], time.monotonic()
        if self._character_busy or now < self._character_at or not cfg["enabled"]:
            return
        self._character_busy = True

        def go():
            try:
                self.character.refresh()
                self.known.refresh()
                self._fill_ids()
            finally:
                self._character_at, self._character_busy = time.monotonic() + group_persona.EVERY, False
        threading.Thread(target=go, daemon=True, name="character").start()

    def _meet(self, who, group, *what):
        """写进“认识的人”，写完马上重取一份，下一句就用得上。"""
        got = agent_core.meet(self.agent_set.data["brain"], who, self._title(group), *what)
        self.known.refresh()
        return got

    def _fill_ids(self):
        """认识的人里没编号、只有昵称的：接了的群里现在叫这个的正好只有一个人，就把编号补上。好几个的分不清，不补。"""
        lost = [p for p in self.known.rows if p["nick"] and not p["id"]]
        if not lost:
            return
        try:
            people = [m for room in self.agent_set.groups.values() for m in self.wx.members(room) if not m["me"]]
            for p in lost:
                same = {m["wxid"] for m in people if agent_core.nick(p["nick"]) in map(agent_core.nick, m["names"])}
                if len(same) == 1 and not self.agent.mark(*same) and agent_core.meet(self.agent_set.data["brain"], "", "", p["name"], p["nick"], *same, ""):
                    log("INFO", f"认识的人：{p['name']} 的微信编号对上了，补上")
        except Exception as ex:
            log("WARNING", f"认识的人没补成编号，过几分钟再来：{_short(ex)}")

    def _heard(self, chat, msg):
        if msg.attr == "friend" and chat.chat_type == 'group' and self.agent_set.on(chat.who):
            self.memory.heard(chat.who)

    def _check_memory(self):
        """主循环每秒叫一次：哪个群攒够了就整理一次，一次一个群。"""
        group = self.memory.due()
        if group:
            self.memory.busy = True
            threading.Thread(target=self.memory.run, args=(group,), daemon=True, name="memory").start()

    # ---- 群里发图、发语音 ----
    def _start(self, job):
        threading.Thread(target=self._make_and_send, args=(job,), daemon=True, name="make").start()

    @send_turn.rank(send_turn.MORE)
    def _make_and_send(self, job):
        """去云上做，做好了发到群里。只发那个接口还回来的内容；没做成的说一声，语音没成就把字发出去，图没发出去就留着。"""
        tool, group, start = job["tool"], job["group"], time.monotonic()
        voice, sent, lost, keep, out = tool == group_make.VOICE, 0, [], None, []      # out：真说出去的
        try:
            if job.get("ready"):
                items, why = [job["ready"]], ""
            else:
                with self.maker.turn(job):
                    items, why = agent_core.make(self.agent_set.data["brain"], group_make.KIND[tool], job["text"], job["shape"])
            for item in [i for i in items if i.get("type") == group_make.ITEM[tool]][:group_make.MOST[tool]]:
                ok = self._send_to_group(group, tool, item)
                if ok:
                    sent += 1
                    out.append(str(item.get("text") or job["text"]).strip())
                else:
                    lost.append(str(item.get("text") or "").strip())
                    keep = item if ok is None else keep
            if voice and (lost or not sent):
                text = "\n".join(filter(None, lost)) or job["text"] + (f"\n（本来想用说的，{why}）" if why else "")
                if self._tell_group(group, text):
                    out.append(text)
            elif keep:
                self.maker.keep(job, keep)
                self._tell_group(group, "图画好了没发出去，再喊我一次。")
            elif not sent:
                self._tell_group(group, f"图没画成：{why}" if why else "图画好了，可是没发出去。")
        except Exception as ex:
            log("ERROR", f"「{group}」：{group_make.KIND[tool]} 出错，{_short(ex)}")
        finally:
            self.maker.finish(job, bool(sent))
        if voice:
            self._write_back(group, job["wxid"], job.get("said", ""), "\n".join(dict.fromkeys(out)))
        log("INFO" if sent else "WARNING", f"「{group}」：{'语音' if voice else '图'}发出去 {sent} 样，{time.monotonic() - start:.1f} 秒")

    def _tell_group(self, group, text):
        """返回发出去了没有。"""
        if not self._group_room(group) or not text or group_route.internal(text):
            return False
        result = self.wx.SendMsg(text[:1500], who=group)
        if self._sent(result):
            return True
        log("ERROR", f"「{group}」：补的那句话没发出去，{self.reply_count_store.send_result_message(result)}")
        return False

    def _send_to_group(self, group, tool, item):
        """群里开了这一样才发。没打开这个群、没粘上的，隔几秒重新打开、重新核对，一共来三次；按过回车的不再来，免得发重。

        返回 True 发出去了，False 发不了，None 这几次没成、东西是好的，过会儿还能再发。
        """
        word = owner_send.WORD.get(item.get('type'), '东西')
        for n, wait in enumerate((*SEND_AGAIN, None), 1):
            if not self._group_room(group) or group_route.internal(item.get("text")):
                log("WARNING", f"「{group}」现在没开或内容不适合公开，没发")
                return False
            try:
                why = self._send_item(group, item)
            except owner_send.Bad as ex:
                log("ERROR", f"「{group}」：有{word}没发出去，{_short(ex)}")
                return False
            except Exception as ex:
                why = _short(ex)
            if not why:
                if n > 1:
                    log("INFO", f"「{group}」：{word}第 {n} 次发出去了")
                return True
            if why == UNSURE:
                log("WARNING", "群媒体发送结果未确认，不重复发送")
                return False
            last = wait is None or PRESSED in why
            log("ERROR" if last else "WARNING", f"「{group}」：有{word}第 {n} 次没发出去，{why}" + ("" if last else f"，{wait} 秒后重新打开这个群再来"))
            if last:
                return None
            time.sleep(wait)

    # 兼容面板遗留调用；不绑定、不读私聊、不转发、不确认，不把原话写进日志。
    def _listen_private(self):
        return []

    def _handle_private(self, who, chat, msg):
        return False

    def _say_private(self, who, text, media=(), key=""):
        return False

    def _mark(self, key, n):
        """这一份发到第几条了，0 是都发完了。存盘：发不出去多半是微信出了毛病，正要重启。"""
        if key and self._half.get(key, 0) != n:
            self._half = dict(list(({k: v for k, v in self._half.items() if k != key} | ({key: n} if n else {})).items())[-50:])
            if self._half_path:
                agent_core.write_json(self._half_path, self._half)

    def _write(self, who, words, where="群聊", key="", at=None):
        """打字前亲眼看到开着的就是这个会话才发。没打开的等一等再来，别的原因不再来，免得说两遍。key：这一份的编号，拆成几条的断了，拿它再来只发剩下的。

        at 只在头一条请求提醒，独立群窗使用文字称呼。点击结果未知时返回 None，不能自动重发。
        """
        room = self._group_room(who)
        if not room or not words or group_route.internal(words) or at and group_route.internal(at[1]):
            return False
        for n, part in enumerate(self.config.split_long_text(words, pass_on.PART)):
            if n < self._half.get(key, 0):
                continue
            for wait in (*OPEN_AGAIN, None):
                if self._group_room(who) != room:
                    return False
                result = self.wx.send_at(part, who, *at) if at and not n else self.wx.send_private(part, who)
                if _uncertain(result):
                    log("WARNING", "群消息发送结果未确认，不重复发送")
                    return None
                if self._sent(result):
                    break
                why = self.reply_count_store.send_result_message(result)
                if wait is None or NOT_OPEN not in str(why):
                    log("ERROR", f"{where}：话没发出去，{why}")
                    self._mark(key, n)
                    return False
                time.sleep(wait)
        self._mark(key, 0)
        return True

    def _send_item(self, who, item):
        """验一遍、重新存过再发，发完到微信库核对。只认内容本身，不认路径和网址。成了返回空，没成返回原因。"""
        if not self._group_room(who):
            raise owner_send.Bad("不是已接的群")
        kind = item.get("type")
        if kind not in owner_send.WORD:
            raise owner_send.Bad("不认识这一种")
        raw = owner_send.content(item)
        if kind == "image":
            data, ext = owner_send.picture(raw)
            result = self.wx.send_private_file(owner_send.put(data, kind, ext), who, "image")
        else:
            pcm, rate = owner_send.sound(raw)
            if self.agent_set.data["brain"]["voice_bar"] and self._send_bar(who, pcm, rate):
                return ""
            result = self.wx.send_private_file(owner_send.put(owner_send.mp3(pcm, rate), kind, "mp3"), who, "file")
        if _uncertain(result):
            return UNSURE
        return "" if self._sent(result) else str(self.reply_count_store.send_result_message(result) or "没发出去")

    def _send_bar(self, who, pcm, rate):
        try:
            result = self.wx.send_private_voice(pcm, rate, who)
            if self._sent(result):
                return True
            why = self.reply_count_store.send_result_message(result)
        except Exception as ex:
            why = _short(ex)
        log("WARNING", f"语音条没发成，改发音频文件，{why}")
        return False

    def _check_notices(self):
        """原轮询只剩一个心跳。旧版不认 beat=only 也不要读 items，更不能回执。"""
        cfg = self.agent_set.data["brain"]
        if not cfg["enabled"] or self._beat_busy or time.monotonic() < self._beat_at:
            return
        self._beat_busy = True
        threading.Thread(target=self._heartbeat, args=(cfg,), daemon=True, name="group-beat").start()

    def _heartbeat(self, cfg):
        wait = NOTICE_EVERY
        try:
            agent_core._brain(cfg, "GET", f"/notices?beat={GROUP_BEAT}")
        except Exception as ex:
            wait = NOTICE_RETRY
            log("WARNING", f"群心跳没送到：{type(ex).__name__}")
        finally:
            self._beat_at, self._beat_busy = time.monotonic() + wait, False

    # ---- 没送到的补一遍 ----
    def _check_lost(self):
        """主循环每秒叫一次，隔一分钟真去看一回：按了发送、刚好掉线没送到的话，连上了补发。"""
        now = time.monotonic()
        if self._lost_busy or now < self._lost_at:
            return
        self._lost_at, self._lost_busy = now + resend.EVERY, True
        threading.Thread(target=self._resend_lost, daemon=True, name="resend").start()

    @send_turn.rank(send_turn.OWN)
    def _resend_lost(self):
        try:
            groups = [g for g in self.config.group if self._group_room(g) and not self.agent_set.night(g)]
            for who, ok in self.wx.resend_lost(groups) if groups else ():
                log("INFO" if ok else "WARNING", f"「{who}」：有一条刚才没送到，" + ("补发了" if ok else "补发也没成，过会儿再来"))
        except Exception as ex:
            log("WARNING", f"没看成有没有没送到的：{_short(ex)}")
        finally:
            self._lost_busy = False

    # 不从私聊、文件传输助手改群名单。新群和广告不再私聊找人点头。
    def _add_group(self, name):
        return "这里不能添加群。"

    def _drop_group(self, name):
        return "这里不能删除群。"

    # ---- 在原群艾特全体 ----
    @send_turn.rank(send_turn.ANSWER)
    def _at_everyone(self, group, text, wxid, said):
        """群里他叫的：艾特全体发出去，没成在群里说一声。"""
        if why := self._send_all(group, text):
            self._tell_group(group, f"没艾特成：{why}。")
        else:
            self._write_back(group, wxid, said, text)

    def _send_all(self, group, text):
        """艾特全体成员发一句。返回没成的原因。"""
        if not self._group_room(group) or group_route.internal(text):
            return "群或正文核对没通过"
        if not self.wx.role(group):
            return "我不是这个群的群主，也不是管理员"
        result = self.wx.send_all(text, group)
        why = "" if self._sent(result) else str(self.reply_count_store.send_result_message(result) or "没发出去")
        why = UNSURE if PRESSED in why else why
        log("WARNING" if why else "INFO", f"「{group}」：他叫艾特全体，{why or '发出去了'}")
        return why

    # ---- 提醒 ----
    def _check_reminders(self):
        """主循环每秒看一眼。发送要动鼠标、可能很慢，另开线程，免得卡住主循环。"""
        fire, late = self.reminders.take_due()
        for r in late:
            log("WARNING", f"提醒 {self.reminders.show(r)}：停机错过太久，这次不发了")
        for r in fire:
            threading.Thread(target=self._fire_reminder, args=(r,), daemon=True, name=f"reminder-{r['id']}").start()

    @send_turn.rank(send_turn.OWN)
    def _fire_reminder(self, r):
        try:
            group = r["group"]
            room = self._group_room(group)
            if not room or not r.get("by") or not group_route.local_row(r, group, room):
                log("WARNING", f"提醒 #{r['id']}：「{group}」现在没开，没发")
                return
            if self.agent_set.room(group).get("poster") and day_poster.wanted(r):
                return self._send_poster(group, day_poster.yesterday())
            said = f"⏰ 提醒：{r['text']}"
            if r["action"] == "do":
                ask = agent_core.Ask(group, r["by"], r["by_name"], self.agent_set.tools(r["by"]) - NOT_IN_TRY)
                said = self._clean_reply_for_send(self.agent.answer(
                    ask, f"（之前定的事到点了，直接写出要发到群里的内容）{r['text']}", self._get_group_prompt(group)))
            if self._group_room(group) == room and self._write(group, said, f"提醒 #{r['id']}", at=(r["by"], r["by_name"])):
                log("INFO", f"提醒 #{r['id']} 发到「{group}」了")
        except Exception as ex:
            log("ERROR", f"提醒 #{r.get('id')} 出错：{_short(ex)}")

    def _send_poster(self, group, day):
        """把那天聊的做成海报发到群里。总结没写成隔一会儿再来，一共三次；图没做成、没发出去就发文字版。"""
        now = datetime.now()
        room = self._group_room(group)
        if not room:
            return False
        rows = day_poster.of_day([m for m in self.wx.history(group, day_poster.back(day, now)) if group_route.local_row(m, group, room)], day)
        stats = day_poster.count(rows)
        if stats["n"] < day_poster.FEW:
            return self._tell_group(group, f"{day.month}月{day.day}日群里只说了 {stats['n']} 句，不出总结海报了。")
        for wait in (*POSTER_AGAIN, None):
            try:
                plan = day_poster.write(self._answer_api(), group, day, rows, self._red_line(group))
                break
            except Exception as ex:
                log("WARNING" if wait else "ERROR", f"「{group}」：{day} 的群总结没写成，{_short(ex)}")
                if not wait:
                    return self._tell_group(group, f"{day.month}月{day.day}日的群总结这回没做出来。")
                time.sleep(wait)
        try:
            ok = self._send_to_group(group, group_make.PICTURE, day_poster.item(day_poster.shoot(day_poster.page(self._title(group), day, plan, stats))))
        except Exception as ex:
            ok = False
            log("ERROR", f"「{group}」：{day} 的海报没截成，发文字版，{_short(ex)}")
        log("INFO" if ok else "WARNING", f"「{group}」：{day} 的群总结海报{'发出去了' if ok else '没发成，改发文字版'}，{(datetime.now() - now).total_seconds():.0f} 秒")
        return ok or self._tell_group(group, day_poster.words(day, plan))

    # ---- 派出去的活 ----
    def _check_tasks(self):
        """主循环每秒叫一次：派出去的活干完了就去报信。"""
        if self.tasks.due():
            self.tasks.checking = True
            threading.Thread(target=self._tell_finished, daemon=True, name="tasks").start()

    @send_turn.rank(send_turn.OWN)
    def _tell_finished(self):
        try:
            for j in self.tasks.finished():
                try:
                    self._tell_one(j)
                except Exception as ex:
                    log("ERROR", f"派活 {j['id']}：{j['state']}，报信出错：{_short(ex)}")
        except agent_core.Refuse as ex:
            log("WARNING", f"没问成派出去的活：{ex}")
        except Exception as ex:
            log("ERROR", f"派出去的活报信出错：{_short(ex)}")
        finally:
            self.tasks.checking = False

    def _by(self, w):
        """这件活是谁派的，照小助手认得的写法。"""
        who = self.agent_set.who(w["by"])
        return {"who": who} if who else group_route.giver(w["by_name"], self._title(w["group"]))

    def _asking_jobs(self):
        return [j for j in self.tasks.jobs() if j["state"] == "在干" and group_route.belongs(j, self._group_room(j["group"]))
                and not self.agent_set.who(j["by"]) and self.agent_set.can(j["by"], "assign")
                and self.agent_set.can(j["by"], f"{j['to']}/{j['project']}")]

    def _check_asks(self):
        """主循环每秒叫一次：他俩以外的人派的活在干的时候，隔几秒看有没有停下来等点头的。他俩派的一路不拦。"""
        now = time.monotonic()
        if self._asks_busy or now < self._asks_at:
            return
        self._asks_at = now + job_asks.EVERY
        jobs = self._asking_jobs()
        if jobs:
            self._asks_busy = True
            threading.Thread(target=self._ask_them, args=(jobs,), daemon=True, name="asks").start()

    @send_turn.rank(send_turn.OWN)
    def _ask_them(self, jobs):
        try:
            items = group_route.questions(agent_core.asks(self.agent_set.data["brain"]), jobs)
            todo = self.job_asks.fresh(items, jobs)
            self._catch_up()
            for group, wxid, q, j in todo:
                if not group_route.belongs(j, self._group_room(group)):
                    continue
                text = group_route.public(job_asks.question(q, j), j["id"])
                if q.get('remote'):
                    text = group_route.public(text, q['remote'])
                if not text or not q.get("what", "").split("\n")[0].strip() or group_route.internal(q["what"].split("\n")[0]):
                    continue  # 没有可公开的原问题，不能只发一个“请点头”
                sent = self._write(group, text, f"「{group}」", at=(wxid, j["by_name"]))
                if sent:
                    self.job_asks.asked(group, wxid, q)
                    log("INFO", f"派活 {j['id']}：停下来了（{q.get('why')}），在「{group}」问了 {j['by_name']}")
                elif sent is None or not self.job_asks.again(q):
                    # 没问成功不能把随后一句普通的“行”当成授权，也不改问其他人。
                    self.job_asks.abandon(q)
                    log("ERROR", f"派活 {j['id']}：没能在原群问到本人，不再补发")
                else:
                    self._asks_at = time.monotonic() + NOTICE_RETRY
        except Exception as ex:
            log("WARNING", f"没看成有没有停下来等点头的：{_short(ex)}")
            self._asks_at = time.monotonic() + NOTICE_RETRY
        finally:
            self._asks_busy = False

    def _catch_up(self):
        """重启前问的，他可能正赶上停着的时候回了，那句没人收：到群里的记录里找，补送一次。前后回了几句的，听最后那句。"""
        for group, wxid in list(self.job_asks.back):
            got, q = None, self.job_asks.now.get((group, wxid))
            for m in self.wx.missed(group, RECENT_ROWS) if q and q.get("job") and self._group_room(group) else ():
                if (m["wxid"] == wxid and m["kind"] in ("text", "quote") and m["time"] >= q["seen"] - job_asks.SKEW
                        and (m["kind"] == 'text' or f"[引用 {NAME}: " in m["text"])):
                    named = NAME in m["own"] or self.config.AtMe in m["own"] or f"[引用 {NAME}: " in m["text"]
                    if (how := self.job_asks.heard(group, wxid, m["own"], named, m["time"])) in ("yes", "always", "no"):
                        got = how, m["own"]
            self.job_asks.back.discard((group, wxid))
            if got and (text := self._answer_ask(group, wxid, *got, q)) != job_asks.GONE:
                self._write(group, text, f"「{group}」")

    def _send_files(self, who, j, paths):
        """只发给这件活的原群；失败不报路径、文件名或内部编号。"""
        if who != j["group"] or not self.tasks.receipt(j):
            return
        since, lost = datetime.fromisoformat(j["at"]).timestamp(), []
        for n, path in enumerate(paths[:job_files.MOST], 1):
            try:
                here, why = group_route.copy_attachment(j, path, since)
                why = why or self._send_file(who, here, j["room"])
            except Exception as ex:
                why = "没发出去"
                log("ERROR", f"派活 {j['id']}：发文件出错，{type(ex).__name__}")
            log("WARNING" if why else "INFO", f"派活 {j['id']}：文件{'没发，' + why if why else '发出去了'}")
            if why:
                lost.append(f"第 {n} 个文件没发成：{why}。")
        if len(paths) > job_files.MOST:
            lost.append(f"还有 {len(paths) - job_files.MOST} 个没发，一次最多 {job_files.MOST} 个。")
        if lost and group_route.belongs(j, self._group_room(who)):
            self._write(who, "\n".join(lost), f"「{who}」")

    def _send_file(self, who, checked, room):
        """已验过的群成品。按过回车、送达不确定就不再发。"""
        path, kind = checked
        for wait in (*SEND_AGAIN, None):
            if not room or self._group_room(who) != room:
                return NOT_SENT
            result = self.wx.send_private_file(path, who, kind)
            if _uncertain(result):
                return UNSURE
            if self._sent(result):
                return ""
            why = str(self.reply_count_store.send_result_message(result) or "")
            if PRESSED in why:
                return UNSURE
            if wait:
                time.sleep(wait)
        return NOT_SENT

    def _tell_one(self, j):
        """结果、附件只回原群。原群没了、几次都发不完整，留在群账，不私聊兜底。"""
        group, key, left = j["group"], f"群里 {j['id']}", j["owed"] - 1
        if left < 0 or not self.tasks.receipt(j):
            return
        text, paths = job_files.take(j["result"])
        text = self._group_text(group, group_route.public(text, j["id"]))
        text = "" if agent_tasks.DETAIL.match(text) else pass_on.clean(plain(agent_tasks.front(text)))[0]
        if j["state"] != "干完" or not text:
            task = agent_core.mask(group_route.public(j.get('task'), j['id'])) or '这件活'
            text = f"{task}，{'弄完了' if j['state'] == '干完' else '没弄成'}。\n{re.sub('^他(?=叫停了)', '', text)}".strip()
        parts = self.config.split_long_text(text, pass_on.PART)
        self.tasks.told(j["id"], left)
        ok = self._write(group, "".join(parts), f"「{group}」", key, (j["by"], j["by_name"]))
        n = len(parts) if ok else self._half.get(key, 0)
        log("INFO" if ok else "ERROR", f"派活 {j['id']}：{j['state']}，结果发到「{group}」，{len(parts)} 段发出去 {n} 段")
        if not ok:
            if ok is None:
                self.tasks.told(j["id"], 0)
            if not left or ok is None:
                self._mark(key, 0)
            return
        self.tasks.told(j["id"])
        if paths and j["state"] == '干完':
            self._send_files(group, j, paths)

    # ---- 随机消息 ----
    def _random_sent(self, task_id, day=None):
        """某条随机消息最近是哪天发的；给了 day 就记下来。存盘，重启后同一天不会再发一遍。"""
        try:
            with open(self._random_sent_path, encoding='utf-8') as f:
                d = json.load(f)
        except (OSError, ValueError):
            d = {}
        if day:
            d[task_id] = str(day)
            agent_core.write_json(self._random_sent_path, d)
        return d.get(task_id)
