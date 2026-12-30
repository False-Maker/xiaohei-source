"""电脑助手：待在主人的 Mac 上，替大脑动这台电脑，把电脑这边干了什么告诉大脑。

大脑在本机还是在云上，对它都一样：它主动连过去，断了就自己重连。喊我.sh、叫醒.sh 和 Claude Code 的钩子都找它（只听本机）。
原始对话和密码不离开这台电脑，送出去的都在 workspace.py 里收拾过。
"""
import asyncio
import json
import logging
import os
import shlex
import signal
import time
from pathlib import Path

from aiohttp import web

import agents
import config
import enroll
import handback
import hooks
import mac
from duty import Duty, word
from mirror import digest
from names import HERS, HIM, MAC
from night import Night
from recap import Recap
from side import Side
from store import Store, day_report, once, one_line, project_progress, write_atomic
from workspace import scrub
from wire import Gone, Refused

HERE = Path(__file__).resolve().parent
CFG = config.load()
DATA = Path(os.environ.get("XIAOHEI_DATA", HERE.parent / "data"))
log = logging.getLogger("helper")


def merge(base, mine, theirs):
    """两边各改过的同一份清单合起来：base 是上次对好的样子。哪边删了就算删，哪边加了就算加。"""
    keep = [x for x in base if x in mine and x in theirs]
    return keep + [x for x in dict.fromkeys(mine + theirs) if x not in base]


async def match(wire, f, theirs, have, put, **more):
    """两边各有一份的清单对齐，f 记着上次对好的样子。"""
    mine, base = have(), json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
    both = merge(base, mine, theirs)
    if more:   # 两头都改了同一个人，只留一行
        both = once(both)
    if both != theirs:
        theirs = (await wire.call("memories", was=theirs, now=both, **more))["people" if more else "lines"]
    if theirs == both:  # 刚好那边又改了，就等下一轮
        if both != mine:
            put(both)
        write_atomic(f, json.dumps(both, ensure_ascii=False))


class Helper(Side):
    FIXED = {"桌面机器人"}   # 改人设的规矩里指着它

    def __init__(self, cfg=CFG, data=DATA, root=None):
        super().__init__(MAC, cfg, data, root, cmd=str(HERE.parent / "xiaohei"))
        self.worker.handback = lambda id, job, text: handback.prepare(self, id, job, text)
        self.mac = mac.Mac(cfg.get("mac_apps_never") or (), cfg.get("mac_shortcuts"))
        self.store = Store(data)
        self.recap = Recap(data, cfg, self.ask_brain, self.mac.notify)   # 云上记的会议，取回来出细的纪要
        self.persona, self.bad = HERE / "人设.md", ""   # 人设的原件；没被收下的那一版，别老送
        self.does |= {"lock": self.mac.lock, "open": self.mac.open, "volume": self.mac.volume, "shortcut": self.mac.shortcut, "popup": self.mac.notify,
                     "windows": self.windows, "give": self.type_in, "say": self.say, "watching": self.watching,
                     "progress": self.progress, "commits": self.commits, "decide": self.decide}
        self._review = None   # 第一次查询才建缓存，关掉回顾就丢掉
        self.does['review'] = self.review
        self.nights = Night(self)
        self.does["night_report"] = self.nights.report
        self.posts = Duty()   # 总控：哪几个窗口在守着

    # ---- 大脑叫我做的 ----
    async def recall(self, words, project="", home=True, said=False):
        """said：是他本人在私聊或者桌上问的，他跟小黑聊过的原话也翻。微信群里、派的活都不带这个，翻不到。"""
        found = await super().recall(words, project, home)
        talk = await asyncio.to_thread(self.store.chats_find, words, HIM) if said else ""
        return found + (f"\n\n你们聊过的原话：\n{scrub(talk)}" if talk else "")

    async def review(self, mode='搜', words='', project='', days=7, personal=False):
        if not config.load().get('review'):
            self._review = None
            return '回顾已关闭。'
        try:
            if self._review is None:
                from review import Review
                self._review = Review(self.data, self.ask_brain, self.skip)
            return await self._review.query(mode, words, project, days, personal)
        except Exception as ex:
            log.warning('本地回顾不可用：%s', type(ex).__name__)
            return '回顾暂时不可用，原来的翻记录和本子照常。'

    async def windows(self, project):
        return await agents.windows(lambda path: bool(path) and self.names.spoken(path) == project)

    async def type_in(self, handle, text, typed=False):
        """给空着的窗口派活。typed：是他亲手打的字，不是语音转的。"""
        return await agents.give(handle, text, agents.WROTE if typed else agents.SPOKEN)

    async def say(self, sid, text, typed=False):
        """把他回的话打进那个窗口。"""
        if sid not in self.terms.items:
            return "没发：那个窗口不在 Orca 里，或者已经关了，得去电脑上回。"
        try:
            return await self.type_in(self.terms.items[sid][0], text, typed)
        except RuntimeError as ex:
            log.warning("话没打进去：%s", ex)
            return "没发：那个窗口找不到了，多半已经关了。"

    async def watching(self, sid):
        cwd = self.seen.get(sid, {}).get("cwd")
        return bool(cwd) and await agents.watching(cwd)

    # ---- 总控：别处停下来要拿主意的，先给他最近说过话的那个窗口（duty.py） ----
    async def duty(self, sid, key, cwd="", file=""):
        """窗口停着的时候每五秒来问一次。不往外带的目录，别处的事也不往里送。"""
        if self.private(cwd):
            return {"go": True}
        self.seen.setdefault(sid, {"cwd": cwd, "file": file})
        if ids := self.posts.due(sid):
            left = await self.tell("still", ids=ids)
            self.posts.keep(sid, ids if left is None else left)
        return self.posts.watch(sid, key)

    async def night(self, look=False):
        """现在就跑一轮。"""
        return await self.nights.start(look)

    async def decide(self, items):
        """大脑送来在等的，返回哪几件交到窗口里了。"""
        last, took = {}, []
        for sid, s in self.seen.items():
            try:
                last[sid] = time.time() - (s.get("spoke") or os.path.getmtime(s["file"]))
            except OSError:
                continue
        for i in items:
            if sid := self.posts.pick(last, i.get("sid") or "", only=bool(i.get("deletion"))):   # 要删东西的，谁派的活问谁
                self.posts.post(sid, i["id"], word(i, self.cmd))
                took.append(i["id"])
                log.info("总控：%s 号 %s 要%s，交给 %s 那个窗口", i["n"], i["me"], i["why"], self.names.spoken(self.seen[sid]["cwd"]) or sid[:8])
        return took

    def closed(self, sid):
        self.posts.end(sid)

    async def at_desk(self, cwd, away=120):
        return await agents.watching(cwd, away)

    async def progress(self, name=""):
        return await asyncio.to_thread(project_progress, self.cfg.get("projects") or {}, name)

    async def commits(self, day):
        return await asyncio.to_thread(day_report, self.cfg.get("projects") or {}, day)

    # ---- 大脑在云上时：两边的记忆对齐，把聊天原话取回来 ----
    async def sync(self):
        while True:
            try:
                await self.sync_once()
            except (Gone, Refused, OSError, ValueError) as ex:
                log.warning("没对上，等会儿再来：%s", ex)
            await asyncio.sleep(30)

    async def sync_once(self):
        far = await self.wire.call("memories") if self.wire else None
        if not far or not far["cloud"]:
            return  # 大脑就在本机，用的是同一份
        await match(self.wire, self.data / "助手" / "记忆上次对好的.json", far["lines"], self.store.memories, self.store.set_memories)
        if "people" in far:
            await match(self.wire, self.data / "助手" / "认识的人上次对好的.json", far["people"], self.store.people, self.store.set_people, people=True)
        got, seen = await self.wire.call("chats"), self.data / "助手" / "取过的聊天.json"
        had = json.loads(seen.read_text(encoding="utf-8")) if seen.exists() else []
        for c in got or []:
            if c["id"] not in had:
                day, _, where = c["id"].partition("_")
                self.store.chat_put(day, c["text"], HERS if where.startswith(HERS) else "")
                had = (had + [c["id"]])[-500:]
                write_atomic(seen, json.dumps(had))
        if got:
            await self.wire.call("chats", taken=[c["id"] for c in got])
            log.info("取回聊天 %d 段", len(got))

        await self.sync_persona(far.get("persona"))

    async def sync_persona(self, theirs):
        """人设的原件在这台电脑上，改了就送给桌面小黑，也马上抄给Win小黑。"""
        text = self.persona.read_text(encoding="utf-8")
        if theirs in (None, digest(text)) or self.bad == digest(text):
            return
        try:
            await self.wire.call("persona", text=text)
        except Refused as ex:
            self.bad = digest(text)
            log.error("人设没送成：%s", ex)
        else:
            log.info("人设改过，已经送上去了")
            self.fresh.set()

    async def show_job(self, id, j):
        """弹一条通知，再在 Orca 里开一页，看得到它一步步在干什么。"""
        going = j["state"] == "在干"
        await self.mac.notify(f"{j['from'] or '别的小黑'}派来的活，{j['project']}：{one_line(j['task'], 60)}" if going else f"派来的活{j['state']}了，{j['project']}：{one_line(j['result'], 80)}")
        if going:
            await agents.open_tab(j["cwd"], f"{j['from'] or '别的小黑'}派来的活", f"{shlex.quote(self.cmd)} 看 {id}")

    # ---- 登记项目：Mac小黑这边说了算哪些不外带，顺便叫Win小黑也找 ----
    def tell_apart(self, *_):
        return {}, enroll.private(self.lookup.never, self.skip)

    def for_peer(self):
        return {"theirs": enroll.marks(dict(self.lookup.projects)), "skip": self.tell_apart()[1]}

    async def grow(self):
        await asyncio.to_thread((self.home / "xiaohei-misc").mkdir, exist_ok=True)
        for who, r in (await self.everywhere()).items() if self.wire else ():
            if r["new"]:
                await self.mac.notify(f"{who}登记了新项目：{'、'.join(r['new'])}")

    # ---- 本机的门 ----
    async def ask(self, do, /, **args):
        """替本机的脚本去问大脑。"""
        try:
            if not self.wire:
                raise Gone("还没连上大脑")
            return 200, await self.wire.call(do, 30, **args)
        except Gone as ex:
            return 503, {"error": f"没连上大脑：{ex}"}
        except Refused as ex:
            return 400, {"error": str(ex)}

    async def h_notify(self, req):
        code, r = await self.ask("notify", text=(await req.json()).get("text"))
        return web.json_response(r, status=code)

    async def h_command(self, req):
        m = await req.json()
        code, r = await self.ask("command", name=m.get("name"), args=m.get("args") or {})
        code, r = r if code == 200 else (code, r)
        return web.json_response(r, status=code)

    async def h_status(self, _):
        code, r = await self.ask("status")
        return web.json_response(r, status=code)

    async def keep_hooks(self):
        """Claude Code 的设置里少了报信、弹框的钩子就补上：换账号的工具可能把整份设置换掉。"""
        while True:
            try:
                if new := await asyncio.to_thread(hooks.add, self.diary.root.parent / "settings.json", f"http://127.0.0.1:{self.cfg['helper_port']}/work", self.cmd, hooks.DUTY):
                    log.info("Claude Code 设置里加了钩子：%s", "、".join(new))
            except (OSError, ValueError) as ex:
                log.error("钩子没加成，等会儿再来：%s", ex)
            await asyncio.sleep(300)

    async def run(self):
        app = web.Application(client_max_size=2 ** 25)   # 派活会带图
        app.add_routes([web.post("/work", self.h_work), web.post("/notify", self.h_notify),
                        web.post("/command", self.h_command), web.get("/status", self.h_status), web.post("/peer", self.h_peer)])
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", self.cfg["helper_port"]).start()
        jobs = [asyncio.create_task(f()) for f in (self.link, self.send_events, self.send_beats, self.send_log, self.sync, self.keep_up, self.send_asks, self.keep_hooks, self.recap.loop, self.nights.loop)]
        log.info("电脑助手已就绪：本机 %s", self.cfg["helper_port"])
        stop = asyncio.Event()
        for s in (signal.SIGINT, signal.SIGTERM):
            asyncio.get_running_loop().add_signal_handler(s, stop.set)
        await stop.wait()
        for j in jobs:
            j.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        await self.worker.stop()
        await runner.cleanup()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%m-%d %H:%M:%S")

    async def start():
        await Helper().run()
    asyncio.run(start())
