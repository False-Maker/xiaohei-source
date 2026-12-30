"""语音那头：喊名字叫醒的、按键叫醒的，头一句要告诉大脑“刚喊醒”。小智服务器是假的，插件是真的。
  .venv/bin/python test_ears.py
"""
import asyncio
import importlib.util
import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace


def fake(name, **has):
    m = types.ModuleType(name)
    m.__dict__.update(has)
    sys.modules[name] = m
    return m


quiet = SimpleNamespace(bind=lambda **_: SimpleNamespace(info=print, warning=print, error=print))


async def nothing(self, conn, msg): pass
Listen, Abort = (type(n, (), {"handle": nothing}) for n in ("Listen", "Abort"))
Conn = type("Conn", (), {"chat": lambda self, *a: None})
fake("httpx", Client=lambda **_: None, Timeout=lambda *_, **__: None, HTTPError=OSError, AsyncClient=None)   # 大脑这边没装它
for n in ("core", "core.handle", "core.handle.textHandler", "core.providers", "core.providers.llm", "config"): fake(n)
sys.modules["core.handle"].sendAudioHandle = fake("core.handle.sendAudioHandle", sendAudioMessage=nothing, sendAudio=nothing, send_tts_message=nothing)
fake("config.logger", setup_logging=lambda: quiet); fake("core.connection", ConnectionHandler=Conn); fake("core.providers.llm.base", LLMProviderBase=object)
fake("core.handle.textHandler.abortMessageHandler", AbortTextMessageHandler=Abort); fake("core.handle.textHandler.listenMessageHandler", ListenTextMessageHandler=Listen)
spec = importlib.util.spec_from_file_location("ears", Path(__file__).parent.parent / "server/xiaohei_llm/xiaohei.py")
ears = importlib.util.module_from_spec(spec); spec.loader.exec_module(ears)

told = []


class Reply:
    def __enter__(self): return self
    def __exit__(self, *_): pass
    def raise_for_status(self): pass
    def iter_lines(self): return iter([json.dumps({"t": "text", "v": "好"})])


llm = ears.LLMProvider({"url": "http://x/chat"}); llm.client = SimpleNamespace(stream=lambda how, url, json: told.append(json) or Reply())


async def whole():
    seconds = [6]

    class Web:   # 大脑说这回是主动开口后在听（几秒），还是按键叫醒的（0）
        def __init__(self, **_): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass
        async def post(self, *_, **__): return SimpleNamespace(json=lambda: {"seconds": seconds[0]})
    ears.httpx.AsyncClient = Web
    async def shut(_): pass
    new = lambda: SimpleNamespace(websocket=SimpleNamespace(), device_id="d", stop_event=asyncio.Event(), close=shut, session_id="s")
    def say(conn, text):
        ears._local.conn = conn; out = "".join(llm.response("s", [{"role": "user", "content": text}])); ears._local.conn = None; return out
    # 喊名字叫醒：应一声“在呢”以后，下一句才是正题，还算刚喊醒；再下一句就不算了
    c = new(); c._xiaohei_answering = 12345; c._xiaohei_held = {"text": "上次的半句话"}
    await Listen().handle(c, {"state": "detect"}); assert not c._xiaohei_answering and not c._xiaohei_held
    c._xiaohei_answering = 23456; turn = c._xiaohei_listen
    await Listen().handle(c, {"state": "start"}); assert not c._xiaohei_answering and c._xiaohei_listen is not turn
    assert say(c, "小黑小黑") in ears.REPLIES and not told; assert say(c, "Go ahead.") == "好" and say(c, "然后呢") == "好" and [t["called"] for t in told] == [True, False], told
    # 正听着又喊了一声，也算
    turn = c._xiaohei_listen
    await Abort().handle(c, {"reason": "wake_word_detected"}); assert c._xiaohei_listen is not turn
    say(c, "停"); assert told[-1]["called"]; await Abort().handle(c, {"reason": "别的"}); say(c, "停"); assert not told[-1]["called"]
    # 按键叫醒的算；它自己主动说完话在听的，不算
    for seconds[0], ok in ((0, True), (6, False)):
        c = new(); await Listen().handle(c, {"state": "start"}); await asyncio.sleep(0.05); say(c, "几点了"); assert told[-1]["called"] == ok, seconds; c.stop_event.set()
    await asyncio.sleep(0.3)


asyncio.run(whole())
print("刚喊醒测试通过")
