"""微信上发图、发语音的测试，不联网、不花额度：.venv/bin/python test_made.py"""
import asyncio
import base64
import io
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import aiohttp
from aiohttp import web
from PIL import Image

import brain
import made
import notices
import pc
from link import Link
from notebook import Notebook
from store import Store

LOG = io.StringIO()
logging.basicConfig(stream=LOG, level=logging.DEBUG, format="%(message)s")
KEY = "sk-" + "ab12" * 12
b64 = lambda b: base64.b64encode(b).decode()
opened = lambda a: Image.open(io.BytesIO(base64.b64decode(a["data"])))


def png(size=(1024, 1024), noise=False, clear=False):
    img = Image.effect_noise(size, 90).convert("RGB") if noise else Image.new("RGBA", size, (0, 0, 0, 0)) if clear else Image.new("RGB", size, "red")
    out = io.BytesIO(); img.save(out, "PNG"); return out.getvalue()


# ---------- 拆语音 ----------
assert made.pieces("") == made.pieces("。。\n") == made.pieces(None) == [] and made.pieces("早点睡。") == ["早点睡。"] and made.pieces("**早点**睡") == ["早点睡"]
long = "今天的活都干完了，你看一眼就行。" * 40; p = made.pieces(long); assert "".join(p) == long and len(p) == 3 and all(len(x) <= made.PIECE and x.endswith("。") for x in p)
assert [len(x) for x in made.pieces("字" * 600)] == [280, 280, 40] and made.pieces("行！好？嗯；\n走") == ["行！好？嗯；\n走"]
A = lambda n: {"type": "image", "data": "A" * n}
assert made.fit([A(9)] * 6) == ([A(9)] * 4, [A(9)] * 2) and [len(x) for x in made.fit([A(800_000)] * 3)] == [1, 2] and made.fit([]) == ([], []) and made.LOAD == notices.ROOM
print("拆语音测试通过")


# ---------- 画图：假的接口 ----------
class Fake:
    def __init__(self): self.plan, self.asked, self.slow = [], [], 0
    async def up(self):
        app = web.Application(); app.add_routes([web.post("/v1/images/generations", self.h)]); self.run = web.AppRunner(app); await self.run.setup(); s = web.TCPSite(self.run, "127.0.0.1", 0); await s.start()
        self.cfg = {"url": f"http://127.0.0.1:{s._server.sockets[0].getsockname()[1]}/", "key": KEY}
    async def h(self, req):
        assert req.headers["Authorization"] == f"Bearer {KEY}"; self.asked.append(await req.json()); await asyncio.sleep(self.slow)
        do = self.plan.pop(0) if self.plan else png()
        return web.Response(status=do, text=f"出错 {KEY}") if isinstance(do, int) else web.json_response(do) if isinstance(do, dict) else web.json_response({"data": [{"b64_json": b64(do)}]})


async def drawing():
    f = Fake(); await f.up(); nap = asyncio.sleep; made.asyncio = SimpleNamespace(**{k: getattr(asyncio, k) for k in ("to_thread", "gather", "TimeoutError")}, sleep=lambda s: nap(0))
    a = await made.picture("猫", "横", f.cfg); q = f.asked[-1]
    assert a["type"] == "image" and opened(a).format == "JPEG" and q["model"] == "gpt-image-2.6-sunburst" and q["quality"] == "max" and q["complexity"] == "high" and q["size"] == "1536x1024" and q["response_format"] == "b64_json"
    for shape, size in (("竖", "1024x1536"), ("方", "1024x1024"), (None, "1024x1024"), ("乱写", "1024x1024")): await made.picture("猫", shape, f.cfg); assert f.asked[-1]["size"] == size
    f.plan = [png(clear=True)]; assert opened(await made.picture("猫", "方", f.cfg)).getpixel((5, 5)) == (255, 255, 255)                    # 透明的垫白，不是黑的
    f.plan = [png((2400, 1600), noise=True)]; a = await made.picture("猫", "方", f.cfg); assert max(opened(a).size) == 1536 and len(base64.b64decode(a["data"])) < 900_000
    f.plan = [503, png()]; n = len(f.asked); await made.picture("猫", "方", f.cfg); assert len(f.asked) == n + 2                                  # 忙就再试一次
    for plan, say, times in (([500, 429], "忙", 2), ([400], "400", 1), ([{"data": [{"url": "https://a.com/x.png"}]}], "没给图", 1), ([{"error": "x"}], "没给图", 1), ([b"\x89PNG" + b"x" * 99], "打不开", 1)):
        f.plan, n = plan, len(f.asked)
        try: await made.picture("猫", "方", f.cfg); assert False, plan
        except made.NotMade as ex: assert say in str(ex) and len(f.asked) == n + times and KEY not in str(ex), (plan, ex)
    made.TIMEOUT, old, f.slow = 0.3, made.TIMEOUT, 1
    try: await made.picture("猫", "方", f.cfg); assert False
    except made.NotMade as ex: assert "没画出来" in str(ex) or "还没画出来" in str(ex)
    made.TIMEOUT, f.slow = old, 0
    try: await made.picture("猫", "方", {"url": "http://127.0.0.1:9", "key": KEY}); assert False
    except made.NotMade as ex: assert "连不上" in str(ex)
    assert KEY not in LOG.getvalue(); await f.run.cleanup(); made.asyncio = asyncio
asyncio.run(drawing())
print("画图测试通过")


# ---------- 整条路走一遍：大脑、小助手都是真的，claude、画图接口、豆包是假的 ----------
async def until(ok, sec=8):
    end = time.time() + sec
    while not ok():
        assert time.time() < end, "等太久"
        await asyncio.sleep(0.02)


async def whole():
    with tempfile.TemporaryDirectory() as t:
        t = Path(os.path.realpath(t)); far, near = t / "云", t / "win"; far.mkdir(); near.mkdir(); f = Fake(); await f.up()
        brain.STORE, brain.NOTEBOOK, brain.DATA, brain.CFG["quiet_hours"], brain.CFG["projects"], brain.DRAW_KEY = Store(far), Notebook(far), far, None, {}, t / "画图.key"
        brain.LINK, brain.OTHER, brain.OTHER_WORD = Link("mac口令"), Link("", name=brain.WIN), far / "另一台口令.txt"; brain.OTHER_WORD.write_text("win口令")
        brain.OUTBOX, brain.ASKS = notices.Notices(far / "微信要说的.json"), brain.asks.Asks(far / "等点头.json"); brain.PEERS = brain.Peers({brain.MAC: brain.LINK, brain.WIN: brain.OTHER}, far / "互派.json", brain.NOTEBOOK, brain.peer_news)
        brain.OTHER.does = {"work": brain.got_work_there, "log": brain.got_log_there, "wechat": brain.got_wechat, "told": brain.got_told, "make": brain.got_make, "lately": brain.got_lately} | brain.PEERS.does(brain.WIN); brain.OTHER.came = brain.other_came
        dark = {"on": False}; brain.night = lambda: dark["on"]; mp3 = {"b": b"ID3" + os.urandom(900)}
        async def doubao(text): return mp3["b"]
        brain.doubao = doubao
        app = web.Application(); app.add_routes([web.get("/helper", brain.h_helper), web.route("*", "/mcp/{device}", brain.h_mcp)]); run = web.AppRunner(app); await run.setup(); s = web.TCPSite(run, "127.0.0.1", 0); await s.start(); at = f"127.0.0.1:{s._server.sockets[0].getsockname()[1]}"
        p = pc.PC({"brain_url": f"ws://{at}/helper", "word": "win口令", "port": 0, "projects": {}}, near, near / "对话", lambda: {}); prun, site = await p.serve(); here = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"; job = asyncio.create_task(p.link()); await until(lambda: brain.OTHER.online)
        async def http(how, url, **k):
            async with aiohttp.ClientSession() as c, c.request(how, url, headers={"Authorization": f"Bearer {p.key}"}, **k) as r: assert r.status == 200; return await r.json()
        async def rpc(who, method, **params): return (await http("POST", f"http://{at}/mcp/{who}", json={"id": 1, "method": method, "params": params}))["result"]
        use = lambda who, name, **a: rpc(who, "tools/call", name=name, arguments=a)
        async def fetch(): return (await http("GET", here + "/v1/notices?beat=0"))["items"]
        async def done(*ids): await http("POST", here + "/v1/notices/done", json={"ids": list(ids)})
        d, plan, told = brain.device(brain.WECHAT), {"use": [], "say": "好"}, []     # 假的 claude：照 plan 用工具，再说一句
        class Out:
            def __init__(self): self.q = asyncio.Queue()
            async def readline(self): return await self.q.get()
        async def send(o):
            told.append(o["message"]["content"]); d.back = [(await use(brain.WECHAT, n, **a))["content"][0]["text"] for n, a in plan["use"]]
            for e in ([{"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": plan["say"]}}}] if plan["say"] else []) + [{"type": "result"}]: d.proc.stdout.q.put_nowait((json.dumps(e) + "\n").encode())
        async def start(): d.proc, d.turns, d.known, d.heard = SimpleNamespace(stdout=Out(), returncode=None, pid=0), 0, brain.STORE.memories(), 0.0; d.seen_work, d.persona = "", brain.digest(brain.persona())
        async def stop(): d.proc = None
        d._send, d.start, d.stop = send, start, stop
        async def say(text, *uses, reply="好"):
            plan["use"], plan["say"] = list(uses), reply
            return (await http("POST", here + "/v1/chat/completions", json={"messages": [{"role": "system", "content": f"交给小黑：{p.key}"}, {"role": "user", "content": text}]}))["choices"][0]["message"]
        draw, speak = lambda x="一只猫", **k: ("send_picture", {"prompt": x, **k}), lambda x: ("send_voice", {"text": x})

        # 没有附件的老样子不变；发语音只给微信上那段用，桌上看不到、硬叫也不行
        assert await say("在吗") == {"role": "assistant", "content": "好"}
        names = lambda r: {x["name"] for x in r["tools"]}; wx, dk = names(await rpc(brain.WECHAT, "tools/list")), names(await rpc("desk", "tools/list")); assert wx - dk == brain.ON_WECHAT_ONLY and dk - wx == brain.AT_DESK_ONLY
        brain.device("desk").who = "主角色"; assert all("只有在微信上" in x for x in [(await use("desk", n, prompt="x", text="x"))["content"][0]["text"] for n in brain.ON_WECHAT_ONLY])
        # 没配接口
        assert (await say("画只猫", draw())) == {"role": "assistant", "content": "好"} and "还没配" in d.back[0] and not f.asked; brain.DRAW_KEY.write_text(json.dumps(f.cfg))
        # 语音：跟着回话走，只发语音时字是空的；太长、没合成就照实说
        r = await say("念一下", speak("早点睡。"), reply=""); assert r == {"role": "assistant", "content": "", "attachments": [{"type": "voice", "data": b64(mp3["b"]), "text": "早点睡。"}]}, r
        r = await say("念长的", speak(long), reply="念完了"); assert r["content"] == "念完了" and "".join(a["text"] for a in r["attachments"]) == long and len(r["attachments"]) == 3
        assert "attachments" not in await say("更长", speak(long * 2)) and "太长" in d.back[0] and "attachments" not in await say("空的", speak("。")) and "没写" in d.back[0]
        mp3["b"], keep = b"", mp3["b"]; assert "attachments" not in await say("念", speak("好")) and "没合成" in d.back[0] and not d.made; mp3["b"] = keep
        r = await say("念两段", speak("一。"), speak("二。")); assert [a["text"] for a in r["attachments"]] == ["一。", "二。"] and "attachments" not in await say("还有吗")                                  # 发过的不会再带
        # 画图：先回一句，画好了另外送过去；送到了，两头盘上都不留图
        f.slow = 0.3; r = await say("画只猫", draw("一只橘猫", shape="竖"), draw("再来一只"), reply="在画"); assert r == {"role": "assistant", "content": "在画"} and "自动发给他" in d.back[0] and "还在画" in d.back[1] and await fetch() == []
        await until(lambda: p.notices.items); f.slow = 0; got = await fetch(); assert len(got) == 1 and set(got[0]) == {"id", "text", "attachments"} and got[0]["text"] == "画好了，你看。" and opened(got[0]["attachments"][0]).format == "JPEG" and f.asked[-1]["prompt"] == "一只橘猫" and f.asked[-1]["size"] == "1024x1536"
        img = got[0]["attachments"][0]["data"]; disk = lambda: "".join(x.read_text(errors="replace") for x in t.rglob("*") if x.is_file()); assert img[:200] in disk()
        await done(got[0]["id"]); await until(lambda: not brain.OUTBOX.items); assert img[:200] not in disk() and img[:200] not in LOG.getvalue(); await say("不错"); assert "你刚才主动说过：画好了" in told[-1]
        # 没画成也告诉他
        f.plan = [400]; await say("画", draw()); await until(lambda: p.notices.items); got = await fetch(); assert "没画成" in got[0]["text"] and "attachments" not in got[0]; await done(got[0]["id"]); await until(lambda: not brain.OUTBOX.items)
        # 密码进不了画图接口
        await say("画", draw("牌子上写 密码是 sample123")); await until(lambda: p.notices.items); assert "sample123" not in f.asked[-1]["prompt"]; await done((await fetch())[0]["id"]); await until(lambda: not brain.OUTBOX.items)
        # 图多一趟装不下：先给装得下的，发掉了再给后面的，一张不丢
        for n in range(3): brain.OUTBOX.add(f"第{n}张", draw=True, attachments=[A(700_000)])
        await brain.hand_over(); assert [i["text"] for i in await fetch()] == ["第0张", "第1张"]; await done(*[i["id"] for i in await fetch()]); await until(lambda: [i["text"] for i in p.notices.items] == ["第2张"]); await done((await fetch())[0]["id"]); await until(lambda: not brain.OUTBOX.items)
        # 夜里：赶得上就跟着这句走，赶不上就等他下一句；都不留到早上再发一遍
        dark["on"] = True; r = await say("画", draw(), reply="给"); assert r["content"] == "给" and [a["type"] for a in r["attachments"]] == ["image"] and "跟着你这句" in d.back[0] and not brain.OUTBOX.items; await until(lambda: not p.notices.items)
        old, brain.WECHAT_WAIT, f.slow = brain.WECHAT_WAIT, 8.2, 0.6; r = await say("画", draw(), reply="还在画"); assert "attachments" not in r and "再发你一句" in d.back[0]; await until(lambda: brain.OUTBOX.items); brain.WECHAT_WAIT, f.slow = old, 0
        r = await say("好了吗", reply="好了"); assert r["content"] == "好了" and len(r["attachments"]) == 1 and not brain.OUTBOX.items; await until(lambda: not p.notices.items)
        f.plan = [400]; r = await say("画", draw(), reply="唉"); assert "没画成" in r["content"] and "attachments" not in r
        brain.OUTBOX.add("会员中心干完了，等你看。"); assert "会员中心" not in (await say("嗯"))["content"] and len(brain.OUTBOX.items) == 1; brain.OUTBOX.drop(lambda i: True); dark["on"] = False         # 别的通知夜里不捎带
        # 群里借用：只给做好的东西；不进大脑、不留聊天记录；次数不限；不对的、忙的、没成的都说得出原因
        make = lambda **a: http("POST", here + "/v1/make", json=a); n, logs = len(told), lambda: "".join(x.read_text() for x in (far / "聊天").rglob("*.md")); was = logs()
        assert await make(kind="voice", text="大家好。") == {"attachments": [{"type": "voice", "data": b64(mp3["b"]), "text": "大家好。"}]}
        r = await make(kind="picture", text="群里要的狗，密码是 sample123", shape="竖"); assert opened(r["attachments"][0]).format == "JPEG" and f.asked[-1]["size"] == "1024x1536" and "sample123" not in f.asked[-1]["prompt"]
        for a, why in (({"kind": "读文件", "text": "x"}, "没写清楚"), ({"kind": "voice"}, "没写清楚"), ({"kind": "voice", "text": "。"}, "没写要说"), ({"kind": "voice", "text": long * 2}, "太长"), ({}, "没写清楚")): r = await make(**a); assert r["attachments"] == [] and why in r["why"], (a, r)
        for kind, most in (("picture", 61), ("voice", 101)):
            for _ in range(most): r = await make(kind=kind, text="再来"); assert r["attachments"], r
        f.plan = [400]; r = await make(kind="picture", text="狗"); assert "400" in r["why"]; f.slow = 0.4; a, b_ = await asyncio.gather(make(kind="picture", text="狗"), make(kind="picture", text="猫")); assert sorted(len(x["attachments"]) for x in (a, b_)) == [0, 1] and "没做完" in (a.get("why") or b_.get("why")); f.slow = 0
        assert len(told) == n and logs() == was and not brain.OUTBOX.items and "群里要的狗" not in LOG.getvalue() and not brain.GUEST_BUSY
        async with aiohttp.ClientSession() as c:
            async with c.post(here + "/v1/make", json={"kind": "voice", "text": "x"}, headers={"Authorization": "Bearer 不对"}) as r: assert r.status == 401
            for bad in ("坏", "[1]"):
                async with c.post(here + "/v1/make", data=bad, headers={"Authorization": f"Bearer {p.key}"}) as r: assert r.status == 400
        # 聊天记录里写得出画了什么、念了什么；叫它别记就都不记
        log = "".join(x.read_text() for x in (far / "聊天").rglob("*.md")); assert "（画图：一只橘猫）" in log and "（发了语音：早点睡。）" in log
        d.log_off = True; await say("悄悄念", speak("悄悄话。")); assert "悄悄话" not in "".join(x.read_text() for x in (far / "聊天").rglob("*.md")) and not d.did
        q = brain.system_prompt(brain.WECHAT); assert "send_voice" in q and "send_picture" in q and "你自己只会发字" not in q and "send_voice" not in brain.system_prompt() and "send_wechat" in brain.system_prompt() and KEY not in LOG.getvalue()
        job.cancel(); await asyncio.gather(job, return_exceptions=True); await prun.cleanup(); await run.cleanup(); await f.run.cleanup()
asyncio.run(whole())
assert "Traceback" not in LOG.getvalue(), LOG.getvalue()[-3000:]
print("微信发图、发语音测试通过")
