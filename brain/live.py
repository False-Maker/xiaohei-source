"""上线微信机器人：主角色在自己的微信私聊里说了上，大脑才叫到这儿。人不在电脑前也能上。

只做这一件：在登记过的那个项目里跑写死名字的一个脚本，测试、备份、重启、自检、退回旧版都是脚本的事。
派来的活叫不到这儿，本机也没有口子。脚本不归小助手管死活：小助手中途重启，它照样跑完，回来接着等结果。
平时也看着它（Watch）：好一阵没来取消息，就让脚本去看是不是死了，死了拉起来；掉了登录、拉不起来，告诉主角色。
  上线.py --看                        只看不动，最后一行打一个 JSON：{"ok", "why", "what": [这次要上的], "version"}
  上线.py --上 版本 --结果 文件        真上。做完往那个文件里写 {"ok", "say"}
  上线.py --查                        只看不动，几秒，最后一行 {"login": 登着没有，看不出是 null, "locked", "up": 机器人在不在跑}
  上线.py --拉起                      先看死没死，真死了才拉，最后一行 {"ok", "did": 动手了没有, "say": 大白话}
"""
import asyncio
import json
import logging
import os
import signal
import subprocess
import time
from pathlib import Path

from store import write_atomic
from workspace import scrub

PROJECT, SCRIPT = "微信自动化", "上线.py"
LOOK, WHOLE = 150, 900   # 秒。看一眼最多多久；上线最多等多久
log = logging.getLogger("live")


class Live:
    def __init__(self, projects, working, folder, report):
        """projects：{名字: [目录]}。working(项目)：手上有没有派来的活在改它。folder：存进度的目录。report(ok, say)：告诉大脑，送到了返回真。"""
        self.projects, self.working, self.report = projects, working, report
        self.file, self.result, self.out = folder / "上线.json", folder / "上线结果.json", folder / "上线输出.txt"
        self.now = _read(self.file)   # {"pid", "at", "done", "ok", "say", "sent"}
        self.looking = False
        self.pause = folder.parent / "个人微信停用"   # 只停个人号，重启助手、面板或电脑都不解除

    @property
    def paused(self):
        try:
            self.pause.lstat()
        except FileNotFoundError:
            return False
        except OSError:
            pass   # 无法确认时不能自行恢复
        return True

    @property
    def on(self):
        """正在上。"""
        return bool(self.now) and not self.now.get("done")

    def _save(self):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(self.file, json.dumps(self.now, ensure_ascii=False, indent=1))
        self.file.chmod(0o600)

    def _where(self):
        """能上就返回 (目录, "")，不能就是 (None, 为什么)。"""
        if self.paused:
            return None, "个人微信机器人已停用，不会自动启动。"
        cwd = next((p for p in self.projects.get(PROJECT, ()) if (Path(p) / SCRIPT).is_file()), None)
        why = ("正在上着呢，等结果。" if self.on else "我手上还有件活在改它，干完再上。" if self.working(PROJECT) else
               "" if cwd else "Windows 电脑上还没有上线脚本，这次得到那台上说。")
        return (None, why) if why else (cwd, "")

    async def look(self):
        """这次要上什么、能不能上。只看，不动。"""
        cwd, why = self._where()
        if why or self.looking:
            return {"ok": False, "why": why or "上一遍还没看完，等一会儿。"}
        self.looking = True
        p = await asyncio.create_subprocess_exec("python3", SCRIPT, "--看", cwd=cwd, start_new_session=True, limit=2 ** 22,
                                                 stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        try:
            out = (await asyncio.wait_for(p.communicate(), LOOK))[0].decode(errors="replace").strip()
            r = json.loads(out.splitlines()[-1])
            what, version = [scrub(str(w))[:200] for w in r.get("what") or []][:20], str(r.get("version") or "")[:80]
            if r.get("ok") is True and what and version and not version.startswith("-"):
                return {"ok": True, "what": what, "version": version}
            return {"ok": False, "why": scrub(str(r.get("why") or "脚本没说为什么。"))[:500]}
        except asyncio.TimeoutError:
            return {"ok": False, "why": f"看了 {LOOK // 60} 分多钟还没看完，先停了。"}
        except (ValueError, IndexError, AttributeError, TypeError):
            log.error("上线脚本的话看不懂：%s", scrub(out[-300:]))
            return {"ok": False, "why": "上线脚本出错了，得到 Windows 上看。"}
        finally:
            self.looking = False
            if p.returncode is None:
                os.killpg(p.pid, signal.SIGKILL)
                await p.wait()

    async def go(self, version):
        """真上。version 是刚跑过测试、发给他看的那一版，脚本会对，之后又改过就不上。"""
        cwd, why = self._where()
        if why:
            return {"ok": False, "why": why}
        self.result.unlink(missing_ok=True)
        self.now = {"at": time.time(), "version": version}
        self._save()
        with open(self.out, "wb") as out:
            p = await asyncio.create_subprocess_exec("python3", SCRIPT, "--上", version, "--结果", str(self.result), cwd=cwd, start_new_session=True,
                                                     stdin=asyncio.subprocess.DEVNULL, stdout=out, stderr=asyncio.subprocess.STDOUT)
        self.now["pid"] = p.pid
        self._save()
        log.info("开始上线微信机器人 %s", version)
        return {"ok": True}

    async def keep(self):
        """等脚本的结果，送到大脑为止。"""
        while True:
            await asyncio.sleep(2)
            try:
                if self.on:
                    await self._check()
                if self.now and self.now.get("done") and not self.now.get("sent") and await self.report(ok=self.now["ok"], say=self.now["say"]):
                    self.now["sent"] = True
                    self._save()
            except Exception as ex:
                log.error("上线的结果没弄好：%s %s", type(ex).__name__, ex)

    async def _check(self):
        if not self.now.get("pid") and time.time() - self.now["at"] < 30:   # 正在拉起来
            return
        alive = await asyncio.to_thread(_alive, self.now.get("pid"))   # 先看它在不在，再看结果：反过来会漏掉中间那一下写完的
        r = _read(self.result)
        if r:
            ok, say = r.get("ok") is True, scrub(str(r.get("say") or "脚本没留下话。"))[:800]
        elif not alive:
            ok, say = False, "上线脚本半路没了，没留下结果，机器人开没开着不知道，要去 Windows 上看一眼。"
        elif time.time() - self.now["at"] > WHOLE:
            ok, say = False, f"上了 {WHOLE // 60} 分钟还没完，要去 Windows 上看一眼。"
        else:
            return
        self.now |= {"done": True, "ok": ok, "say": say}
        self._save()
        log.info("上线微信机器人：%s，用了 %.0f 秒", "成了" if ok else "没成", time.time() - self.now["at"])


def spot(t):
    return time.strftime("%H:%M", time.localtime(t))


class Watch:
    """看着微信机器人。它每 5 秒单独报一次心跳；真死假死由脚本看清楚再动，发图、发语音堵住的也会晚来。"""
    QUIET, WORKED = 90, 600   # 秒。这么久没来就去看看；手上有活正在改它的，多等等，那边多半是自己停的
    AGAIN, STEP = 300, 10     # 秒。没拉起来的隔多久再试，好好的隔多久看一眼掉没掉登录；多久醒一次
    RAISE = 480               # 秒。看一次、拉一次最多等多久

    def __init__(self, live, report):
        """report(up, say)：告诉大脑，送到了返回真。"""
        self.live, self.report = live, report
        self.heard, self.next, self.new = time.monotonic(), time.monotonic() + self.AGAIN, True
        self.retry = 0   # 拉起的冷却时间不是心跳。面板手停也会返回 ok，但机器人并没回来。
        self.since, self.why, self.off, self.out = 0, "", 0, None   # 什么时候停的；告诉过他是为什么；连着几回看见掉了登录；还没送到大脑的话

    def hear(self):
        self.heard, self.retry = time.monotonic(), 0

    async def keep(self):
        while True:
            await asyncio.sleep(self.STEP)
            try:
                await self.look()
                if self.out and await self.report(**self.out):
                    self.out = None
            except Exception as ex:
                log.error("看机器人在不在，没看成：%s %s", type(ex).__name__, ex)

    async def look(self):
        now = time.monotonic()
        if self.live.paused:
            # 手动停用不是故障；既不探测个人号登录，也不重试拉起或补报旧故障。
            self.since, self.why, self.off, self.out = 0, "", 0, None
            self.heard, self.next, self.retry = now, now + self.AGAIN, 0
            return
        cwd = next((p for p in self.live.projects.get(PROJECT, ()) if (Path(p) / SCRIPT).is_file()), None)
        if self.live.on or not cwd:
            return
        silent = now - self.heard
        if silent > self.QUIET:
            # 改微信时只延后拉起，不把这十分钟当成还在收消息，也不拿登录状态猜恢复。
            self.off = 0
            if now >= self.retry and (silent > self.WORKED or not self.live.working(PROJECT)):
                await self._raise(cwd, now)
            return
        if self.why == "停了":   # 个人号重新报了心跳
            self._up()
        elif self.new and self.heard > now - self.STEP * 2:   # 小助手重启前说过它停了的，撤掉
            self.new, self.out = False, self.out or {"up": True, "say": ""}
        if now >= self.next:
            await self._login(cwd, now)

    async def _raise(self, cwd, now):
        self.retry = now + self.AGAIN
        since = self.since or time.time() - (now - self.heard)
        r = await self._run(cwd, "--拉起")
        if self.live.paused or (r.get("ok") is True and r.get("did") is not True):
            return   # 没动手不等于恢复；原有告警等真心跳或确认登录才撤
        self.since = since
        if r.get("ok") is not True:
            return self._down("停了", f"我从 {spot(self.since)} 起收发不了群消息了。没拉起来，原因是{scrub(str(r.get('say') or '上线脚本没说为什么'))[:300].rstrip('。')}。每五分钟会再试一次。")
        self.hear()
        self._up()

    async def _login(self, cwd, now):
        self.next, r = now + self.AGAIN, await self._run(cwd, "--查")
        if self.live.paused or r.get("disabled") or r.get("up") is False:
            self.off = 0   # 面板手停也会查出没登录，不能把它当成运行中的机器人
            return
        self.off = self.off + 1 if r.get("login") is False else 0
        if self.off == 2:   # 一回看不准，隔五分钟连着两回才算
            self.since = self.since or time.time()
            self._down("掉登录", "个人微信掉登录了，群消息暂时收发不了。去 Windows 上重新扫码登录。")
        elif r.get("login") is True and self.why == "掉登录":
            self._up()

    def _down(self, why, say):
        """同一回只说一次。"""
        if self.why != why:
            self.why, self.out = why, {"up": False, "say": say}
            log.error("微信机器人：%s", say)

    def _up(self):
        self.out = {"up": True, "say": f"我又能收发群消息了。{spot(self.since)} 到 {spot(time.time())} 之间的群消息可能有遗漏。"}
        self.since, self.why, self.off = 0, "", 0
        log.info("微信机器人又好了")

    async def _run(self, cwd, do):
        p = await asyncio.create_subprocess_exec("python3", SCRIPT, do, cwd=cwd, start_new_session=True, limit=2 ** 22,
                                                 stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        try:
            out = (await asyncio.wait_for(p.communicate(), self.RAISE))[0].decode(errors="replace").strip()
            r = json.loads(out.splitlines()[-1])
            return r if isinstance(r, dict) else {}
        except asyncio.TimeoutError:
            return {"say": f"拉了 {self.RAISE // 60} 分钟还没好"}
        except (ValueError, IndexError):   # 脚本还没有这一招，或者出错了
            log.error("上线脚本 %s 的话看不懂：%s", do, scrub(out[-200:]))
            return {"say": "上线脚本出错了，得到 Windows 上看"}
        finally:
            if p.returncode is None:
                os.killpg(p.pid, signal.SIGKILL)
                await p.wait()


def _read(file):
    try:
        r = json.loads(file.read_text(encoding="utf-8"))
        return r if isinstance(r, dict) else {}
    except (OSError, ValueError):
        return {}


def _alive(pid):
    """那个脚本还在不在。编号会被别的程序用上，所以连命令一起认。"""
    if not pid:
        return False
    out = subprocess.run(["ps", "-o", "stat=,command=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout.strip()
    return SCRIPT in out and not out.startswith("Z")
