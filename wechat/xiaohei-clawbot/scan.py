# -*- coding: utf-8 -*-
"""给一个人出码、等他扫、存下登录。在后台自己跑，进展写在 出码/<名字>.json，“看”读的就是它。

谁扫了这张码，谁在这儿就是这个人，权限也跟着给他：所以码只给本人。绑过的人再扫（过期了），得还是原来那个微信；换人要先“退”。
一个微信只能绑一个人。凭证只存进 登录/<名字>.json，不打印、不进日志。
"""
import json
import os
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path

import requests

import agent_core
import agent_tasks
import ilink
from agent_core import write_json

WHOLE, CODES = 540, 3        # 秒：一共等多久；过期了最多换几张
FONT = "/mnt/c/Windows/Fonts/msyh.ttc"
BRAIN = Path(agent_core.__file__).parent / "config" / "agent.json"


def draw(text, name, to):
    """码的下面写明给谁扫。"""
    import qrcode
    from PIL import Image, ImageDraw, ImageFont
    code = qrcode.make(text, box_size=12, border=4, error_correction=qrcode.constants.ERROR_CORRECT_M).convert("RGB")
    whole = Image.new("RGB", (code.width, code.height + 60), "white")
    whole.paste(code, (0, 0))
    try:
        ImageDraw.Draw(whole).text((code.width // 2, code.height + 10), f"只给{name}本人用微信扫", fill="black", font=ImageFont.truetype(FONT, 30), anchor="mm")
    except OSError:
        pass                     # 没有中文字体就不写，文件名里也有名字
    whole.save(to)


def to_mac(png, agent_json=BRAIN):
    """传到 Mac 的“下载”，返回说了什么。做法跟 xiaohei 传 一样，一块块送，准不准由小助手定。

    等人扫要九分钟，叫出码的那件活多半先收工了。所以照实报是哪件活叫起来的，再带上微信钥匙说明自己是这台电脑上常驻的：
    收了工的活能不能传，由小助手的身份校验决定。它不认就是没传成，不去掉编号装成别人。
    """
    brain = json.loads(Path(agent_json).read_text(encoding="utf-8"))["brain"]
    job = os.environ.get("XIAOHEI_WORKER") and os.environ.get("XIAOHEI_JOB")
    try:
        head = {"X-Xiaohei": "1", "Authorization": "Bearer " + agent_core.brain_key({"key_file": agent_tasks.linux(brain["key_file"])})} | ({"X-Xiaohei-Job": job} if job else {})
        with requests.Session() as s:
            s.trust_env = False                          # 本机的小助手，不走代理

            def ask(far, what, **args):
                got = s.post(brain["url"].rstrip("/").removesuffix("/v1") + "/peer", json={"do": "parcel", "args": {"far": far, "what": what, "args": args}}, headers=head, timeout=(5, 70)).json()
                if "ok" not in got:
                    raise ValueError(str(got.get("error") or "小助手没接")[:150])
                return got["ok"]
            it, id = ask(False, "look", path=str(png)), uuid.uuid4().hex
            to = ask(True, "spot", name=it["name"], to="")
            for at in range(0, max(it["size"], 1), it["step"]):
                ask(True, "write", id=id, at=at, data=ask(False, "read", path=it["path"], at=at))
            return f"传好了，在 Mac 的 {ask(True, 'end', id=id, sum=it['sum'], to=to)}"
    except ValueError as ex:
        return f"没传成：{ex}"
    except (OSError, KeyError) as ex:
        return f"没传成：{type(ex).__name__}"


class Scan:
    def __init__(self, home, net, name, send=None, folder=None, nap=time.sleep):
        """send(png)：出了一张就拿去传，不传是 None。"""
        self.home, self.net, self.name, self.send, self.nap = Path(home), net, name, send, nap
        self.folder = Path(folder or Path(tempfile.gettempdir()) / f"clawbot-ma-{os.getuid()}")
        self.sheet, self.number = self.home / "出码" / f"{name}.json", self.home / "出码" / f"{name}.数字"
        self.file, self.pngs = self.home / "登录" / f"{name}.json", []
        self.now = {}

    def note(self, say, **more):
        self.now |= {"say": say, "at": time.time(), "pid": os.getpid(), "done": False, **more}
        write_json(self.sheet, self.now)

    def _show(self, n):
        code, text = self.net.code()
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        png = self.folder / f"扫码-给{self.name}-{datetime.now():%H%M%S}.png"
        draw(text, self.name, png)
        self.pngs.append(png)
        self.note(f"第 {n} 张码出来了，等{self.name}扫", png=str(png), n=n, mac="正在传")
        self.note(self.now["say"], mac=self.send(png) if self.send else "没传，只在这台电脑上")
        return code

    def run(self):
        for one in (self.sheet.parent, self.file.parent):
            one.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.number.unlink(missing_ok=True)
        try:
            ok, say = self._run()
        except ilink.Offline as ex:
            ok, say = False, f"连不上微信那头（{ex}），过会儿再出一次"
        except ilink.Refused as ex:
            ok, say = False, f"微信那头不给码（{ex}）"
        except SystemExit:
            ok, say = False, "叫停了"
        except Exception as ex:
            ok, say = False, f"半路出错（{type(ex).__name__}），再出一次"
        finally:
            for png in self.pngs:
                png.unlink(missing_ok=True)          # 用过的、过期的码不留
            self.number.unlink(missing_ok=True)
        self.note(say, done=True, ok=ok, png="")
        return ok

    def _run(self):
        n, base, number, end = 1, self.net.home, "", time.monotonic() + WHOLE
        code = self._show(n)
        while time.monotonic() < end:
            try:
                r = self.net.scanned(base, code, number)
            except ilink.Offline:
                self.nap(2)
                continue
            s = r.get("status")
            if s == "confirmed":
                return self._bind(r)
            if s == "scaned_but_redirect" and r.get("redirect_host"):
                base = "https://" + r["redirect_host"]
            elif s == "scaned":
                number = ""
                if self.now["say"] != "扫上了，等 TA 在手机上点确认":
                    self.note("扫上了，等 TA 在手机上点确认")
            elif s == "need_verifycode":
                self.note(("上回填的数字不对，" if number else "") + f"手机上显示了一串数字，填进来：clawbot 填 {self.name} 数字")
                number = self._typed(end)
                continue
            elif s in ("expired", "verify_code_blocked"):
                n, number, base = n + 1, "", self.net.home
                if n > CODES:
                    return False, f"{CODES} 张码都过期了，要扫的时候再出"
                code = self._show(n)
            elif s == "binded_redirect":
                return False, "那头说已经绑过了，没给新的登录"
            self.nap(1)
        return False, "等了九分钟没人扫，要扫的时候再出"

    def _typed(self, end):
        while time.monotonic() < end:
            if self.number.exists() and (got := self.number.read_text(encoding="utf-8").strip()):
                self.number.unlink(missing_ok=True)
                self.note("数字填上了，等微信那头认")
                return got
            self.nap(0.5)
        return ""

    def _bind(self, r):
        user = r.get("ilink_user_id")
        if not (user and r.get("bot_token") and r.get("ilink_bot_id")):
            return False, "那头没说清是谁扫的，没绑"
        for other in self.file.parent.glob("*.json"):
            d = json.loads(other.read_text(encoding="utf-8"))
            if d["user"] == user and other != self.file:
                return False, f"扫码的这个微信已经绑给{other.stem}了，没绑"
            if other == self.file and d["user"] != user:
                return False, f"扫码的不是原来那个{self.name}，没绑。真要换个微信，先 clawbot 退 {self.name}"
        base = r.get("baseurl") or self.net.home
        write_json(self.file, {"bot": r["ilink_bot_id"], "user": user, "token": r["bot_token"], "base": base, "at": datetime.now().isoformat(timespec="seconds")})
        self.file.chmod(0o600)
        return True, f"{self.name}绑好了，叫 TA 在微信里随便发一句就通"
