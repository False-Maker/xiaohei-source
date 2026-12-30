#!/usr/bin/env python3
"""真试：假身子、假本子、真 Claude，执行本地提供的测试问题，看桌面小黑、微信小黑该不该开口、用没用对工具。改了大脑的提示词、工具，上线前跑一遍，一分钟左右。
  brain/.venv/bin/python 夜里/真试.py              全试
  brain/.venv/bin/python 夜里/真试.py 画屏幕上 …    只试这几题
题在 真试题.json：where 在哪说；stickers 微信上能发的表情包；people 认识的人，一人一行；who 听出是谁，没写就是主角色，空的是没听出；say 一句一句说，只看最后一句；woke 刚把它喊醒；
use 该用的工具（用上一个就行）；not 不该用的；silent 该不吭声；says、never 回话里该有、不该有的字（正则）。没过的再试两回，三回里过两回算过。
不碰真的本子、微信、机器人；画图是假的，派活、翻电脑都会说电脑没连着。喊不喊得应、声音好不好听，这儿试不出来。"""
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
BRAIN = Path(os.environ.get("XIAOHEI_BRAIN") or HERE.parent / "brain")


async def play(q, port, home):
    """说完这一题，返回 {用了哪些工具, 说了什么}。"""
    sys.path.insert(0, str(BRAIN))
    from aiohttp import web

    import brain
    import names
    used, d = [], brain.device("desk" if q["where"] == "桌上" else brain.WECHAT)
    brain.CFG["internal_port"], brain.CFG["quiet_hours"], brain.DRAW_KEY = port, None, home / "画.key"
    brain.DRAW_KEY.write_text("{}")
    brain.spread, real = lambda: None, brain.run_tool

    async def picture(*_):
        return {"type": "image", "data": "eA=="}

    async def run_tool(who, name, a):
        used.append(name)
        return await real(who, name, a)
    brain.made.picture, brain.run_tool = picture, run_tool
    app = web.Application()
    app.add_routes([web.route("*", "/mcp/{device}", brain.h_mcp)])
    run = web.AppRunner(app)
    await run.setup()
    await web.TCPSite(run, "127.0.0.1", port).start()
    brain.STORE.set_people(q.get("people") or [])
    if q["where"] == "桌上":
        d.last_poll = time.time() + 999
    for i, line in enumerate(q["say"]):
        used.clear()
        d.who, d.stickers = q.get("who", names.HIM), q.get("stickers", "")
        said = "".join([e["v"] async for e in d.chat(line, **({"woke": True} if q.get("woke") and i == 0 and "woke" in d.chat.__code__.co_varnames else {})) if e["t"] == "text"])
    await d.stop()
    await run.cleanup()
    return {"used": used, "said": said}


def once(q, port):
    """另开一个进程试一题，返回哪儿不对，空的就是过了。"""
    with tempfile.TemporaryDirectory() as t:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("XIAOHEI_", "CLAUDE"))} | {"XIAOHEI_DATA": t, "XIAOHEI_BRAIN": str(BRAIN)}
        r = subprocess.run([sys.executable, __file__, "--one", json.dumps(q, ensure_ascii=False), str(port), t], capture_output=True, text=True, env=env, cwd=BRAIN, timeout=180)
    try:
        got = json.loads(r.stdout.splitlines()[-1])
    except (IndexError, ValueError):
        return "没跑起来：" + (r.stderr or r.stdout)[-300:]
    used, said = got["used"], got["said"].strip()
    bad = [q.get("use") and not set(q["use"]) & set(used) and f"没用 {'、'.join(q['use'])}",
           (extra := set(q.get("not", ())) & set(used)) and f"不该用 {'、'.join(extra)}",
           bool(q.get("silent")) != (not said) and ("不该接" if said else "没吭声"),
           q.get("says") and not re.search(q["says"], said) and "没说到该说的",
           q.get("never") and re.search(q["never"], said) and "说了不该说的"]
    why = "；".join(filter(None, bad))
    return why and f"{why}。它说：{' '.join(said.split())[:160] or '（没接）'}，用了：{'、'.join(used) or '没用工具'}"


def main(only):
    qs = [q for q in json.loads((HERE / "真试题.json").read_text(encoding="utf-8")) if not only or q["id"] in only]
    start = time.time()
    with ThreadPoolExecutor(6) as pool:
        first = dict(zip([q["id"] for q in qs], pool.map(once, qs, range(18100, 18100 + len(qs)))))
        weak = [q for q in qs if first[q["id"]]]
        again = list(pool.map(once, weak * 2, range(18200, 18200 + 2 * len(weak))))
    lost = []
    for i, q in enumerate(weak):
        more = [again[i], again[i + len(weak)]]
        ok = not any(more)
        ok or lost.append(q["id"])
        print(f"{'过了，但有一回没做好' if ok else '没过'}：{q['id']}（{q['from']}）。{first[q['id']]}")
    print(f"{len(qs)} 题过了 {len(qs) - len(lost)} 题，用了 {time.time() - start:.0f} 秒。")
    sys.exit(bool(lost))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--one"]:
        print(json.dumps(asyncio.run(play(json.loads(sys.argv[2]), int(sys.argv[3]), Path(sys.argv[4]))), ensure_ascii=False))
    else:
        main(sys.argv[1:])
