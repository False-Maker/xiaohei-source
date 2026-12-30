"""小智服务器的“大模型”插件：把听到的话转给 Mac 上的小黑大脑，再把回答和动作送回来。

以只读方式挂进容器的 core/providers/llm/xiaohei/，不改小智服务器本体。
"""
import asyncio
import json
import math
import os
import random
import re
import threading
import time
from pathlib import Path

import httpx

import core.handle.sendAudioHandle as audio_handle
from config.logger import setup_logging
from core.connection import ConnectionHandler
from core.handle.textHandler.abortMessageHandler import AbortTextMessageHandler
from core.handle.textHandler.listenMessageHandler import ListenTextMessageHandler
from core.providers.llm.base import LLMProviderBase

TAG = __name__
logger = setup_logging()
_local = threading.local()

# 只喊了名字：不用问大脑，马上应一声，让人知道它醒了
CALLS = {"你好小黑", "小黑", "小黑小黑", "小黑你好", "你好小智"}
MEETING = Path("data/正在开会.json")  # 大脑放在这儿，表示正在记会议
REPLIES = ("在呢。", "我在。")  # 改这里时，xiaohei_tts.py 的 GREETINGS 一起改

# 小智服务器调用大模型时不带连接对象，而下发动作要用它。
# chat() 和下面的 response() 在同一个线程里跑，所以在这里记一下当前连接。
if not getattr(ConnectionHandler, "_xiaohei_patched", False):
    _chat = ConnectionHandler.chat

    def chat(self, *args, **kwargs):
        previous = getattr(_local, "conn", None)
        _local.conn = self
        self._xiaohei_talked = True
        # 表情由小黑自己选，关掉服务器按 emoji 猜表情的逻辑
        self.features = {**(self.features or {}), "emoji": False}
        try:
            return _chat(self, *args, **kwargs)
        finally:
            _local.conn = previous
            # 服务器被叫醒后会有 2 秒不听，正好漏掉“在呢”之后的第一句话
            self.just_woken_up = False

    ConnectionHandler.chat = chat
    ConnectionHandler._xiaohei_patched = True


def _send(conn, message):
    asyncio.run_coroutine_threadsafe(conn.websocket.send(json.dumps(message, ensure_ascii=False)), conn.loop)


_brain = {}  # 大脑的地址，LLMProvider 建好时填


async def _subtitle(conn, text):
    """这句话开始念了，把字送上屏幕；长句子分页，按念的速度翻。"""
    try:
        if time.time() < getattr(conn, "_xiaohei_screen_until", 0) or not getattr(conn, "mcp_client", None):
            return  # 屏幕上是它特意写的字或画，别盖住
        async with httpx.AsyncClient(timeout=3, trust_env=False) as c:
            pages = (await c.post(_brain["subtitle"], json={"text": text})).json()["pages"]
        for p in pages:
            await _call_device(conn, "self.screen.show_bitmap", {"data": p["data"], "seconds": min(math.ceil(p["seconds"]) + 1, 60)})
            await asyncio.sleep(p["seconds"])
    except asyncio.CancelledError:
        raise
    except Exception as e:  # 字幕出不来不能影响说话
        logger.bind(tag=TAG).warning(f"字幕没送出去：{type(e).__name__} {e}")


if not getattr(audio_handle, "_xiaohei_patched", False):
    _send_tts = audio_handle.send_tts_message

    async def send_tts_message(conn, state, text=None):
        await _send_tts(conn, state, text)
        if state == "sentence_start" and text and _brain:
            old = getattr(conn, "_xiaohei_subtitle", None)
            if old:
                old.cancel()
            conn._xiaohei_subtitle = asyncio.create_task(_subtitle(conn, text))

    audio_handle.send_tts_message = send_tts_message
    audio_handle._xiaohei_patched = True


async def tell_brain(name, body, tries=1):
    """跟大脑说一声，返回它的回话；没送到就再试，都不成返回 None。"""
    for k in range(tries):
        try:
            async with httpx.AsyncClient(timeout=5, trust_env=False) as c:
                r = await c.post(_brain[name], json=body)
                r.raise_for_status()
                return r.json() if r.content else {}
        except (httpx.HTTPError, KeyError, ValueError) as e:
            logger.bind(tag=TAG).warning(f"没跟大脑说成 {name}：{type(e).__name__} {e}")
            await asyncio.sleep(3 * (k + 1) if k + 1 < tries else 0)
    return None


async def _in_meeting(conn):
    """开会时每十秒报一次平安，把“正在记”写上屏幕。"""
    try:
        while MEETING.exists() and not conn.stop_event.is_set():
            at = getattr(conn, "_xiaohei_tape_at", 0)
            r = await tell_brain("meeting", {"age": time.time() - at if at else None})
            if r and r.get("data") and getattr(conn, "mcp_client", None) and not conn.client_is_speaking and time.time() >= getattr(conn, "_xiaohei_screen_until", 0):
                await _call_device(conn, "self.screen.show_bitmap", {"data": r["data"], "seconds": 14})
            await asyncio.sleep(10)
    except Exception as e:
        logger.bind(tag=TAG).warning(f"开会时没报上平安：{type(e).__name__} {e}")


async def _hang_up_if_silent(conn):
    """小黑主动说完一句后会自己接通来听回话。没人说话就收线，不用等服务器默认的 60 秒。
    有没有人说话以服务器的检测为准：固件那个太灵，一点杂音就当有人。"""
    try:
        async with httpx.AsyncClient(timeout=3, trust_env=False) as c:
            seconds = (await c.post(_brain["listening"], json={"device": conn.device_id})).json()["seconds"]
        if not seconds:
            conn._xiaohei_called = True
            return  # 是按键叫醒的，照常等
        start = time.time()
        while not getattr(conn, "_xiaohei_talked", False) and not conn.stop_event.is_set() and not MEETING.exists():
            last = getattr(conn, "vad_last_voice_time", 0) / 1000
            if time.time() > max(start + seconds, last + 8 if last > start else 0):
                logger.bind(tag=TAG).info(f"没人接话，{time.time() - start:.0f} 秒后收线")
                await conn.close(conn.websocket)
                return
            await asyncio.sleep(0.2)
    except Exception as e:
        logger.bind(tag=TAG).warning(f"收线检查没做成：{type(e).__name__} {e}")


def _new_listen(conn):
    conn._xiaohei_listen = object()  # 旧听写即使晚到，也不能交给新一轮
    conn._xiaohei_answering = 0
    conn._xiaohei_held = None


if not getattr(ListenTextMessageHandler, "_xiaohei_patched", False):
    _listen = ListenTextMessageHandler.handle

    async def handle(self, conn, msg):
        if not hasattr(conn, "_xiaohei_born"):
            conn._xiaohei_born = time.time()
        conn.websocket.close_timeout = 1  # 默认收线后还要等 10 秒才真断，这期间叫它没反应
        if msg.get("state") in ("start", "detect"):
            _new_listen(conn)
        if msg.get("state") == "detect":  # 后面马上还有一条 start，别在那儿清掉；用完由 response() 清
            conn._xiaohei_called = True
            conn._xiaohei_open = (time.time() - 0.3, time.time() + 8, False)
        await _listen(self, conn, msg)
        if MEETING.exists() and (not getattr(conn, "_xiaohei_meeting", None) or conn._xiaohei_meeting.done()):
            conn._xiaohei_meeting = asyncio.create_task(_in_meeting(conn))
        if msg.get("state") == "detect":
            conn._xiaohei_talked = True  # 是喊名字叫醒的
        elif msg.get("state") == "start" and not getattr(conn, "_xiaohei_talked", False) and not hasattr(conn, "_xiaohei_watch"):
            conn._xiaohei_watch = asyncio.create_task(_hang_up_if_silent(conn))

    _abort = AbortTextMessageHandler.handle

    async def abort(self, conn, msg):
        if msg.get("reason") == "wake_word_detected":  # 正听着的时候喊了名字：它会从头收音，“小黑”两个字留不下来，记着是喊了它
            _new_listen(conn)
            conn._xiaohei_open = (time.time() - 0.3, time.time() + 8, True)
            conn._xiaohei_called = True
        await _abort(self, conn, msg)

    AbortTextMessageHandler.handle = abort
    ListenTextMessageHandler.handle = handle
    ListenTextMessageHandler._xiaohei_patched = True


async def _call_device(conn, name, args):
    call_id = await conn.mcp_client.get_next_id()
    await conn.websocket.send(json.dumps({"type": "mcp", "payload": {
        "jsonrpc": "2.0", "id": call_id, "method": "tools/call",
        "params": {"name": name, "arguments": args}}}, ensure_ascii=False))


class LLMProvider(LLMProviderBase):
    supports_cancel_check = True

    def __init__(self, config):
        self.url = os.environ.get("XIAOHEI_BRAIN") or config["url"]  # 云上那台的大脑在另一个地址
        for name in ("subtitle", "listening", "said", "heard", "meeting"):
            _brain[name] = self.url.rsplit("/", 1)[0] + "/" + name
        self.client = httpx.Client(timeout=httpx.Timeout(90, connect=3), trust_env=False)

    @staticmethod
    def _last_user_text(dialogue):
        for m in reversed(dialogue):
            if m.get("role") == "user":
                text = m.get("content") or ""
                try:  # 开了声纹时，内容是 {"speaker":..., "content":...}
                    data = json.loads(text)
                    if isinstance(data, dict) and "content" in data:
                        return str(data["content"])
                except ValueError:
                    pass
                return text
        return ""

    def response(self, session_id, dialogue, **kwargs):
        conn = getattr(_local, "conn", None)
        cancelled = kwargs.get("cancel_check", lambda: getattr(conn, "client_abort", False))
        text = self._last_user_text(dialogue)
        if getattr(conn, "_xiaohei_rec_done", False):
            conn._xiaohei_rec_done = False
            line = "够了，录好了。等登记上，我一听声音就知道是谁。"
            try:  # 这句没经过大脑，告诉它一声，不然接着问“录上了吗”它会说没有
                self.client.post(_brain["said"], json={"device": conn.device_id, "text": line}, timeout=2).raise_for_status()
            except httpx.HTTPError as e:
                logger.bind(tag=TAG).warning(f"没告诉大脑录好了：{type(e).__name__} {e}")
            yield line
            return
        called, meeting = getattr(conn, "_xiaohei_called", False), MEETING.exists()
        if conn is not None:
            conn._xiaohei_called = False
        if re.sub(r"\W", "", text) in CALLS:
            if not (meeting and called):  # 开会时断了线、大脑叫它接着听的，不出声
                if conn is not None:
                    conn._xiaohei_called = True   # 光喊了名字，下一句才是正题，还算刚喊醒
                yield random.choice(REPLIES)
            return
        body = {"device": getattr(conn, "device_id", None), "text": text, "called": called}   # called：刚喊醒它，这是头一句
        if getattr(conn, "_xiaohei_voice", None):  # 听声音认出来的人，xiaohei_asr.py 放的
            body["voice"], conn._xiaohei_voice = conn._xiaohei_voice, None
        spoke = False
        try:
            with self.client.stream("POST", self.url, json=body) as r:
                r.raise_for_status()
                for line in r.iter_lines():
                    if cancelled():
                        return
                    if not line:
                        continue
                    ev = json.loads(line)
                    if ev["t"] == "text":
                        spoke = True
                        yield ev["v"]
                    elif conn is None:
                        continue
                    elif ev["t"] == "emotion":
                        _send(conn, {"type": "llm", "emotion": ev["v"], "text": "", "session_id": conn.session_id})
                    elif ev["t"] == "bye":
                        conn.close_after_chat = True
                    elif ev["t"] == "tool" and getattr(conn, "mcp_client", None):
                        if ev["name"] in ("self.screen.show_bitmap", "self.screen.countdown"):
                            conn._xiaohei_screen_until = time.time() + ev["args"].get("seconds", 8)
                        asyncio.run_coroutine_threadsafe(_call_device(conn, ev["name"], ev["args"]), conn.loop)
        except httpx.HTTPError as e:
            logger.bind(tag=TAG).error(f"连不上小黑大脑: {type(e).__name__} {e}")
            yield "我的脑子没连上，看看我的程序开着没有。"
        if conn is not None and not spoke:
            conn._xiaohei_asked = False  # 没接：开会时接下来的话照常只记下
