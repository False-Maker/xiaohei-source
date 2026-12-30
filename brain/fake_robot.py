"""假机器人：没有硬件也能测整条链路。用法：.venv/bin/python fake_robot.py "你好小黑，往前走一步" ["第二句" ...]

连云上那种：XIAOHEI_CLOUD=https://127.0.0.1:9443 XIAOHEI_WORD=机器人口令，证书用 cloud/certs/ca.crt。"""
import asyncio, ctypes.util, json, os, ssl, sys, time
from pathlib import Path
_find = ctypes.util.find_library
ctypes.util.find_library = lambda n: "/opt/homebrew/lib/libopus.dylib" if n == "opus" else _find(n)
import aiohttp, edge_tts, opuslib_next, websockets
import config
CFG = config.load()
CLOUD, WORD = os.environ.get("XIAOHEI_CLOUD"), os.environ.get("XIAOHEI_WORD")
SAFE = ssl.create_default_context(cafile=str(Path(__file__).parent.parent / "cloud" / "certs" / "ca.crt")) if CLOUD else None
MAC = "02:00:00:00:00:01"

async def speech(text):
    mp3 = b""
    async for c in edge_tts.Communicate(text, "zh-CN-XiaoxiaoNeural", proxy=CFG.get("proxy") or None).stream():
        if c["type"] == "audio": mp3 += c["data"]
    p = await asyncio.create_subprocess_exec("ffmpeg","-v","error","-i","pipe:0","-f","s16le","-ac","1","-ar","16000","pipe:1",stdin=-1,stdout=-1)
    pcm, _ = await p.communicate(mp3)
    enc = opuslib_next.Encoder(16000, 1, "voip")
    pcm += b"\0" * 1920 * 20
    return [enc.encode(pcm[i:i+1920], 960) for i in range(0, len(pcm) - 1919, 1920)]

async def main(lines):
    clips = await asyncio.gather(*(speech(l.lstrip("!")) for l in lines))
    async with aiohttp.ClientSession(trust_env=False) as s:
        who = {"Device-Id": MAC} | ({"Authorization": f"Bearer {WORD}"} if CLOUD else {})
        async with s.post(f"{CLOUD or 'http://127.0.0.1:' + str(CFG['lan_port'])}/ota/", json={"application": {"version": "1.0.0"}}, headers=who, ssl=SAFE or True) as r:
            r.raise_for_status()
            url = (await r.json())["websocket"]["url"]
    async with websockets.connect(url, ssl=SAFE, additional_headers=who | {"Client-Id": "test", "Protocol-Version": "1"}, proxy=None) as ws:
        await ws.send(json.dumps({"type":"hello","version":1,"features":{"mcp":True},"transport":"websocket","audio_params":{"format":"opus","sample_rate":16000,"channels":1,"frame_duration":60}}))
        for line, frames in zip(lines, clips):
            cut = line.startswith("!")
            print(f"\n>> 我说：{line}")
            sid = None; audio = 0; t0 = None; sending = None
            async def send():
                nonlocal t0
                await ws.send(json.dumps({"type":"listen","state":"start","mode":"auto"}))
                n = len(frames) - 20
                for k, f in enumerate(frames):
                    if k == n: t0 = time.time()
                    await ws.send(f); await asyncio.sleep(0.058)
            while True:
                if sending is None: sending = asyncio.create_task(send())
                m = await asyncio.wait_for(ws.recv(), 60)
                since = f"{time.time()-t0:5.1f}s" if t0 else "  -  "
                if isinstance(m, bytes):
                    audio += 1
                    if audio == 1: print(f"[{since}] 开始出声")
                    if cut and audio == 25:
                        cut = False; print(f"[{since}] （打断它）")
                        await ws.send(json.dumps({"type": "abort", "reason": "wake_word_detected"}))
                    continue
                d = json.loads(m)
                if d["type"] == "mcp":
                    p = d["payload"]
                    if p.get("method") == "initialize": res = {"protocolVersion":"2024-11-05","capabilities":{"tools":{}},"serverInfo":{"name":"fake","version":"1"}}
                    elif p.get("method") == "tools/list": res = {"tools":[{"name":"self.chassis.move","description":"m","inputSchema":{"type":"object","properties":{}}}]}
                    else:
                        if "id" in p: print(f"[{since}] 动作 {p['params']['name']} {str(p['params']['arguments'])[:60]}")
                        res = {"content":[{"type":"text","text":"true"}],"isError":False}
                    if "id" in p: await ws.send(json.dumps({"type":"mcp","payload":{"jsonrpc":"2.0","id":p["id"],"result":res}}))
                elif d["type"] == "stt": print(f"[{since}] 听成：{d['text']}")
                elif d["type"] == "llm": print(f"[{since}] 表情 {d.get('emotion')}")
                elif d["type"] == "tts" and d["state"] == "sentence_start": print(f"[{since}] 念：{d.get('text')}")
                elif d["type"] == "tts" and d["state"] == "stop": print(f"[{since}] 说完，共 {audio*0.06:.1f} 秒声音"); break
            await sending
asyncio.run(main(sys.argv[1:]))
