"""几台电脑上的小黑互相说话，都从大脑这儿过：谁在线、各有哪些项目、问一声、派件活、翻记事本、对记忆。

大脑只管传话和记账。能不能做、怎么做，由接活的小黑自己把关（worker.py、guard.py）。对记忆时抄本直接转过去，不在云上留。
"""
import asyncio
import json
import logging
import re
import uuid
from datetime import datetime, timedelta
from functools import partial

import config
import update
from names import HER, HIM, MAC, ODD, WIN, giver, ours, whom
from store import write_atomic
from wire import Gone, Refused
from workspace import scrub

KEEP_DAYS = 14
LONG = 20000
TICKETS = re.compile(r"\A(?:Mac交件：[0-9a-f]{6}-[0-9a-f]{32}\n)+")
log = logging.getLogger("peers")


class Peers:
    def __init__(self, links, file, notebook, news):
        """links：{电脑: 那根线}。news(job, back)：桌上或微信上派的活有信了；back 是接活的刚连上，问问记下的还发不发。"""
        self.links, self.file, self.notebook, self.news = links, file, notebook, news
        saved = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}
        self.projects, self.items = {n: saved.get("projects", {}).get(n, []) for n in links}, [j for j in saved.get("jobs", []) if j["to"] in links]

    def _save(self):
        old = f"{datetime.now() - timedelta(days=KEEP_DAYS):%Y-%m-%dT%H:%M}"
        self.items = [j for j in self.items if j["at"] >= old]
        write_atomic(self.file, json.dumps({"projects": self.projects, "jobs": self.items}, ensure_ascii=False, indent=1))

    def _job(self, jid):
        return next((j for j in self.items if j["id"] == jid), None)

    def other(self, me):
        return next(n for n in self.links if n != me)

    def where(self, project, said=""):
        """说的是哪个小黑：说了就听他的；没说就看项目登记在谁那儿，两边都有就看最近是谁在干，还分不出算 Mac小黑。"""
        said = str(said or "").lower()
        if "win" in said or "另一台" in said or "那台" in said:
            return WIN
        if said or project == ODD or project not in self.projects[WIN]:
            return MAC
        return WIN if project not in self.projects[MAC] or self.notebook.last(project) == WIN else MAC

    def does(self, me):
        """me 的助手能叫大脑做的事。"""
        return {n: partial(f, me) for n, f in (("here", self.here), ("who", self.who), ("ask", self.ask), ("give", self.give), ("jobs", self.jobs), ("send", self.send),
                                               ("drop", self.drop), ("halt", self.halt), ("done", self.done), ("notes", self.notes), ("mirror", self.mirror), ("enroll", self.enroll), ("unroll", self.unroll), ("rename", self.rename), ("piece", self.piece), ("parcel", self.parcel))}

    async def here(self, me, projects=()):
        """助手连上时报一声自己有哪些项目。之前记下、等它开机的活，问一声发不发，只问一次。"""
        self.projects[me] = [str(p)[:40] for p in projects][:60]
        new = [j for j in self.items if j["to"] == me and j["state"] == "等着" and not j.get("asked")]
        for j in new:
            j["asked"] = ours(j.get("by"))
        self._save()
        for j in new:
            await (self.news(j, True) if j["asked"] else self._send(j))   # 群里的人派的没处问，连上就发；编号没变，发重了也只干一遍
        try:
            await self.links[self.other(me)].call("mirror_now")
        except (Gone, Refused):
            pass

    async def who(self, me, version=False):
        status = ""
        if version and config.load().get("pc_version"):
            status = await self.pc_version()
        return [{"name": n, "me": n == me, "online": link.online, "projects": self.projects[n],
                 **({"version": status} if n == WIN and status else {})} for n, link in self.links.items()]

    async def pc_version(self):
        link = self.links[WIN]
        wire = link.wire
        if not wire:
            return "没连着，无法核对"
        try:
            info = await link.call("running_version", 3)
            target = await asyncio.to_thread(update.target)
        except (Gone, Refused, OSError):
            return "没拿到助手或云上的版本，无法核对"
        if link.wire is not wire:
            return "查询时连接变了，无法核对"
        if not target:
            return "云上缺包或签名，无法核对"
        have = info.get("version") if isinstance(info, dict) else None
        if not isinstance(have, str) or not re.fullmatch("[0-9a-f]{64}", have):
            return "助手没有报运行版，无法核对"
        if have == target:
            return f"运行版与云上包一致（{have[:12]}）"
        why = {"busy": "手上有活，等空闲再查更新", "pending": "正等检查更新", "checking": "正在检查更新",
               "applying": "正在换包", "stopping": "正在退出，等重连再查", "failed": "上次换包失败",
               "error": "上次检查更新出错"}.get(str(info.get("step")), "原因未知")
        return f"版本不一致（运行 {have[:12]}，云上 {target[:12]}），{why}"

    async def ask(self, me, question, project="", to=""):
        """让另一个小黑当场查，只看不改。"""
        to = to or self.other(me)
        if not self.projects[to]:
            return f"{to}还没有登记项目，没法查。"
        if project and project not in self.projects[to]:
            return f"{to}没有登记这个项目。登记过的有：" + ("、".join(self.projects[to]) or "还没有")
        try:
            return await self.links[to].call("look_up", 165, question=question, project=project, detail=me in self.links)
        except Gone:
            return f"{to}没连着，或者没回话，没查成。"

    async def piece(self, _, to, **args):
        """派活带的图，一小块一小块原样递给接活的，这儿不留。"""
        return await self.links[to].call("piece", 40, **args)

    async def parcel(self, me, what, args):
        """两台电脑之间传文件，一小块一小块原样递过去，这儿不留。没递到是空的。"""
        try:
            return {"ok": await self.links[self.other(me)].call("parcel", 45, what=what, args=args)}
        except Gone:
            return None

    async def give(self, me, project, task, to="", by="", pics=None, boss="", after="", look=False, docs=()):
        """派一件活。after：接着哪件说，正在干就把话递进去，干完后由 worker.py 找原来那串。look：只查不改。boss：Mac小黑在窗口里派的，写着是哪个会话，有事请示先叫醒它。by：谁派的（names.giver），干完了告诉谁；没写算主角色的。pics：带了图的，图已经一块块递过去了，这儿只记编号和各张的 sha256，接活的对得上才开工。docs：微信上别人派活带来的文件，在派活那台上的全路径，接活的自己去拿。
        返回这件活，say 是给人看的一句；带了图的，files 是真收到了几张。"""
        by = giver(by)
        to, task = to or (self.other(me) if ours(by) else WIN), str(task or "").strip()
        no = ("没说要做什么。" if len(task) < 2 else
              f"没派：写了 {len(task)} 字，一件最多 {LONG} 字。长的写成文件，用 xiaohei 传 过去，派活时说文件在哪。" if len(task) > LONG else
              "没派：群里的人派的，只从微信机器人那儿来。" if not ours(by) and me != WIN else
              f"没派：{to}没有登记“{project}”。登记过的有：" + ("、".join(self.projects[to]) or "还没有") if project not in self.projects[to] else
              f"图没传过去，没派：{to}没连着。" if pics and not self.links[to].online else "")   # 不带图的可以先记下，图不在云上留，记不了
        if no:
            return {"id": "", "state": "没接", "say": no} | ({"files": 0} if pics else {})
        job = {"id": uuid.uuid4().hex[:6], "from": me, "to": to, "project": project, "task": task, "state": "等着", "at": datetime.now().isoformat(timespec="seconds"), **({"by": by} if by else {}), **({"sid": str(boss)[:60]} if boss and me == MAC else {}), **({"pics": pics, "files": len(pics["sums"])} if pics else {}), **({"after": str(after)[:40]} if after else {}), **({"look": True} if look else {}), **({"docs": [str(p)[:500] for p in docs][:20]} if docs else {})}
        self.items.append(job)
        log.info("派活 %s -> %s %s %s", me, to, project, job["id"])
        return await self._send(job)

    async def _send(self, job):
        by = giver(job.get("by"))
        with_pics, more = {"pics": job["pics"]} if job.get("pics") else {}, ({"by": by} if whom(by) != HIM else {}) | {k: job[k] for k in ("after", "look", "docs") if job.get(k)}
        say = f"{job['to']}没连着，还没发，先记下了，编号 {job['id']}。等它连上" + ("会问一声要不要发。" if ours(by) else "就发。")
        if self.links[job["to"]].online:
            try:
                r = await self.links[job["to"]].call("run_task", 40, id=job["id"], project=job["project"], task=job["task"], sender=job["from"], **with_pics, **more)
                job["state"], say = ("在干", f"派过去了，编号 {job['id']}，{job['to']}已经开始干了。") if r["ok"] else ("没接", "没派成：" + r["say"])
                if r.get("joined"):   # 没另开一件，结果跟着那件一起回
                    job |= {"state": "并进去了", "joined": r["joined"]}
                    say = f"{job['to']}正在干 {r['joined']} 那件，话递给它了。"
                if with_pics:
                    job["files"] = r.get("files", 0)
            except Gone:
                pass  # 编号没变，再发一次也只干一遍
            except Refused as ex:
                job["state"], say = "没接", f"没派成：{ex}"
                if with_pics:
                    job["files"] = 0
        self._save()
        return {k: v for k, v in job.items() if k not in ("pics", "docs")} | {"say": say}

    async def send(self, _, id):
        """之前没连上、记下的，现在发。"""
        job = self._job(id)
        if not job or job["state"] != "等着":
            return {"id": id, "state": job["state"] if job else "没有", "say": "没有等着发的这一件。"}
        return await self._send(job)

    async def drop(self, _, id):
        job = self._job(id)
        if not job or job["state"] != "等着":
            return "没有等着发的这一件。已经在干的，要停就叫停。"
        job["state"] = "不要了"
        self._save()
        return f"划掉了：{job['task'][:100]}"

    async def halt(self, _, id):
        """正在干的，叫停。改过的留着。"""
        job = self._job(id)
        if not job or job["state"] != "在干":
            return "没有正在干的这一件。"
        try:
            ok = await self.links[job["to"]].call("halt", id=id)
        except (Gone, Refused):
            return f"{job['to']}没连着，这会儿停不了。"
        return f"叫停了：{job['task'][:60]}。改过的都留着。" if ok else f"{job['to']}手上没有这一件了。"

    async def step(self, j):
        """正在干的那件，问干活的那台这会儿在干什么（side.py 的 step）。没连着、已经干完了是空的。"""
        try:
            return await self.links[j["to"]].call("step", 8, id=j["id"]) or {} if j["state"] == "在干" else {}
        except (Gone, Refused):
            return {}

    async def jobs(self, me, id=""):
        """只有微信接收端按原编号取结果时需要交件标志，列表、记忆里只留正文。"""
        some = [j for j in self.items if not id or j["id"] == id][-20:]
        out = []
        for j, s in zip(some, await asyncio.gather(*map(self.step, some))):
            row = j | ({"now": s} if s else {})
            if "result" in row and not (id and me == j["from"] == WIN and j["to"] == MAC):
                row["result"] = TICKETS.sub("", row["result"])
            out.append(row)
        return out

    def waiting(self):
        return [j for j in self.items if j["state"] == "等着"]

    async def report(self):
        """正在别处干的，给“现在都在干嘛”用。"""
        now = [j for j in self.items if j["state"] == "在干"]
        return "\n".join(f"{j['to']}在 {j['project']} 里干{j['from']}派去的活，{j['at'][11:16]} 开始的：{j['task'][:80]}" + (f"。这会儿：{s['text']}" if s.get("text") else "") for j, s in zip(now, await asyncio.gather(*map(self.step, now))))

    def late(self, first, more, now=None):
        """干久了、该报一声的：满 first 分钟报头一回，以后隔 more 分钟一回。只报他俩自己派的；群里人的在群里说，程序派的（夜里那轮、理记忆）没写是哪个窗口，也不报。"""
        now = now or datetime.now()
        for j in self.items:
            if j["state"] == "在干" and ours(j.get("by")) and (j.get("sid") or j["from"] not in self.links):
                if (now - datetime.fromisoformat(j.get("told") or j["at"])).total_seconds() >= 60 * (more if j.get("told") else first):
                    yield j

    def told(self, j):
        j["told"] = datetime.now().isoformat(timespec="seconds")
        self._save()

    async def done(self, me, id, ok, result, session="", hers=False):
        """干活的把结果送回来。收下就返回真，它就不再送了。"""
        job = self._job(id)
        if job and job["to"] == me and job["state"] in ("在干", "等着"):
            job |= {"state": "干完" if ok else "没成", "result": str(result)[:4000], "session": str(session)[:60], "end": datetime.now().isoformat(timespec="seconds")}
            self._save()
            self.notebook.add([{"id": f"job-{id}", "at": job["at"], "project": job["project"], "ask": f"（{job['from']}派来的）{scrub(job['task'][:400])}",
                                "result": TICKETS.sub("", job["result"]), "hers": hers or whom(job.get("by")) == HER}], me)
            log.info("派的活有结果了 %s %s", id, job["state"])
            if job["from"] not in self.links:
                await self.news(job, False)
        return True

    async def notes(self, _, words="", project="", days=7):
        return self.notebook.find(project, days, words)

    async def enroll(self, me, **args):
        """让另一个小黑找一遍有没有新项目。"""
        return await self.links[self.other(me)].call("enroll", 90, **args)

    async def unroll(self, _, name):
        return await self._whoever(name, "unroll", name=name)

    async def rename(self, _, name, to):
        return await self._whoever(name, "rename", name=name, to=to)

    async def _whoever(self, project, do, **args):
        """登记了这个项目的都去办。返回办成的是谁。"""
        return [n for n, link in self.links.items() if project in self.projects[n] and await link.call(do, **args)]

    async def mirror(self, me, do, args):
        """对记忆：原样转给另一个，自己不留。"""
        if do not in ("need", "put"):
            raise ValueError("不会做")
        to = self.links[self.other(me)]
        return await to.call(f"mirror_{do}", 60, **args) if to.online else None
