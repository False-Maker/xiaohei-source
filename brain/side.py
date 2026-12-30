"""电脑这头都一样的部分：主动连大脑、断了自己重连，把这台电脑上 Claude 干过的活摘进记事本，跟另一个小黑互通。

helper.py（Mac小黑的）和 pc.py（Win小黑的）都从这里长出来。
"""
import asyncio
import base64
import functools
import json
import logging
import os
import re
import ssl
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

import aiohttp
from aiohttp import web

import again
import enroll
import photos
from cli import claude_env
from lookup import Lookup
from mirror import PERSONA, TOLD, Mirror, digest
from names import HIM, ODD, giver, ours, whom
from parcel import Parcel, far, fetch
from store import one_line, write_atomic
from wire import Gone, Refused, Wire
from worker import Worker
from workspace import Diary, Projects, hers, question, scrub

HERE = Path(__file__).resolve().parent
PEER = {"who", "ask", "give", "jobs", "send", "drop", "notes", "unroll", "rename", "halt", "asking", "reply"}   # 本机的命令能托大脑办的
log = logging.getLogger("side")


def last_said(root, session, since):
    """从对话文件末尾找它说的最后一句，只认 since 以后的：接着干的，前头是上一件的话。开的帮手写在另外几个文件里，它们在动也算有动静。"""
    text, last, start = "", since, f"{datetime.fromtimestamp(since, timezone.utc):%Y-%m-%dT%H:%M:%S}"
    for f in Path(root).glob(f"*/{session}.jsonl"):
        last = max([since, f.stat().st_mtime] + [p.stat().st_mtime for p in f.with_suffix("").glob("subagents/*.jsonl")])
        with open(f, "rb") as h:
            h.seek(max(0, f.stat().st_size - 400_000))
            for line in h:
                try:
                    m = json.loads(line)
                    if m["type"] == "assistant" and not m.get("isSidechain") and m["timestamp"] >= start:
                        text = next((x["text"] for x in reversed(m["message"]["content"]) if x["type"] == "text" and x["text"].strip()), text)
                except (ValueError, KeyError, TypeError):   # 头一行多半是半截的
                    continue
    return {"text": one_line(re.sub(r"[*#`|]", "", scrub(text)), 120), "quiet": round(time.time() - last)}


def fit_out(text):
    """能带出这台电脑的样子：密码隐去。"""
    return scrub(text).strip()


def each(x, f):
    """把里头每一段字都过一遍 f，别的原样。"""
    return f(x) if isinstance(x, str) and x else [each(i, f) for i in x] if isinstance(x, list) else {k: each(v, f) for k, v in x.items()} if isinstance(x, dict) else x


class Terms:
    """哪个会话开在 Orca 的哪个终端里。存在盘上，助手重启了，他从微信上回的话还打得进去。"""

    def __init__(self, file):
        self.file = file
        try:
            self.items = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.items = {}   # {会话: [终端, 什么时候]}

    def keep(self, sid, term=""):
        """记下来，返回认不认得它在哪个终端。一个终端里换了会话，以前那个就不在了。"""
        if term and self.items.get(sid, [""])[0] != term:
            old = time.time() - 3 * 86400
            self.items = {k: v for k, v in self.items.items() if v[0] != term and v[1] > old} | {sid: [term, time.time()]}
            write_atomic(self.file, json.dumps(self.items, ensure_ascii=False))
        return sid in self.items


class Side:
    ASK_EVERY = 3    # 秒。有活停下来等他点头时，多久跟大脑对一遍
    GONE = 30        # 秒。来请示的窗口这么久没再来问，就是走了
    FIXED = set()    # 这几个项目程序里写死了名字，不许改名、去掉
    CARRY = 130      # 秒。派活带的图最多传这么久，加上派那一下，来派的那头要等得到三分钟
    HEARTBEAT = 15   # 秒。隔这么久没动静就探一下，再过一半时间没回音算断线

    def __init__(self, me, cfg, data, root=None, env=None, cmd="xiaohei"):
        """me：是谁的助手。root：Claude Code 存对话的目录。env()：跑 claude 用的环境。cmd：小黑命令的位置。"""
        self.data, self.home = data, Path(os.path.realpath(Path(root).parent.parent if root else Path.home()))
        self.base, self.skip, self.book = cfg.get("projects") or {}, set(cfg.get("notebook_skip") or ()), data / "助手" / "登记.json"
        self.over = json.loads(self.book.read_text(encoding="utf-8")) if self.book.exists() else {}   # {目录: 项目名}，后来登记和改名的；空名字是不要了的
        self.cfg = cfg = {**cfg, "projects": enroll.signed(self.base, self.over)}
        env = env or (lambda: claude_env(cfg.get("proxy")))
        self.names = Projects(cfg.get("projects"), ignore=str(data / "empty"))
        self.diary = Diary(self.names, data / "助手" / "读到哪了.json", cfg.get("notebook_skip") or (), root)
        self.lookup = Lookup(cfg, root, env)
        self._use()
        self.mirror = Mirror(me, self.lookup.projects, self.lookup.never, self.diary.root, cmd, {PERSONA: HERE / "人设.md", TOLD: data / "记忆.md"})
        self.worker = Worker(me, self.lookup.projects, data / "助手" / "接的活.json", self.report, env, cfg.get("task_seconds"), self.show_job, cmd)
        self.parcels = Parcel(data / "助手" / "传", (data,))
        self.worker.fetch = self.fetch
        self.cmd = cmd
        self.wire = None
        self.does = {"look_up": self.lookup.ask, "run_task": self.worker.run_task, "halt": self.worker.halt, "mirror_need": self.mirror.need, "mirror_put": self.mirror.put, "mirror_now": self.mirror_now, "recall": self.recall, "person": self.person,
                     "enroll": self.enroll, "unroll": self.unroll, "rename": self.rename, "piece": self.piece, "parcel": self.parcels.do, "step": self.step}   # 大脑能叫我做的事
        self.events = deque(maxlen=200)   # 还没送到大脑的钩子事件，断线时先攒着
        self.seen = {}                    # {会话: {"cwd", "file"}}
        self.news = asyncio.Event()       # 有新事件要送
        self.look = asyncio.Event()       # 有活干完了，去对话文件里摘
        self.fresh, self.hello = asyncio.Event(), False   # 该去对一遍记忆了；刚连上，先报到
        self.told = None                  # 上次报的是哪些项目
        self.cuts = {}                    # 接口出错停在半路的窗口：{会话: (接着干过几回, 上一回是什么时候)}
        self.terms = Terms(data / "助手" / "窗口.json")
        self.begs = {}                    # 他自己开着的窗口来请示的：{编号: {"sid", "cwd", "what", "answer" 他回的, …}}

    # ---- 连大脑 ----
    def word(self):
        """连线的口令。"""
        return (self.data / "连线口令.txt").read_text(encoding="utf-8").strip()

    def turned_away(self):
        """大脑说口令不对。"""

    def linked(self):
        """刚连上。"""
        self.look.set()
        self.news.set()
        self.hello = True
        self.fresh.set()

    async def link(self):
        url, wait = self.cfg.get("brain_url") or f"ws://127.0.0.1:{self.cfg['internal_port']}/helper", 1
        safe = ssl.create_default_context(cafile=str(HERE / self.cfg["brain_cert"])) if self.cfg.get("brain_cert") else True
        while True:
            try:
                async with aiohttp.ClientSession(trust_env=False) as s, s.ws_connect(
                        url, headers={"Authorization": f"Bearer {self.word()}"}, heartbeat=self.HEARTBEAT, ssl=safe, max_msg_size=2 ** 22) as ws:
                    self.wire, wait = Wire(ws, self.does), 1
                    log.info("连上大脑了")
                    self.linked()
                    await self.wire.run()
            except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as ex:
                log.warning("连不上大脑，%d 秒后再试：%s", wait, ex)
                if getattr(ex, "status", 0) == 403:
                    self.turned_away()
            finally:
                self.wire = None
            await asyncio.sleep(wait)
            wait = min(wait * 2, 30)

    async def ask_brain(self, do, timeout=20, /, **args):
        if not self.wire:
            raise Gone("还没连上大脑")
        return await self.wire.call(do, timeout, **args)

    async def tell(self, do, /, **args):
        try:
            return await self.wire.call(do, **args) if self.wire else None
        except (Gone, Refused) as ex:
            log.warning("没送到：%s", ex)

    # ---- Claude Code 开工、干完、停下来问，告诉大脑 ----
    async def h_work(self, req):
        try:
            raw = await req.json()
            e = self.names.tag(raw)
        except (ValueError, AttributeError, TypeError):
            return web.Response(status=400)
        if e and not self.worker.doing(e["session_id"]):   # 派来的活另有人报信，不在这儿再报一遍
            sid = e["session_id"]
            term, _, by = req.headers.get("X-Orca", "").partition(" ")
            e["term"] = self.terms.keep(sid, term if by == "cli" else "")
            if e["hook_event_name"] == "SessionEnd":
                self.terms.items.pop(sid, None)
                self.seen.pop(sid, None)
                self.begs = {k: b for k, b in self.begs.items() if b["sid"] != sid}
                self.closed(sid)
            else:
                self.seen[sid] = {**self.seen.get(sid, {}), "cwd": raw.get("cwd") or "", "file": raw.get("transcript_path") or ""}
            if e["hook_event_name"] == "UserPromptSubmit" and not e.get("machine"):
                self.seen[sid] |= {"task": e.get("prompt") or "", "spoke": time.time()}
                for b in self.begs.values():
                    if b["sid"] == sid:   # 他在窗口里先开口了，微信上、桌上就不问了
                        b.setdefault("answer", {"ok": None})
            self.events.append((time.time(), e))
            self.news.set()
            if e["hook_event_name"] == "Stop":
                self.look.set()
                self.cuts.pop(sid, None)
                if e.get("spoken"):   # 没登记的项目不带内容
                    e["question"] = fit_out(question(str(raw.get("last_assistant_message") or "")))
        return web.Response(status=204)

    def closed(self, sid):
        """这个窗口关了。"""

    async def cut(self, sid, cwd="", error="", text=""):
        """窗口因为接口出错停在半路了。过一会儿多半能好的，返回等几秒、叫醒它时说什么；好不了的、试够了的，告诉他，返回 None。"""
        n, last = self.cuts.get(sid, (0, 0))
        n = n if time.time() - last < 3600 else 0   # 上一回隔得久了，不算接着断的
        if again.passing(error, text) and n < len(again.WAITS):
            self.cuts[sid] = (n + 1, time.time())
            log.info("接口断了，%d 秒后叫它接着干（第 %d 回）：%s %s", again.WAITS[n], n + 1, sid[:8], text[:80])
            return {"wait": again.WAITS[n], "say": again.GO_ON}
        self.cuts.pop(sid, None)
        log.info("停在半路了，去告诉他：%s %s %s", sid[:8], error, text[:80])
        if e := self.names.tag({"session_id": sid, "cwd": cwd, "hook_event_name": "StopFailure"}):
            self.events.append((time.time(), e | {"term": self.terms.keep(sid), "cut": again.why(error, text) + (f"，自己接着试了 {n} 回没接上" if n and again.passing(error, text) else "")}))
            self.news.set()
        return None

    async def send_events(self):
        while True:
            await self.news.wait()
            self.news.clear()
            while self.events and self.wire:
                at, e = self.events[0]
                try:
                    await self.wire.call("work", event=e, ago=time.time() - at)
                except Gone:
                    break  # 连上了再送
                except Refused as ex:
                    log.error("这个事件大脑没收：%s", ex)
                if self.events and self.events[0][1] is e:
                    self.events.popleft()

    async def send_beats(self):
        while True:
            await asyncio.sleep(10)
            quiet = {}
            for sid, s in self.seen.items():
                try:
                    quiet[sid] = round(time.time() - os.path.getmtime(s["file"]))
                except OSError:
                    continue
            quiet = {k: v for k, v in quiet.items() if v < 900}
            await self.tell("beat", quiet=quiet) if quiet else None

    # ---- 停下来等他点头：派来的活，和他自己开着的窗口 ----
    async def beg(self, id, sid="", cwd="", what="", kind="", ask=None, short=False, end=False):
        """窗口里的 Claude 要他点头，或者弹了框、出了题、写好了计划（kind）。它每三秒来问一次他回了没有，头一次来就记下。返回他回的，还没回是 None。
        short：框两分钟没人点就自己没了。end：不用问了，他在窗口里点过了。"""
        if end:
            self.begs.pop(id, None)
            return None
        b = self.begs.get(id)
        if not b:
            if self.private(cwd):
                raise ValueError("这个目录的事不往外带，只能在窗口里问")
            b = self.begs[id] = {"sid": sid, "cwd": cwd, "what": str(what), "kind": kind, "ask": ask, "short": short, "at": time.time(), "out": False, "look": 0}
        b["came"] = time.monotonic()   # 电脑睡着的时候这个钟不走，醒来不会当它走了
        return self.begs.pop(id)["answer"] if "answer" in b else None

    def private(self, cwd):
        """这个目录的事是不是不往外带。"""
        return self.names.spoken(os.path.realpath(cwd)) in self.skip

    async def begging(self):
        """这会儿要拿去问他的。他正看着那个窗口就先不问，等他走开。"""
        out, fit = [], lambda x: fit_out(x) or "（写的是不往外带的事，到电脑上看）"
        for id, b in list(self.begs.items()):
            now = time.monotonic()
            if now - b["came"] > self.GONE:   # 不来问了：窗口关了，或者它不等了
                self.begs.pop(id, None)
            if now - b["came"] > self.GONE or "answer" in b:
                continue
            if not b["out"] and now >= b["look"]:
                b["out"], b["look"] = not await self.at_desk(b["cwd"], 20 if b["short"] else 120), now + (1 if b["short"] else 5) * self.ASK_EVERY   # 两分钟就没的框，等不了他走开那么久
            if b["out"]:
                s, (first, _, more) = self.seen.get(b["sid"], {}), b["what"].partition("\n")
                out.append({"id": id, "sid": b["sid"], "why": "做一件事", "what": (fit(first) + "\n" + fit_out(more)).strip()[:1500], "at": b["at"], "job": "", "window": True, "kind": b["kind"], "short": b["short"],
                            "project": self.names.spoken(b["cwd"]) or "没登记的项目", "task": fit_out(s.get("task", ""))[:120], "awake": time.time() - s.get("spoke", 0) < 3600}
                           | ({"ask": each(b["ask"], fit)} if b["ask"] else {}))
        return out

    async def at_desk(self, cwd, away=120):
        """他是不是正看着这个项目的窗口。多少秒没碰键盘鼠标算走开。"""
        return False

    async def send_asks(self):
        """有在等的就每三秒跟大脑对一遍：这会儿等着的整份送上去，他回过的带回来。断线、哪头重启都不丢。"""
        had = True   # 刚开也对一遍，上次没等完的好撤掉
        await asyncio.sleep(3 * self.ASK_EVERY)   # 开着的窗口先来报到，他已经回过的才接得上
        while True:
            await asyncio.sleep(self.ASK_EVERY)
            asks = await asyncio.to_thread(self.worker.asks) + await self.begging()
            if not asks and not had:
                continue
            back = await self.tell("asks", items=asks)
            if back is None:   # 没送到，下回再来
                continue
            for r in back:
                if b := self.begs.get(r["id"]):
                    b.setdefault("answer", r)
                else:
                    await asyncio.to_thread(self.worker.answer, **r)
            had = bool(asks)

    # ---- 跟另一个小黑互通 ----
    async def keep_up(self):
        """连上时报到、把干完的活送回去；之后每五分钟对一次记忆。"""
        while True:
            try:
                await asyncio.wait_for(self.fresh.wait(), 300)
            except asyncio.TimeoutError:
                pass
            hello, self.hello = self.hello, False
            self.fresh.clear()
            try:
                self.worker.tidy()
            except OSError as ex:
                log.warning("到日子的记录没清成：%s", ex)
            try:
                await self.grow()
            except Exception as ex:   # 找不成新项目，别的照旧
                log.error("没找成新项目：%s %s", type(ex).__name__, ex)
            try:
                have = [n for n, paths in self.lookup.projects.items() if any(map(os.path.isdir, paths))]   # 目录删了的就不报
                if self.wire and (hello or have != self.told):
                    await self.wire.call("here", projects=have)
                    self.told = have
                if self.wire and hello:
                    await asyncio.to_thread(self.mirror.point)
                    await self.worker.deliver()
                if self.wire:
                    await self.mirror_once()
                    await asyncio.to_thread(self.mirror.lately, await self.wire.call("lately"))
            except (Gone, Refused, OSError, ValueError) as ex:
                log.warning("没跟%s对上，等会儿再来：%s", self.mirror.peer, ex)

    # ---- 哪些目录算项目 ----
    def _use(self):
        """登记的变了，用着它的几处当场跟着变，不用重启。“杂事”是个固定的空目录，不属于哪个项目的活在那儿干。"""
        now = self.cfg["projects"] = enroll.signed(self.base, self.over)
        every = {**now, ODD: [str(self.home / "xiaohei-misc")]}
        self.names.paths = {p: n for n, ps in every.items() for p in ps}
        self.lookup.projects.clear()   # 接活、对记忆、上线用的都是这一份
        self.lookup.projects.update({n: ps for n, ps in every.items() if n not in self.skip})

    def _sign(self, changes):
        """changes：{目录: 名字}，空名字是不要了。"""
        self.over |= changes
        self.book.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(self.book, json.dumps(self.over, ensure_ascii=False, indent=1))
        self._use()
        self.diary.forget([p for p, n in changes.items() if n])
        self.look.set()
        self.fresh.set()   # 去告诉大脑
        log.info("登记的项目变了：%s", "、".join(f"{n or '去掉'} {p}" for p, n in changes.items()))

    def tell_apart(self, theirs=None, skip=None):
        """找项目时拿什么认：(Mac小黑那边的项目各有什么记号, 哪些不外带)。"""
        return theirs or {}, skip

    async def enroll(self, theirs=None, skip=None, dry=False):
        """找一遍，没登记过的登记上。dry：只看看，不写。"""
        def find():
            far, no = self.tell_apart(theirs, skip)
            if no is None:   # 还没听Mac小黑说过哪些不外带，先不动
                return {}, 0, []
            own = enroll.marks(dict(self.lookup.projects))
            found, held, odd = enroll.find(self.diary.root, {n: [*own.get(n, ()), *far.get(n, ())] for n in {**own, **far}}, no, HERE, self.home)
            no_more = lambda p: self.over.get(p) == "" or self.over.get(enroll.main(p)) == ""
            return {n: left for n, ps in found.items() if (left := [p for p in ps if not self.names.spoken(p) and not no_more(p)])}, held, odd
        new, held, odd = await asyncio.to_thread(find)
        had = {n: list(ps) for n, ps in self.lookup.projects.items()}
        if new and not dry:
            self._sign({p: n[:40] for n, ps in new.items() for p in ps})
        return {"new": new, "had": had, "held": held, "odd": odd}

    async def add(self, path, name=""):
        """他点名要登记的一个目录。"""
        p, name = os.path.realpath(os.path.expanduser(path)), str(name).strip()[:40]
        if not os.path.isdir(p) or f"{self.home}/".startswith(p.rstrip("/") + "/"):
            raise ValueError(f"登记不了：{path}" + ("，它把整个家目录都包进去了" if os.path.isdir(p) else "，没有这个目录"))
        was = self.names.paths.get(p)   # 自己登记上的是目录名，这儿可以给它起个好叫的
        if self.names.spoken(p) in self.skip or name in self.skip | {ODD} or was in self.FIXED | {ODD}:
            raise ValueError("这个目录或者名字是程序里定好的，动不了")
        if not was or name and name != was:
            self._sign({p: name or os.path.basename(p)})
        return self.names.paths[p]

    async def rename(self, name, to):
        """改成另一个项目的名字，就是并进去。"""
        to = str(to).strip()[:40]
        if name not in self.lookup.projects or not to:
            return False
        if name in self.FIXED | {ODD} or to in self.skip | {ODD}:
            raise ValueError(f"“{name}”改不成“{to}”，程序里写死了")
        self._sign({p: to for p in self.cfg["projects"][name]})
        return True

    async def unroll(self, name):
        if name not in self.lookup.projects:
            return False
        if name in self.FIXED | {ODD}:
            raise ValueError(f"“{name}”去不掉，程序里写死了")
        self._sign({p: "" for p in self.cfg["projects"][name]})
        return True

    async def grow(self):
        """有新开的项目就登记上。"""
        await asyncio.to_thread((self.home / "xiaohei-misc").mkdir, exist_ok=True)
        await self.enroll()

    def for_peer(self):
        """叫对方找项目时带过去的。"""
        return {}

    async def everywhere(self, dry=False):
        """两台都找一遍。对方没连着，就只有自己的。"""
        out = {self.mirror.me: await self.enroll(dry=dry)}
        try:
            out[self.mirror.peer] = await self.wire.call("enroll", 90, dry=dry, **await asyncio.to_thread(self.for_peer))
        except (Gone, Refused) as ex:
            log.info("%s这回没找：%s", self.mirror.peer, ex)
        return out

    async def mirror_now(self):
        """另一个刚连上，先给它一份，不等五分钟。"""
        self.fresh.set()
        return True

    async def recall(self, words, project="", home=True):
        return await asyncio.to_thread(self.mirror.search, words, project, home)

    async def person(self):
        return await asyncio.to_thread(self.mirror.person)

    async def mirror_once(self):
        mine = await asyncio.to_thread(self.mirror.mine)
        lack = await self.wire.call("mirror", 70, do="need", args={"digests": {n: digest(f) for n, f in mine.items()}})
        for name in lack or ():
            await self.wire.call("mirror", 70, do="put", args={"name": name, "files": mine[name]})
        if lack:
            log.info("记忆抄过去了：%s", "、".join(lack))

    async def report(self, **job):
        ok = bool(await self.tell("done", **job))
        self.fresh.set()   # 这件活也许开了个新项目，马上去找一遍，不等五分钟
        return ok

    async def show_job(self, id, j):
        """派来的活开工了、干完了，让主人看见。"""

    async def step(self, id):
        """正在干的那件，这会儿在干什么：{"text": 它自己最后说的一句, "quiet": 多少秒没动静}。手上没有这件是空的。"""
        j = self.worker.at_work(id)
        if j.get('engine') == 'codex':
            return {'text': j.get('progress') or '正在启动 Codex', 'quiet': max(0, round(time.time() - j.get('progress_at', j['at'])))}
        return await asyncio.to_thread(last_said, self.worker.diary(id) or self.diary.root, j["session"], j["at"]) if j else {}

    # ---- 派活带图、带文件 ----
    async def fetch(self, sender, path, to, most):
        """派活带来的一个文件，拿到 to 这个目录里。sender：在哪台上。"""
        near = lambda what, **args: self.parcels.do(what, args, near=True)
        return await fetch(near if sender == self.mirror.me else functools.partial(far, self.ask_brain), path, to, most)

    async def piece(self, **args):
        """收一小块图。"""
        return await asyncio.to_thread(self.worker.photos.piece, **args)

    async def carry(self, to, id, pics):
        """把图切成小块送到 to 那儿，几块一起走。返回送齐了几张；有一块送不到，后面的就不送了。"""
        room = asyncio.Semaphore(3)

        async def one(n, at):
            async with room:
                args = {"id": id, "n": n, "at": at, "data": base64.b64encode(pics[n][at:at + photos.PIECE]).decode()}
                if to == self.mirror.me:
                    return await self.piece(**args)
                for again in (True, False):   # 线断一下没关系，连上了接着送
                    try:
                        if not self.wire:
                            raise Gone("还没连上大脑")
                        return await self.wire.call("piece", 45, to=to, **args)
                    except Gone:
                        if not again:
                            raise
                        await asyncio.sleep(3)
        jobs = {asyncio.create_task(one(n, at)): n for n, b in enumerate(pics) for at in range(0, len(b), photos.PIECE)}
        done, _ = await asyncio.wait(jobs, timeout=self.CARRY, return_when=asyncio.FIRST_EXCEPTION)
        for j in jobs:
            j.cancel()
        for why in {str(r) for r in await asyncio.gather(*jobs, return_exceptions=True) if isinstance(r, Exception)}:
            log.warning("图没送到%s：%s", to, why)
        return len(pics) - len({n for j, n in jobs.items() if j not in done or j.cancelled() or j.exception()})

    async def give(self, files, gone, project="", task="", to="", **more):
        """派一件带图的活：图先送过去，一张不少才派。gone()：来派的那头不等了。返回的跟不带图的一样，多一个 files：真收到了几张。"""
        no = lambda why, got=0: {"id": "", "state": "没接", "say": why, "files": got}
        try:
            pics = await asyncio.to_thread(photos.unpack, files)
        except ValueError as ex:
            return no(f"没派：{ex}。")
        to, id, start, args = to or self.mirror.peer, uuid.uuid4().hex, time.time(), {"project": project, "task": task, **more}
        if not pics:
            return await self.wire.call("give", 175, to=to, **args) | {"files": 0}
        there = next((p for p in await self.wire.call("who") if p["name"] == to), {"projects": ()})
        if project in there["projects"]:   # 没登记的不用送，下面大脑会说
            if not there["online"]:
                return no(f"图没传过去，没派：{to}没连着，等它连上再派一遍。")
            got = await self.carry(to, id, pics)
            log.info("派活带的图：%d 张，%.1f MB，送到 %d 张，用了 %.1f 秒", len(pics), photos.total(pics) / 2 ** 20, got, time.time() - start)
            if got < len(pics):
                return no(f"图没传过去，没派：{len(pics)} 张里只到了 {got} 张，过一会儿再派一遍。", got)
        if gone():   # 那头当是没派成，这时再开工，他重派一遍就成两件了
            return no("来派的那头没等到就走了，没派。", len(pics))
        return await self.wire.call("give", 45, to=to, pics={"id": id, "sums": [photos.digest(b) for b in pics]}, **args)

    def trusted(self, req):
        """带没带对微信钥匙。只有微信机器人那台有。"""
        return False

    def job_of(self, req):
        """这句命令是哪件派来的活里发的，请求头里报着；窗口里发的是空的。群里别人派的活只能在这台上干完，不许往外派、传文件、借工具。"""
        if not (id := req.headers.get("X-Xiaohei-Job")):
            return {}
        if not (job := self.worker.at_work(id)):
            raise Refused("没做：对不上是哪件活在叫")
        if not ours(job.get("by")):
            raise Refused("没做：群里的人派的活不能往外派、传文件、借工具或翻共享记录。")
        return job

    def whose(self, req, args):
        """派活的话里写上是谁派的。by 只有微信机器人能写，它按微信编号认过人；派来的活再转手的，还算原来那个人的。"""
        if by := args.pop("by", None):
            by = giver(by, strict=True)
            if not ours(by) and not args.get("to"):
                args["to"] = self.mirror.me   # 他们只能派给这一台
        else:
            by = self.job_of(req).get("by")
        return args | ({"by": by} if whom(by) != HIM else {})

    async def parcel(self, req, far, what, args):
        """xiaohei 传、要：看一眼、取一块、收一块，不是在这台做，就是请另一台做（parcel.py）。"""
        self.job_of(req)
        if not far:
            return await self.parcels.do(what, args, near=True)
        if not self.wire:
            raise Gone("还没连上大脑")
        if not (back := await self.wire.call("parcel", 60, what=what, args=args)):
            raise Gone(f"{self.mirror.peer}没连着")
        return back["ok"]

    async def lend(self, req, name, cwd="", **args):
        """借微信小黑、桌面小黑用：发微信、桌上念、记进本子。微信发给派活的那个人，窗口里叫的发给主角色。"""
        who = whom(self.job_of(req).get("by"))
        if self.private(cwd):
            raise Refused("借不了：这个目录不登记")
        if not self.wire:
            raise Gone("还没连上大脑")
        return await self.wire.call("lend", 30, name=name, who=who, awake=any(time.time() - s.get("spoke", 0) < 3600 for s in self.seen.values()), **args)

    async def h_peer(self, req):
        """本机的小黑命令来托大脑办事。"""
        if req.headers.get("X-Xiaohei") != "1":  # 浏览器里的网页带不出这个头，挡的就是它
            return web.json_response({"error": "不认识"}, status=403)
        try:
            m = await req.json()
            # 所有分支先认派活人，特别是 ask、jobs、notes，不让单项目任务借本机助手翻全机。
            if req.headers.get('X-Xiaohei-Job'):
                self.job_of(req)
            if m["do"] in ("beg", "cut") or m["do"] in ("duty", "night") and hasattr(self, m["do"]):   # 后两样只有 Mac 上有（duty.py、night.py）
                return web.json_response({"ok": await getattr(self, m["do"])(**m["args"])})
            if m["do"] == "parcel":
                return web.json_response({"ok": await self.parcel(req, **m["args"])})
            if m["do"] == "lend":
                return web.json_response({"ok": await self.lend(req, **m["args"])})
            if m["do"] == "add":
                return web.json_response({"ok": await self.add(**m["args"])})
            if m["do"] == "enroll" and self.wire:
                return web.json_response({"ok": await self.everywhere(bool((m.get("args") or {}).get("dry")))})
            if m["do"] not in PEER:
                raise Refused("不会做这个")
            if not self.wire:
                raise Gone("还没连上大脑")
            if m["do"] == "give":
                if (m.get("args") or {}).get("by") and not self.trusted(req):
                    log.warning("写了是谁派的，钥匙不对，没接")
                    return web.json_response({"error": "钥匙不对"}, status=401)
                m["args"] = self.whose(req, m.get("args") or {})
            if m["do"] == "give" and "files" in m["args"]:
                return web.json_response({"ok": await self.give(gone=lambda: req.transport is None or req.transport.is_closing(), **m["args"])})
            return web.json_response({"ok": await self.wire.call(m["do"], 175, **(m.get("args") or {}))})
        except web.HTTPRequestEntityTooLarge:   # 大到收不下，只有带图的才会
            return web.json_response({"ok": {"id": "", "state": "没接", "say": f"没派：图太多太大了，最多 {photos.MOST} 张，每张 {photos.EACH >> 20}MB，加起来 {photos.WHOLE >> 20}MB。", "files": 0}})
        except Gone as ex:
            return web.json_response({"error": f"没连上大脑，或者它没回话：{ex}"}, status=503)
        except (Refused, ValueError, KeyError, TypeError) as ex:
            return web.json_response({"error": str(ex)}, status=400)

    # ---- 记事本 ----
    async def codex_notes(self):
        import codex_home as cx
        if not self.wire or self.home != Path.home().resolve():
            return
        offsets = self.data / '助手/Codex游标.json'
        try:
            state = json.loads(offsets.read_text(encoding='utf-8')) if offsets.is_file() else {}
        except (ValueError, OSError):
            state = {}
        new = {}
        for f in await asyncio.to_thread(cx.transcripts):
            try:
                pos = state.get(f.name, 0)
                if pos != f.stat().st_size:
                    items, pos = await asyncio.to_thread(cx.completed, f, pos, self.names, self.skip)
                    if items:   # 自己开的 Codex 窗口不走 Diary，目录在会话头一行
                        with f.open('rb') as log_file:
                            if hers(json.loads(log_file.readline())['payload']['cwd']):
                                for j in items:
                                    j['hers'] = True
                    for start in range(0, len(items), 20):
                        batch = [j for j in items[start:start+20] if j['project'] in self.lookup.projects and j['project'] not in self.skip]
                        if batch:
                            await self.wire.call('log', items=batch)
                new[f.name] = pos
            except (OSError, ValueError, KeyError, AttributeError, TypeError):
                log.warning('一条 Codex 记录没读成，先跳过')
                if f.name in state:
                    new[f.name] = state[f.name]
        if new != state:
            cx.save(offsets, json.dumps(new))

    async def send_log(self):
        """CC 由钩子唤醒，平时只抄规矩、补 Codex 的新对话。"""
        import codex_home as cx
        full, last = 0, ''
        while True:
            try:
                note = await asyncio.to_thread(cx.native) if self.home == Path.home().resolve() else ''
            except Exception as ex:
                note = f'Codex 的规矩没抄好：{type(ex).__name__} {ex}'
            if note and note != last:
                log.warning(note)
            last = note
            try:
                await asyncio.wait_for(self.look.wait(), 20)
                await asyncio.sleep(2)
            except asyncio.TimeoutError:
                pass
            try:
                if self.look.is_set() or time.monotonic() - full >= 600:
                    self.look.clear()
                    await self.catch_up()
                    full = time.monotonic()
                else:
                    await self.codex_notes()
            except Gone:
                pass
            except Exception as ex:
                log.error("记事本没送成，下次再来：%s %s", type(ex).__name__, ex)

    async def catch_up(self):
        await self.codex_notes()
        for path in await asyncio.to_thread(self.diary.changed):
            if not self.wire:
                return
            items, state = await asyncio.to_thread(self.diary.read, path)
            for i in range(0, len(items), 20):
                await self.wire.call("log", items=items[i:i + 20])
            self.diary.done(path, state)  # 大脑收下了才算读过
            if items:
                log.info("记事本：送了 %d 条", len(items))
