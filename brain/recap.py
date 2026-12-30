"""Mac 上这头的会议：把云上的录音取回来，用现成的会议纪要工具（分得清是谁说的）再出一版，存进 文稿/会议记录，也送一份回云上。

一步一步都落在 data/助手/会议/ 里，中途关机、断线，下次接着做。
"""
import asyncio
import base64
import json
import logging
import os
import re
import signal
import time
from pathlib import Path

from cli import claude_env, find_claude
from store import write_atomic
from wire import Gone, Refused

log = logging.getLogger("recap")
TRIES, WAIT = 5, 600   # 没转成多半是断网或者豆包出故障：隔 10、20、30、40 分钟各再试一次


class Recap:
    def __init__(self, data, cfg, call, notify=None):
        """call(做什么, 秒数, **参数)：叫云上的大脑。notify(话)：弹一条通知。"""
        self.dir, self.empty, self.call, self.notify, self.cfg = data / "助手" / "会议", data / "empty", call, notify, cfg
        self.tool = Path(cfg.get("meeting_tool") or "~/projects/meeting-minutes/meeting").expanduser()
        self.out = Path(cfg.get("meeting_out") or "~/Documents/会议记录").expanduser()

    async def once(self):
        for m in await self.call("meetings", 20) or []:
            await self.fetch(m)
        for f in sorted(self.dir.glob("*.json")):
            await self.make(f)

    async def fetch(self, m):
        if not re.fullmatch(r"[\d-]+", m["id"]):
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        part, done = self.dir / f"{m['id']}.part", self.dir / f"{m['id']}.ogg"
        if m["size"] and not done.exists():
            with open(part, "ab") as f:
                while f.tell() < m["size"]:
                    b = base64.b64decode(await self.call("meeting_piece", 60, id=m["id"], at=f.tell()))
                    if not b:
                        raise OSError("录音没取全")
                    f.write(b)
            os.replace(part, done)
        write_atomic(self.dir / f"{m['id']}.json", json.dumps({**m, "tries": 0}, ensure_ascii=False))
        await self.call("meeting_taken", 20, id=m["id"])
        log.info("取回会议 %s，录音 %.1f MB", m["id"], m["size"] / 2 ** 20)

    async def make(self, f):
        m = json.loads(f.read_text(encoding="utf-8"))
        if time.time() < m.get("next", 0):
            return
        ogg, mine = self.dir / f"{m['id']}.ogg", Path(m["out"]) if m.get("out") else None
        if not mine:
            ok = False
            if ogg.exists() and self.tool.exists():
                ok, mine = await self._run(m, ogg)
                if not ok and m["tries"] + 1 < TRIES:
                    write_atomic(f, json.dumps({**m, "tries": m["tries"] + 1, "next": time.time() + WAIT * (m["tries"] + 1)}, ensure_ascii=False))
                    return
            mine = mine or self.out / m["id"]
            mine.mkdir(parents=True, exist_ok=True)
            if ogg.exists() and not list(mine.glob("*.ogg")):
                os.replace(ogg, mine / "录音.ogg")
            (mine / "云上先出的那版.txt").write_text(f"{m['first'] or '（没出成）'}\n\n———— 桌面小黑当场听到的 ————\n{m['script']}\n", encoding="utf-8")
            m |= {"out": str(mine), "ok": ok}
            write_atomic(f, json.dumps(m, ensure_ascii=False))
            ogg.unlink(missing_ok=True)   # 工具已经在结果目录里存了一份
        if m["ok"]:
            await self.call("meeting_better", 20, id=m["id"], text=(mine / "会议纪要.md").read_text(encoding="utf-8")[:200_000])
        f.unlink()
        log.info("会议 %s 收好了：%s", m["id"], mine)
        if self.notify:
            await self.notify(f"会议纪要在 文稿/会议记录/{mine.name}" if m["ok"] else f"会议录音在 文稿/会议记录/{mine.name}，细的纪要没出成")

    async def _run(self, m, ogg):
        """跑那个工具。返回 (成没成, 结果目录)。"""
        named = ogg.with_name("桌面小黑.ogg")
        os.replace(ogg, named)
        os.utime(named, (m["at"], m["at"]))   # 工具拿文件时间当开会时间
        shim = self.dir / "bin" / "open"      # 工具做完会弹出文件夹，别抢他正在用的窗口
        shim.parent.mkdir(exist_ok=True)
        shim.write_text("#!/bin/sh\nexit 0\n")
        shim.chmod(0o755)
        self.empty.mkdir(parents=True, exist_ok=True)
        env = await asyncio.to_thread(claude_env, self.cfg.get("proxy"))
        exe = find_claude(env.get("PATH"))
        env["PATH"] = ":".join(filter(None, (str(shim.parent), str(Path(exe).parent) if exe else "", env.get("PATH"), "/opt/homebrew/bin")))
        words = " ".join(["小黑", *(self.cfg.get("projects") or {})])
        p = await asyncio.create_subprocess_exec("/usr/bin/nice", "-n", "15", "/bin/bash", str(self.tool), str(named), "-w", words, cwd=self.empty, env=env, start_new_session=True,   # 在 empty 里跑，钩子就不会当成他在干活
                                                 stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        try:
            out, _ = await asyncio.wait_for(p.communicate(), 3 * 3600)
        finally:
            if p.returncode is None:
                os.killpg(p.pid, signal.SIGKILL)
                await p.wait()
            os.replace(named, ogg)
        out = out.decode(errors="replace")
        where = re.search(r"输出目录: (.+)", out)
        ok = p.returncode == 0 and bool(where) and (Path(where[1]) / "会议纪要.md").exists()
        if not ok:
            log.error("细的纪要没出成：%s", out[-400:])
        return ok, Path(where[1]) if where else None

    async def loop(self):
        while True:
            await asyncio.sleep(30)
            try:
                await self.once()
            except (Gone, Refused, OSError, ValueError, KeyError, asyncio.TimeoutError) as ex:
                if not isinstance(ex, Gone):
                    log.warning("会议没收好，等会儿再来：%s %s", type(ex).__name__, ex)
