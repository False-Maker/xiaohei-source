"""Win小黑的小助手，跑在 WSL 里：跟Mac小黑互通（side.py），接微信机器人转来的私聊，有新版自己更新。

微信：机器人把主角色和乙号的私聊（字、图、语音）交给它，写明是谁，它转给大脑，再把回话交回去。机器人那边当它是一个“OpenAI API 格式兼容接口”。只听本机。
主动找他：大脑把要说的整份送来存着（notices.py），机器人每 5 秒来取，发出去了再来回执。夜里不来取，早上合成一条发，那是它的事。
把关：钥匙要对，提示词里还得有同一把钥匙。提示词是按联系人单独指定的，所以接口选错了、当成备用接口用了，别人的话也进不来。
"""
import asyncio
import hmac
import json
import logging
import os
import re
import shutil
import signal
import sys
import time
import uuid
from pathlib import Path

from aiohttp import web

import hooks
import listen
import update
from cli import login_env
from link import knows, token
from live import PROJECT, Live, Watch
from names import WIN
from notices import OWNER, Notices
from side import Side
from store import write_atomic
from think import Busy, Failed, Thinker
from wire import Gone, Refused
from workspace import scrub

HERE = Path(__file__).resolve().parent
TEST = "请只回复 OK"  # 微信机器人面板上“测试接口”发的就是这句，不拿去烦小黑
PEOPLE = (OWNER, "乙号")      # 只有这两个人的私聊进得了大脑
GROUPS = "群里记得的"         # 每个群的人和事，微信机器人记在自己项目的这个目录里
log = logging.getLogger("pc")


PICTURE = re.compile(r"data:image/(?:jpeg|png|webp|gif);base64,([A-Za-z0-9+/=]+)")
ROOM = 4_000_000   # 图和语音最多这么大：连大脑那根线一帧上限 4 MB，超了整根线都会断


def unpack(content):
    """拆开一条消息：(字, [图], 语音)，图和语音是 base64。收不了的写进字里，让小黑照实说。"""
    if isinstance(content, str):
        return content, [], ""
    parts = [p for p in content or [] if isinstance(p, dict)]
    text = [str(p.get("text") or "") for p in parts if p.get("type") == "text"]
    urls = [str((p.get("image_url") or {}).get("url") or "") for p in parts if p.get("type") == "image_url"]
    sounds = [p.get("input_audio") or {} for p in parts if p.get("type") == "input_audio"]
    images, voice, room = [], "", ROOM
    for s in sounds[:1]:
        if s.get("format") == "wav" and 0 < len(s.get("data") or "") <= room:
            voice = s["data"]
            room -= len(voice)
    for u in urls:
        if (m := PICTURE.fullmatch(u)) and len(m[1]) <= room:
            images.append(m[1])
            room -= len(m[1])
    if len(images) < len(urls):
        text.append("（他还发了图，没收到，你看不到，照实说）")
    if sounds and not voice:
        text.append("（他还发了语音，没收到，照实说）")
    return "\n".join(text), images, voice


def words(content):
    """消息里的字。"""
    return unpack(content)[0]


class PC(Side):
    FIXED = {PROJECT}
    HEARTBEAT = 30   # 微信上的大图要传好几秒，回音排在后面；实测 2 Mbps 时 15 秒会把自己的线掐断

    def __init__(self, cfg, data, root=None, env=login_env):
        super().__init__(WIN, cfg, data, root, env, str(HERE / "xiaohei"))
        self.notices, self.telling = Notices(data / "微信要说的.json"), None
        self.does |= {"keep_word": self.keep_word, "notices": self.take_notices, "groups": self.groups}
        self.live = Live(self.lookup.projects, self.worker.on, data / "助手", self.live_report)
        self.watch = Watch(self.live, self.bot_report)
        self.does |= {"run_task": self.run_task, "live_look": self.live.look, "live_go": self.live.go, "group_reminders": self.group_reminders}
        self.stop, self.renew = asyncio.Event(), asyncio.Event()
        # 换包会先写盘后重启。只有新进程才能报新版本。
        try:
            self.started_version = update.version()
        except (OSError, UnicodeError):
            self.started_version = ""
        self.does["running_version"] = self.running_version
        self.update_step = ""
        self.key = token(data / "微信钥匙.txt")
        self.thinker = Thinker(cfg["port"], data, env)
        self.hearing = asyncio.Semaphore(listen.LIVE)
        self.kept, self.old = data / "连线口令.txt", False   # old：换过的口令大脑不认，试试安装包里那个

    def word(self):
        return self.cfg["word"] if self.old or not self.kept.exists() else super().word()

    def turned_away(self):
        self.old = not self.old

    async def keep_word(self, word):
        """大脑换了个新口令给我，安装包里那个作废。"""
        write_atomic(self.kept, word + "\n")
        self.kept.chmod(0o600)
        self.old = False
        return True

    def linked(self):
        super().linked()
        self.renew.set()

    # ---- 上线微信机器人 ----
    async def live_report(self, **got):
        return bool(await self.tell("live", **got))

    async def bot_report(self, **got):
        return bool(await self.tell("bot", **got))

    async def run_task(self, id, project, task, sender="", pics=None, **more):
        """正在上线时不接改它的活，免得一边上一边改。"""
        if self.live.on and project == PROJECT:
            return {"ok": False, "say": "微信机器人正在上线，过几分钟再派。"}
        return await self.worker.run_task(id, project, task, sender, pics, **more)

    def tell_apart(self, theirs=None, skip=None):
        """Mac小黑说过一次就记着，它关机时新开的项目照样认得。"""
        f = self.data / "助手" / "认项目.json"
        if skip is not None:
            f.parent.mkdir(parents=True, exist_ok=True)
            write_atomic(f, json.dumps([theirs or {}, skip], ensure_ascii=False))
            return theirs or {}, skip
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else ({}, None)

    async def show_job(self, id, j):
        """在 Windows 桌面上开个窗口，看得到它一步步在干什么。"""
        distro = os.environ.get("WSL_DISTRO_NAME")
        if j["state"] == "在干" and distro:   # 窗口名里要有空格，传过去才带引号；不带引号 start 会当成要打开的程序，弹“找不到文件”
            p = await asyncio.create_subprocess_exec("/mnt/c/Windows/System32/cmd.exe", "/c", "start", "xiaohei job", "wsl.exe", "-d", distro, "--exec", self.cmd, "看", id, "--等",
                                                     cwd="/mnt/c", stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            await asyncio.wait_for(p.wait(), 20)

    def occupied(self):
        return bool(self.worker.busy or self.live.on or self.live.looking)

    async def running_version(self):
        step = self.update_step
        if self.renew.is_set() and step != "applying":
            step = "busy" if self.occupied() else "pending"
        return {"version": self.started_version if re.fullmatch("[0-9a-f]{64}", self.started_version) else "",
                "step": "stopping" if self.stop.is_set() else step}

    async def give_way(self):
        """没人登录时起来的，开不了窗口、叫不动桌面上的程序。有人登录了（run.sh 会放一个“让位”），手上没活就退，登录后起来的那个接着干。"""
        while not (self.data / "让位").exists() or self.occupied():
            await asyncio.sleep(10)
        log.info("有人登录了，让位给登录后起来的那个")
        self.stop.set()

    async def keep_new(self):
        """每次连上看一眼有没有新版。手上有派来的活就等干完再换。"""
        while True:
            await self.renew.wait()
            await asyncio.sleep(3)
            if self.occupied():
                await asyncio.sleep(30)
                continue
            self.renew.clear()
            try:
                self.update_step = "checking"
                got = await self.wire.call("update", 60, have=update.version()) if self.wire else None
                if not got:
                    self.update_step = ""
                    continue
                self.update_step = "applying"
                if await asyncio.to_thread(update.apply, got):
                    self.stop.set()  # run.sh 会用新的拉起来
                    return
                self.update_step = "failed"
            except (Gone, Refused, OSError, UnicodeError) as ex:
                self.update_step = "error"
                log.warning("没问成有没有新版：%s", ex)

    async def keep_hooks(self):
        """Claude Code 的设置里没有报信的钩子就补上；刚开起来、刚补上时真跑一遍，大脑那头的日志看得到通没通。"""
        url, first = f"http://127.0.0.1:{self.cfg['port']}/work", True
        while True:
            try:
                new = await asyncio.to_thread(hooks.add, self.diary.root.parent / "settings.json", url, self.cmd)
                if new:
                    log.info("Claude Code 设置里加了报信的钩子：%s", "、".join(new))
                if new or first:
                    if not shutil.which("curl"):
                        log.error("没有 curl，干完了报不了信")
                    p = await asyncio.create_subprocess_shell(hooks.command(url), stdin=asyncio.subprocess.PIPE)
                    await asyncio.wait_for(p.communicate(json.dumps({"session_id": "试", "hook_event_name": "Try"}).encode()), 10)
                first = False
            except (OSError, ValueError, asyncio.TimeoutError) as ex:
                log.error("报信的钩子没加成，等会儿再来：%s", ex)
            await asyncio.sleep(300)

    # ---- 主动找他 ----
    async def take_notices(self, items):
        """大脑送来现在该说的，整份换掉。返回其中已经说过的。"""
        return self.notices.take(items)

    def known(self, req):
        return None if knows(req, self.key) else web.json_response({"error": {"message": "钥匙不对"}}, status=401)

    async def h_notices(self, req):
        """私聊带 beat=0 按人取通知。beat=only 和旧版未标记请求只报心跳。"""
        if no := self.known(req):
            return no
        if req.query.get("beat") != "0":
            if not self.live.paused:
                self.watch.hear()
            return web.json_response({"items": []})
        who = req.query.get("to") or OWNER
        return web.json_response({"items": [self.notices.plain(i) for i in self.notices.waiting(who)]})

    async def h_notices_done(self, req):
        if no := self.known(req):
            return no
        try:
            ids = [i for i in (await req.json())["ids"] if isinstance(i, str)][:200]
        except (ValueError, KeyError, TypeError):
            return web.json_response({"error": {"message": "要 {\"ids\": [...]}"}}, status=400)
        self.notices.said(ids)   # 先存盘再告诉大脑；这会儿断着也不怕，连上时大脑送整份来，会报给它
        self.telling = asyncio.create_task(self.tell("told", ids=ids))   # 不让微信机器人等
        return web.json_response({"ok": True})

    def trusted(self, req):
        return knows(req, self.key)

    # ---- 群里要声音、要画图 ----
    async def h_make(self, req):
        """{"kind": "voice" 或 "picture", "text": 要说的话或者画面, "shape": "方/横/竖"} -> {"attachments": [...], "why": 没成的原因}。"""
        if no := self.known(req):
            return no
        try:
            ask = await req.json()
            kind, text, shape = (str(ask.get(k) or "") for k in ("kind", "text", "shape"))
        except (ValueError, AttributeError):
            return web.json_response({"error": {"message": "要 {\"kind\", \"text\"}"}}, status=400)
        try:
            if not self.wire:
                raise Gone("还没连上")
            back = await self.wire.call("make", 320, kind=kind, text=text[:2000], shape=shape)
        except (Gone, Refused) as ex:
            log.warning("没借成：%s", ex)
            back = {"attachments": [], "why": "这会儿连不上，过一会儿再试"}
        return web.json_response(back)

    async def h_character(self, req):
        """在群里说话用的人设：{"text"}。没连着是空的，那头接着用上次那份。"""
        if no := self.known(req):
            return no
        try:
            text = await self.wire.call("character", 15) if self.wire else ""
        except (Gone, Refused) as ex:
            log.warning("性格没取来：%s", ex)
            text = ""
        return web.json_response({"text": text})

    async def h_people(self, req):
        """微信上认人用的：{"people": [{"name", "nick", "id", "about"}]}，主角色和乙号不在里头。没连着是 null，那头接着用上次那份。"""
        if no := self.known(req):
            return no
        try:
            people = await self.wire.call("people", 15) if self.wire else None
        except (Gone, Refused) as ex:
            log.warning("认识的人没取来：%s", ex)
            people = None
        return web.json_response({"people": people})

    async def h_memory(self, req):
        """在群里说话也是同一个脑子，五样都是 {…} -> {"text"}，没连着、没成是空的：
        who 是谁在说。/v1/memory {"words", "project", "who"} 翻记忆；/v1/now {"who", "group"} 要回话之前，刚在别处聊的、刚干的先带上；/v1/said {"who", "group", "text", "reply"} 回完他俩，记进刚聊过的；/v1/remember {"who", "group", "text"} 他俩叫记的、别处也用得着的，记进共用的那份，成了回“记住了：…”；/v1/person {"who", "group", "name", "nick", "id", "about"} 他俩叫记的某个人是谁，记进“认识的人”，没填的照旧，who 空着是程序补编号。"""
        if no := self.known(req):
            return no
        m, what = await req.json(), req.path.rsplit("/", 1)[1]
        try:
            text = await self.wire.call(what, 30, **{k: str(m.get(k) or "") for k in {"memory": ("words", "project", "who"), "now": ("who", "group"), "said": ("who", "group", "text", "reply"), "remember": ("who", "group", "text"), "person": ("who", "group", "name", "nick", "id", "about")}[what]}) if self.wire else ""
        except (Gone, Refused) as ex:
            log.warning("群里要的没拿来（%s）：%s", what, ex)
            text = ""
        return web.json_response({"text": text if isinstance(text, str) else ""})

    async def groups(self, name=""):
        """每个群的人和事：微信机器人那个项目下面 GROUPS 目录里，一个群一份 md。只看，不改。"""
        out = []
        for paths in (self.cfg.get("projects") or {}).values():
            for p in [paths] if isinstance(paths, str) else paths:
                for f in sorted((Path(p).expanduser() / GROUPS).glob("*.md")):
                    if name in f.stem or f.stem in name:
                        out.append(f"【{f.stem}】\n{scrub(f.read_text(encoding='utf-8', errors='replace')).strip()[:4000]}")
        return "\n\n".join(out)[:12000] or ("没有这个群的，不写群名再翻一次看都有哪些。" if name else "群里的事还没记下过。")

    async def group_reminders(self):
        """各个群里定的提醒，一条一句，微信机器人自己存的（agent_core.py 的 Reminders）。只看，不改。"""
        times, out = {"daily": "每天 ", "weekdays": "工作日 ", "weekly": "每周 "}, []
        for paths in (self.cfg.get("projects") or {}).values():
            for p in [paths] if isinstance(paths, str) else paths:
                f = Path(p).expanduser() / "SiverWXbot_plus/config/agent_reminders.json"
                for r in json.loads(f.read_text(encoding="utf-8")).get("items", []) if f.is_file() else ():
                    out.append((r["due"], f"“{r['group']}”{times.get(r.get('repeat'), '')}{r['due'][:16].replace('T', ' ')} {scrub(r['text'])}，{r.get('by_name')}定的"))
        return [text for _, text in sorted(out)][:40]

    # ---- 群里的语音转成字 ----
    async def h_listen(self, req):
        """{"data": base64 的 16k 单声道 wav} -> {"text": 字}，没成是 {"text": "", "why": 一句大白话}。字只还给它，这儿不记、不写日志。"""
        if not self.mine(req):
            return web.json_response({"error": {"message": "钥匙不对"}}, status=401)
        try:
            data = (await req.json())["data"]
        except (ValueError, KeyError, TypeError):
            return web.json_response({"error": {"message": "要 {\"data\": base64 的 wav}"}}, status=400)
        start = time.time()
        try:
            back = await asyncio.wait_for(self.listen(data), listen.WHOLE)
        except asyncio.TimeoutError:
            back = {"text": "", "why": "转得太慢，没等到"}
        except ValueError as ex:
            back = {"text": "", "why": str(ex)}
        except (Gone, Refused) as ex:
            log.warning("语音没转成：%s", ex)
            back = {"text": "", "why": "这会儿连不上，过一会儿再试"}
        log.info("群里的语音：%s，用了 %.1f 秒", back.get("why") or "转好了", time.time() - start)
        return web.json_response(back)

    async def listen(self, data):
        try:
            await asyncio.wait_for(self.hearing.acquire(), listen.QUEUE)
        except asyncio.TimeoutError:
            return {"text": "", "why": "正在听别的，过几秒再试"}
        try:
            small = await asyncio.to_thread(listen.thin, data)
            if not self.wire:
                raise Gone("还没连上")
            return await self.wire.call("listen", listen.WHOLE, data=small)
        finally:
            self.hearing.release()

    # ---- 在群里说话，借 Claude Code 想 ----
    def mine(self, req):
        """钥匙对不对。两种写法都认：Authorization，或者 Claude 接口用的 x-api-key。"""
        return knows(req, self.key) or hmac.compare_digest(req.headers.get("x-api-key", "").encode(), self.key.encode())

    async def h_messages(self, req):
        """Claude Messages 格式进、同样格式出。忙、次数用完是 429，没想成是 502，那头就退回原来的模型。"""
        bad = lambda code, kind, why: web.json_response({"type": "error", "error": {"type": kind, "message": why}}, status=code)
        if not self.mine(req):
            return bad(401, "authentication_error", "钥匙不对")
        try:
            return web.json_response(await self.thinker.messages(await req.json(), lambda: req.transport is None or req.transport.is_closing()))
        except Busy as ex:
            return bad(429, "rate_limit_error", str(ex))
        except Failed as ex:
            return bad(502, "api_error", str(ex))
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            return bad(400, "invalid_request_error", "格式不对")

    async def h_mcp(self, req):
        """上面开的那个 claude 来用工具。地址里那串是一次性的，想完就作废。"""
        if req.method != "POST":
            return web.Response(status=405)
        back = await self.thinker.mcp(req.match_info["id"], await req.json())
        return web.json_response(back) if back else web.Response(status=202)

    # ---- 微信上的话 ----
    async def ask(self, text, images=(), voice="", who=OWNER, stickers=()):
        try:
            if not self.wire:
                raise Gone("还没连上")
            more = {k: v for k, v in (("images", images), ("voice", voice), ("who", who if who != OWNER else ""), ("stickers", stickers)) if v}
            return await self.wire.call("wechat", 50, text=text[:8000], **more)
        except (Gone, Refused) as ex:
            log.warning("没问成：%s", ex)
            return "我这会儿连不上自己的脑子，过一会儿再发我一遍。"

    def sender(self, body):
        """这句是谁说的。微信机器人按微信编号认过人，写在 from 里；没写的是老版本，那时只有主角色的私聊会过来。不该来的返回空。"""
        by = body.get("from")
        if by is None:
            return OWNER
        fine = isinstance(by, dict) and by.get("who") in PEOPLE and by.get("place") == "private" and not by.get("others")
        return by["who"] if fine else ""

    async def h_chat(self, req):
        if not knows(req, self.key):
            return web.json_response({"error": {"message": "钥匙不对"}}, status=401)
        body = await req.json()
        messages, who = body.get("messages") or [{}], self.sender(body)
        (text, images, voice), start = unpack(messages[-1].get("content")), time.time()
        text, more = text.strip(), {}
        if text == TEST:
            say = "OK" if self.wire else "小助手开着，但还没连上小黑的大脑，看 data/log.txt"
        elif not any(m.get("role") == "system" and self.key in words(m.get("content")) for m in messages):
            log.warning("提示词里没有钥匙，不是主角色的私聊，没往小黑那儿送")
            return web.json_response({"error": {"message": "这个联系人没有指定小黑的提示词"}}, status=403)
        elif not who:
            log.warning("不是主角色或乙号的私聊，没往小黑那儿送")
            return web.json_response({"error": {"message": "只接主角色和乙号的私聊，群里的、别人的不接"}}, status=403)
        else:
            say = await self.ask(text, images, voice, who, body.get("stickers") or ())   # 能发的表情包有哪些，图在微信机器人那儿
            if isinstance(say, dict):   # 除了字，还有小黑自己画的图、说的话
                say, more = str(say.get("text") or ""), {"attachments": say["attachments"]}
            log.info("微信：回了%s一句%s%s，用了 %.1f 秒", who, "（带图）" if images else "（语音）" if voice else "", f"，附了 {len(more['attachments'])} 样" if more else "", time.time() - start)
        return web.json_response({"id": f"chatcmpl-{uuid.uuid4().hex}", "object": "chat.completion", "created": int(start), "model": "xiaohei",
                                  "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": say, **more}}],
                                  "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}})

    async def h_status(self, _):
        return web.json_response({"brain": bool(self.wire)})

    async def serve(self):
        app = web.Application(client_max_size=2 ** 25)  # 历史消息和图会一起带过来
        app.add_routes([web.post("/v1/chat/completions", self.h_chat), web.get("/v1/notices", self.h_notices), web.post("/v1/notices/done", self.h_notices_done), web.post("/v1/make", self.h_make), web.get("/v1/character", self.h_character), web.get("/v1/people", self.h_people), *(web.post(f"/v1/{k}", self.h_memory) for k in ("memory", "now", "said", "remember", "person")), web.post("/v1/listen", self.h_listen), web.post("/v1/messages", self.h_messages), web.route("*", "/mcp/{id}", self.h_mcp), web.get("/status", self.h_status), web.post("/peer", self.h_peer), web.post("/work", self.h_work)])
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", self.cfg["port"])
        await site.start()
        return runner, site

    async def run(self):
        runner, _ = await self.serve()
        jobs = [asyncio.create_task(f()) for f in (self.link, self.send_events, self.send_beats, self.send_log, self.keep_up, self.keep_new, self.give_way, self.keep_hooks, self.send_asks, self.live.keep, self.watch.keep)]
        log.info("小助手已就绪：本机 %s", self.cfg["port"])
        for s in (signal.SIGINT, signal.SIGTERM):
            asyncio.get_running_loop().add_signal_handler(s, self.stop.set)
        await self.stop.wait()
        for j in jobs:
            j.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        await self.worker.stop()
        await self.thinker.stop()
        await runner.cleanup()


def load():
    """setup.json 是安装包带来的，projects.json 是在这台电脑上登记的项目 {念出来的名字: 目录}。"""
    mine = HERE / "projects.json"
    return json.loads((HERE / "setup.json").read_text(encoding="utf-8")) | {"projects": json.loads(mine.read_text(encoding="utf-8")) if mine.exists() else {}}


if __name__ == "__main__":
    if sys.argv[1:] == ["check"]:  # 更新前先看新程序能不能跑起来
        sys.exit(0)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%m-%d %H:%M:%S")

    async def start():
        await PC(load(), HERE / "data").run()
    asyncio.run(start())
