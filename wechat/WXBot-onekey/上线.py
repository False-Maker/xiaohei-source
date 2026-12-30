# -*- coding: utf-8 -*-
"""群面板发布流程的离线存档。仓库副本只允许 --查，固定返回停用；不要用来管理现网。
以下为原部署环境的接口说明（供阅读 Live 与 test_golive.py 时对照）：

    停用标记存在时四个入口都不检查微信、不登录面板、不停起；--查 返回 disabled=true。
    python3 上线.py --看                      只看不动：这次要上什么、能不能上。最后一行是 JSON {"ok", "what", "version"} 或 {"ok", "why"}
    python3 上线.py --上 版本 --结果 文件      真上：停、改配置、起、自检，不成就退回上一次好的那版。结果写进文件 {"ok", "say"}
    python3 上线.py --查                      只看不动，几秒：最后一行是 JSON {"login": 微信登着没有，看不出来是 null, "locked": 锁着屏没有, "up": 机器人真在跑没有}
    python3 上线.py --拉起                    真死了才动手：停干净、起好的那版、自检。最后一行是 JSON {"ok", "did", "say"}，最多 7 分钟

不管用户在微信私聊里说（小助手来叫，见 ~/xiaohei/live.py）还是在 Windows 上说，跑的都是它。“版本”是 --看 给的那一串，看完以后又改过就不上。
--查、--拉起 是小助手看门用的：机器人好久没去取消息，就来问真死还是假死。

- 这次要上什么：待上线.json，写完一件活加一条，格式见项目说明。上成了挪进 上线记录/。
- 代码是在原地改的，要上的时候盘上已经是新的，所以“好的那版”是每回自检通过后存下的：_备份/好的那版.json 指着是哪个目录。
- 只存、只退代码和 agent.json、config.json、prompt/ 这几样配置。群里记的事、聊天记录、日志、数据库一律不碰。
- 跟 Windows、微信、面板打交道的都在 Machine 里，测试（test_golive.py）整个换成假的。
"""
import argparse
import base64
import fcntl
import hashlib
import http.cookiejar
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
SYS32 = Path("/mnt/c/Windows/System32")
PANEL, HELPER = "http://127.0.0.1:10001", "http://127.0.0.1:18010/status"
PASSWORD = Path.home() / ".config/wechat-bot/panel-password"  # 不在仓库内
PERSONAL_STOP = Path.home() / "xiaohei/data/个人微信停用"  # 独立于面板、版本、备份；看不清也不碰个人号
STOPPED = "个人微信已停用，没动。私聊和通知走官方入口。"


def disabled():
    try:
        PERSONAL_STOP.lstat()
    except FileNotFoundError:
        try:
            return not PERSONAL_STOP.parent.is_dir()
        except OSError:
            return True
    except OSError:
        pass
    return True


CALM = 120                 # 秒：代码这么久没人动才上
TESTS = 80                 # 秒：测试最多跑多久。小助手等 --看 一共 150 秒
IDLE, LATELY = 90, 300      # 秒：等群里的话和图弄完最多多久；多久以内的才算手上的
TAIL = 20                    # 秒：派活的结果刚说出去、文件刚发一个，后面可能还跟着，静这么久才停
UP, CHECK, SETTLE = 60, 240, 8      # 秒：面板起来、自检最多等多久；接好以后再看几秒有没有报错
WHOLE, BACK = 700, 330     # 秒：从头到尾最多多久（要在 12 分钟里）；其中给退回旧版留多少
WAKE = 370                 # 秒：--拉起 从头到尾最多多久（要在 7 分钟里）
HANG = 300                 # 秒：主循环这么久没转才算卡死。发图、发语音、刚起来接微信都会堵一阵，别冤枉它
SPACE = 500 * 2 ** 20      # 盘上至少剩这么多才上
FOUR = {"主角色", "乙号", "Demo", "示例丙", "示例戊"}      # 名单上的人，有一个读不出权限就不起。名单改了，这儿跟着改
RIGHTS = ("import json, agent_core as A; s = A.Settings('config/agent.json'); "
          "print(json.dumps([[p.get('who') or p['name'] for w, p in s.people.items() if p.get('name') and s.can(w, 'assign')], list(s.private)]))")
WHAT, LONG = 20, 200       # 给用户看的最多几条、一条多长，小助手那头也是这么截的

BOT, CONF, LIB = "SiverWXbot_plus", "SiverWXbot_plus/config", "python_portable/Lib/site-packages/wechatauto"
SKIP = {"config", "memory", "panel_logs", "wxauto_logs", "wechatauto_logs", "old_wxbot_config", "docs", "__pycache__"}      # 数据、日志，不算代码
STARTERS = ("start_panel.ps1",)
READY, BROKEN = "初始化完成，开始监听消息", "初始化微信监听器失败"      # wxbot_core.py 的日志，改了那边要跟着改


# 第一次上只群版之前，好的那版仍会收私聊。不能为了拉起或回退，短暂恢复私聊或挪走官方依赖的共用模块。
GROUP_FILES = {f"{BOT}/{name}.py" for name in ("personal_stop", "group_route", "wx_common")}
NOT_GROUP = "旧版还会接私聊，不自动恢复。请核对备份后只上群版。"


class Failed(Exception):
    """这一步没成，要退回。话是给用户看的。"""


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def tidy(text):
    """给用户看的：地址、密钥、文件名抹掉，压成一行。"""
    text = re.sub(r"\d{1,3}(\.\d{1,3}){3}(:\d+)?|\b(sk|ghp|AKIA|LTAI)[-_A-Za-z0-9]{6,}|[^\s，。、：「」（）]+\.(py|json|md|ps1|bat|txt|html)\b", "（略）", str(text))
    return " ".join(text.split())


def code_only(files):
    """去掉配置，只留代码。要带上斜杠比：config_apply.py 这些是代码，只是名字像。"""
    return {f: h for f, h in files.items() if not f.startswith(CONF + "/")}


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def put(src, to):
    to.parent.mkdir(parents=True, exist_ok=True)
    tmp = to.with_name(to.name + ".tmp")
    shutil.copy2(src, tmp)
    os.replace(tmp, to)


def say(text):
    """一步步干到哪了。小助手存在“上线输出.txt”里。窗口关了打不出来就算了，不能因为这个停在半路。"""
    try:
        print(f"[{datetime.now():%H:%M:%S}] {text}", flush=True)
    except (OSError, ValueError):
        pass


# ---- 跟外面打交道的 ----
SCREEN = """
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
Add-Type -Namespace W -Name U -MemberDefinition '[DllImport("user32.dll")] public static extern System.IntPtr OpenInputDesktop(uint f,bool i,uint a); [DllImport("user32.dll")] public static extern bool GetUserObjectInformation(System.IntPtr h,int n,System.Text.StringBuilder s,int l,out int r);'
$s = New-Object Text.StringBuilder 256; $r = 0
$null = [W.U]::GetUserObjectInformation([W.U]::OpenInputDesktop(0, $false, 1), 2, $s, 256, [ref]$r)
$ids = @(Get-Process Weixin -ErrorAction SilentlyContinue | ForEach-Object Id)
$seen = @()
if ($ids) { foreach ($w in [Windows.Automation.AutomationElement]::RootElement.FindAll('Children', [Windows.Automation.Condition]::TrueCondition)) { if ($ids -contains $w.Current.ProcessId) { $seen += $w.Current.ClassName } } }
@{ desktop = "$s"; weixin = $ids.Count; windows = $seen } | ConvertTo-Json -Compress
"""
MINE = "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine -like '*%s*' -and $_.CommandLine -match 'web_server\\.py' }"
PROXY = "$p = Get-ItemProperty 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Internet Settings'; \"$($p.ProxyEnable) $($p.ProxyServer)\""


class Stay(urllib.request.HTTPRedirectHandler):
    """登录成了会跳到面板首页，不用跟过去：打开首页会顺手把配置重写一遍。"""
    def redirect_request(self, *a):
        return None


class Machine:
    def __init__(self, root):
        self.root, self.web = root, None

    now, sleep = staticmethod(time.time), staticmethod(time.sleep)

    def _ps(self, script, timeout=30):
        code = base64.b64encode(("$ProgressPreference='SilentlyContinue'; [Console]::OutputEncoding=[Text.Encoding]::UTF8\n" + script).encode("utf-16-le")).decode()
        r = subprocess.run([SYS32 / "WindowsPowerShell/v1.0/powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", code],
                           cwd="/mnt/c", stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
        return r.stdout.decode("utf-8", "replace").strip()

    def _python(self, args, cwd, timeout):
        """用机器人自己那个 Windows 的 python 跑。返回 (成没成, 说了什么)。"""
        env = {**os.environ, "PYTHONNOUSERSITE": "1", "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1", "WSLENV": "PYTHONNOUSERSITE:PYTHONUTF8:PYTHONDONTWRITEBYTECODE"}
        return self._run([self.root / "python_portable/python.exe", *args], cwd, timeout, env)

    @staticmethod
    def _run(cmd, cwd, timeout, env=None):
        with tempfile.TemporaryFile() as out:            # 不接管道：Windows 那头的子进程会占着不放
            try:
                code = subprocess.run(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, timeout=max(timeout, 1)).returncode
            except subprocess.TimeoutExpired:
                code = "超时"
            out.seek(0)
            return code == 0, out.read().decode("utf-8", "replace") + ("" if code == 0 else f"\n（退出：{code}）")

    # ---- 只看不动的 ----
    def free(self):
        return shutil.disk_usage(self.root).free

    def screen(self):
        """{"locked": 锁着屏没有, "login": 微信登着没有，看不出来是 None}"""
        got = json.loads(self._ps(SCREEN))
        seen = got.get("windows") or []
        seen = [seen] if isinstance(seen, str) else seen
        login = False if not got["weixin"] or "mmui::LoginWindow" in seen else True if "mmui::MainWindow" in seen else None      # 主窗口收进托盘就看不见
        return {"locked": got["desktop"] != "Default", "login": login}

    def tests(self, seconds):
        """每份测试单开一个进程，同时跑。返回 [(哪份, 过没过, 输出)]。"""
        jobs = [(p.name, lambda p=p: self._python(["-m", "unittest", f"tests.{p.stem}"], self.root / BOT, seconds)) for p in sorted((self.root / BOT / "tests").glob("test_*.py"))]
        jobs += [(p.name, lambda p=p: self._run([sys.executable, p.name], self.root, seconds)) for p in sorted(self.root.glob("test_*.py"))]
        with ThreadPoolExecutor(min(len(jobs), 12) or 1) as pool:
            return [(name, *f.result()) for name, f in [(name, pool.submit(go)) for name, go in jobs]]

    def config(self, script, write, seconds=30):
        return self._python([script, *(["--写"] if write else [])], self.root, seconds)

    def rights(self):
        """用盘上的代码读盘上的名单，返回谁的权限、谁的私聊读不出来。"""
        ok, out = self._python(["-c", RIGHTS], self.root / BOT, 30)
        can, private = json.loads(out.strip().splitlines()[-1]) if ok else ([], [])
        return sorted(FOUR - set(can) | {"主角色", "乙号"} - set(private))

    def login_word(self):
        """面板的用户名和密码，先跟存着的哈希对一遍，免得停了机器人才发现登不进去。不对就是 None。"""
        admin = read_json(self.root / CONF / "admin.json", {})
        password = PASSWORD.read_text(encoding="utf-8").rstrip("\n") if PASSWORD.is_file() else ""
        m = re.fullmatch(r"pbkdf2:(\w+):(\d+)\$([^$]+)\$([0-9a-f]+)", admin.get("password_hash", ""))
        if not (password and m and hashlib.pbkdf2_hmac(m[1], password.encode(), m[3].encode(), int(m[2])).hex() == m[4]):
            return None
        return admin["username"], password

    # ---- 面板 ----
    def _ask(self, path, form=None, timeout=10):
        data = None if form is None else urllib.parse.urlencode(form).encode()
        with self.web.open(urllib.request.Request(PANEL + path, data=data, headers={"Accept": "application/json"}), timeout=timeout) as r:
            return json.loads(r.read() or b"null")

    def up(self):
        """面板开着没有。"""
        self.web = self.web or urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()), Stay())
        try:
            self._ask("/api/check_auth", timeout=5)
            return True
        except (OSError, ValueError):
            return False

    def login(self):
        user, word = self.login_word() or ("", "")
        try:
            if word:
                self.web.open(PANEL + "/", data=urllib.parse.urlencode({"username": user, "password": word}).encode(), timeout=15).close()
        except urllib.error.HTTPError as ex:
            ex.close()
            if ex.code == 302:
                return True
        except OSError:
            pass
        return False

    def status(self):
        """{"bot_state": stopped / starting / running / stopping, "callback_is_die", "beat": 主循环几秒没转, "stopped_by": 谁停的}，问不到是空的。"""
        try:
            return self._ask("/get_status")["data"]
        except (OSError, ValueError, KeyError, TypeError):
            return {}

    def logs(self, after=0):
        """编号比 after 大的日志，每条 {id, level, message}。after 是 0 就给最近 50 条。"""
        try:
            return self._ask(f"/get_logs?after_id={after}")["logs"]
        except (OSError, ValueError, KeyError, TypeError):
            return []

    def helper(self):
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(HELPER, timeout=5) as r:
                return r.status == 200
        except OSError:
            return False

    def asking(self):
        """派出去的活有没有停着等人点头的，有就返回一句话：只看本群任务账里的。问不成当没有，别让小助手的毛病挡着上线。"""
        try:
            brain = read_json(self.root / CONF / "agent.json", {})["brain"]
            path = subprocess.run(["/usr/bin/wslpath", "-u", brain["key_file"]], capture_output=True, text=True, timeout=10).stdout.strip()
            ask = urllib.request.Request(brain["url"].rstrip("/") + "/asks", headers={"Authorization": "Bearer " + Path(path).read_text(encoding="utf-8").strip()})
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(ask, timeout=10) as r:
                jobs = read_json(self.root / CONF / "agent_tasks.json", [])
                pending = {j["id"]: j["giver"] for j in jobs if j.get("state") == "在干" and j.get("by")
                           and (j.get("room") or "").endswith("@chatroom") and (j.get("giver") or {}).get("who") == "群里的人"}
                if any(q.get("job") in pending and pending[q["job"]] == q.get("by") for q in json.loads(r.read())["items"]):
                    return "群里有件活停着等派活的人点头"
            return ""
        except Exception as ex:
            say(f"没看成有没有等点头的：{type(ex).__name__}")
            return ""

    # ---- 真动手的 ----
    def show(self):
        """把收进托盘的微信主窗口叫出来。"""
        if disabled():
            raise Failed(STOPPED)
        self._ps("$null = [Diagnostics.Process]::Start('weixin://'); Start-Sleep 3")

    def begin(self):
        if disabled():
            raise Failed(STOPPED)
        try:
            self._ask("/start_bot", {}, 30)
        except (OSError, ValueError):
            pass                    # 没起来，自检看得出来

    def stop(self, seconds):
        """先好好停，再关掉面板那个进程。返回停干净没有。"""
        if disabled():
            raise Failed(STOPPED)
        end = self.now() + seconds
        if self.up() and self.login():
            try:
                self._ask("/stop_bot", {"by": "上线脚本"}, 25)
            except (OSError, ValueError):
                pass                # 没停利索也接着关进程
        mine = MINE % self.root.name
        while True:
            left = self._ps(f"@({mine} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}); Start-Sleep 1; @({mine}).Count")
            if left == "0" and not self.up():
                self.web = None
                return True
            if self.now() > end:
                return False
            self.sleep(1)

    def _proxy(self):
        """备用的 GPT 接口要走代理才通。系统代理关着、代理本身又通的时候，只给机器人这个进程带上。返回要带的，空的就是不用带。"""
        on, _, server = self._ps(PROXY).partition(" ")
        server = re.search(r"https=([\w.-]+:\d+)", server) or re.fullmatch(r"([\w.-]+:\d+)", server.strip())
        if on == "1" or not server:
            return ""
        url = read_json(self.root / CONF / "config.json", {})["api_configs"][0]["url"]
        try:
            urllib.request.build_opener(urllib.request.ProxyHandler({"https": f"http://{server[1]}"})).open(url, timeout=8).close()
        except urllib.error.HTTPError:
            pass                    # 有回音就是通
        except OSError:
            return ""
        return f"http://{server[1]}"

    def start(self):
        if disabled():
            raise Failed(STOPPED)
        try:
            proxy = self._proxy()
        except Exception as ex:
            say(f"代理没看成，不带：{type(ex).__name__}")
            proxy = ""
        env = {**os.environ, "WSLENV": "HTTPS_PROXY" if proxy else "", **({"HTTPS_PROXY": proxy} if proxy else {})}
        say("起面板" + ("，备用接口单独走代理" if proxy else ""))
        script = subprocess.run(["/usr/bin/wslpath", "-w", self.root / "start_panel.ps1"], capture_output=True, text=True, timeout=10).stdout.strip()
        # 面板起来了这个壳子常常不退出，20 秒后掐掉它，不影响面板
        self._run([SYS32 / "WindowsPowerShell/v1.0/powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script], "/mnt/c", 20, env)


# ---- 手上还有没有没弄完的 ----
def unfinished(entries, files={}):
    """从日志里看哪些群还欠着：叫了小黑还没答的、答完没发出去的、在画的；派活的结果说完了、文件还没发完的。files：{哪件活: 跟着几个文件}。"""
    owe = {}
    for m in (e["message"] for e in entries):
        if got := re.match(r"群组 (.+?) 消息：", m):
            owe[got[1], "答"] = 1
        elif got := re.match(r"小黑在「(.+?)」(答完|替) ?.*?(：(.*))?$", m, re.S):
            owe.pop((got[1], "答"), None)
            if re.search(r"send_picture|send_voice|用说的", got[4] or ""):
                owe[got[1], "做"] = owe.get((got[1], "做"), 0) + 1
            else:
                owe[got[1], "发"] = 1
        elif got := re.match(r"「(.+?)」：(图|语音)发出去 \d+ 样", m):
            owe[got[1], "做"] = max(owe.get((got[1], "做"), 0) - 1, 0)
        elif got := re.search(r"属性：self 窗口：(.+?) 发送人：", m):
            owe.pop((got[1], "发"), None)
            owe.pop((got[1], "答"), None)
        elif got := re.match(r"派活 (\w+)：.+?，结果发到「.+?」，(\d+) 段发出去 \2 段$", m):
            owe[got[1], "文件"] = files.get(got[1], 0)
        elif got := re.match(r"派活 (\w+)：文件", m):
            owe[got[1], "文件"] = max(owe.get((got[1], "文件"), 0) - 1, 0)
    return {k for k, n in owe.items() if n}


WAKING = "机器人刚才停了，正在拉起来，过几分钟再上。"


class Live:
    def __init__(self, root=HERE, machine=None):
        self.root, self.m = Path(root), machine or Machine(Path(root))
        self.todo, self.record, self.keep = self.root / "待上线.json", self.root / "上线记录", self.root / "_备份"
        self.pointer, self.lock = self.keep / "好的那版.json", self.record / "正在上.lock"
        self.aside = self.keep / "挪开的.json"      # 拉起来的时候挪开了改到一半的代码才有，放回去就删
        self.until = self.m.now() + WHOLE

    # ---- 有哪些文件、是哪一版 ----
    def code(self):
        """机器人的代码，按“项目里的路径”排好。"""
        out = [n for n in STARTERS if (self.root / n).is_file()]
        for top, want in ((BOT, lambda d, n: n.endswith(".py") or d.split("/")[1:2] == ["templates"]), (LIB, lambda d, n: True)):
            for here, dirs, names in os.walk(self.root / top):
                dirs[:] = sorted(d for d in dirs if d not in SKIP)
                folder = Path(here).relative_to(self.root).as_posix()
                out += [f"{folder}/{n}" for n in names if want(folder, n) and not n.endswith((".pyc", ".tmp"))]
        return sorted(out)

    def configs(self):
        conf = self.root / CONF
        return sorted(p.relative_to(self.root).as_posix() for p in (conf / "agent.json", conf / "config.json", *(conf / "prompt").glob("*.md")) if p.is_file())

    def hashes(self, files):
        return {f: sha(self.root / f) for f in files}

    def items(self):
        got = read_json(self.todo, [])
        if not isinstance(got, list) or not all(isinstance(i, dict) and i.get("id") and i.get("what") for i in got):
            raise ValueError("待上线那份清单写坏了")
        return got

    def scripts(self):
        """要跑的改配置脚本，按清单的先后，同一个只跑一遍。"""
        names = [i["config"] for i in self.items() if i.get("config")]
        if bad := [n for n in names if "/" in n or "\\" in n or not (self.root / n).is_file()]:
            raise ValueError(f"清单里写的改配置脚本找不到，{len(bad)} 个")
        return list(dict.fromkeys(names))

    def what(self):
        lines = [tidy(w)[:LONG] for i in self.items() for w in ([i["what"]] if isinstance(i["what"], str) else i["what"])]
        return lines if len(lines) <= WHAT else [*lines[:WHAT - 1], f"还有 {len(lines) - WHAT + 1} 条小改动"]

    def tools(self):
        """不是机器人的代码，可也定着这次怎么上。"""
        return [n for n in (Path(__file__).name, "test_golive.py", self.todo.name, *self.scripts()) if (self.root / n).is_file()]

    def version(self):
        files = self.hashes([*self.code(), *self.configs(), *self.tools()])
        return "v" + hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()[:20]

    # ---- 好的那版 ----
    def snapshot(self, name):
        """现在的代码和配置原样存一份，存完逐个核对。返回目录。"""
        folder = self.keep / name
        n = 2
        while folder.exists():
            folder, n = self.keep / f"{name}-{n}", n + 1
        files = self.hashes([*self.code(), *self.configs()])
        for f in files:
            to = folder / "文件" / f
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.root / f, to)
            if sha(to) != files[f]:
                raise Failed("备份的跟原来的对不上")
        write_json(folder / "清单.json", {"at": f"{datetime.now():%Y-%m-%d %H:%M}", "files": files})
        return folder

    def good(self):
        """上一次好的那版：(目录, 清单, 指针)。没有、少了、坏了都是 None。"""
        p = read_json(self.pointer, {})
        folder = self.keep / str(p.get("dir") or "没有")
        sheet = read_json(folder / "清单.json", None)
        if not sheet or any(not (folder / "文件" / f).is_file() or sha(folder / "文件" / f) != h for f, h in sheet["files"].items()):
            return None
        return folder, sheet, p

    def restore(self, folder, sheet, spare, configs=True):
        """退回到那一份，逐个核对。新版多出来的文件挪进 spare，不删。configs=False：只退代码，配置不动。"""
        want = sheet["files"] if configs else code_only(sheet["files"])
        have = lambda: [*self.code(), *(self.configs() if configs else ())]
        for f, h in want.items():
            if not (self.root / f).is_file() or sha(self.root / f) != h:
                put(folder / "文件" / f, self.root / f)
        for f in set(have()) - set(want):
            to = spare / "文件" / f
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(self.root / f, to)
        if self.hashes(have()) != want:
            raise Failed("退回去的文件跟好的那版对不上")

    def give_back(self):
        """拉起来的时候挪开的、改到一半的代码，原样放回去。没挪过就什么都不做。这几分钟里又有人改过的，另存一份。返回要交代的话。"""
        if not (note := read_json(self.aside, None)):
            return ""
        spare = self.keep / note["dir"]
        half, good = (code_only(read_json(self.keep / note[k] / "清单.json", {})["files"]) for k in ("dir", "good"))
        late = 0
        for f in sorted(f for f in {*half, *good} if half.get(f) != good.get(f)):
            to = self.root / f
            now = sha(to) if to.is_file() else None
            if now and now not in (half.get(f), good.get(f)):
                put(to, spare / "又改的" / f)
                late += 1
            if f in half:
                put(spare / "文件" / f, to)
            else:
                to.unlink(missing_ok=True)      # 人家删掉的，这会儿盘上是好的那版带回来的
        self.aside.unlink()
        return f"盘上改到一半的代码没带起来，已经原样放回去了{f'，其中 {late} 个文件这几分钟里又有人改过，另存在备份里' if late else ''}。"

    # ---- 看 ----
    def blocks(self):
        """不能上的原因，一条一句，空的就是能上。不含测试。"""
        if disabled():
            return [STOPPED]
        why, items, good = [], self.items(), self.good()
        with ThreadPoolExecutor(4) as pool:
            screen, word, asking = pool.submit(self.m.screen), pool.submit(self.m.login_word), pool.submit(self.m.asking)
            tries = [pool.submit(self.m.config, s, False) for s in self.scripts()]
            now = {**self.hashes(self.code()), **self.hashes(self.configs())}
        if not GROUP_FILES <= now.keys():
            why.append("缺少只群版的启动保护或共用模块，不能上")
        if self.aside.exists():
            why.append("上回拉起来断在半路，改到一半的代码还没放回去，得先在 Windows 电脑上看一眼")
        if not good:
            why.append("没存着能退回去的旧版，上坏了没得退")
        elif not items:
            why.append("没有要上的东西" if now == good[1]["files"] else "代码跟在跑的不一样，可是清单里没写这次上什么，补上再来")
        elif good[2].get("failed") and all(now.get(f) == h for f, h in code_only(good[1]["files"]).items()):      # 只看代码：退回后单改配置不算修好
            why.append("上回没上成，已经退回旧版了。新版收在备份里，等我修好放回来再上")
        touched = max((self.root / f).stat().st_mtime for f in [*self.code(), *(t for t in self.tools() if t != self.todo.name)])
        if (ago := self.m.now() - touched) < CALM:
            why.append(f"{max(int(ago // 60), 0)} 分钟前还有人在改代码，要停手满 {CALM // 60} 分钟才能上")
        try:
            s = screen.result()
            if s["locked"]:
                why.append("电脑锁着屏，微信点不动，得先解锁")
            elif s["login"] is False:
                why.append("电脑上的微信没登录")
            elif s["login"] is None and not (self.m.up() and self.m.login() and self.m.status().get("bot_state") == "running"):
                why.append("看不到微信的窗口，不知道登没登录")
        except Exception as ex:
            say(f"屏幕没看成：{type(ex).__name__} {ex}")
            why.append("看不了电脑锁没锁屏、微信登没登录")
        if not word.result():
            why.append("面板的密码对不上，停了就登不回去")
        if self.m.free() < SPACE:
            why.append("硬盘快满了，不够备份")
        if bad := [t for t in tries if not t.result()[0]]:
            say("改配置试跑：" + bad[0].result()[1][-500:])
            why.append("改配置那一步试跑没过")
        if not tries and (bad := self.m.rights()):      # 要改配置的，改完再看，见 _go
            why.append(f"{'、'.join(bad)}的权限读不出来")
        if asking.result():         # 停着的那半分钟里正好回的话会丢
            why.append(f"{asking.result()}，等回完再上")
        return why

    def test(self):
        """跑一遍测试，没过的返回一句话。输出存在 上线记录/测试输出.txt。"""
        start, got = self.m.now(), self.m.tests(min(TESTS, self.until - self.m.now()))
        bad = [name for name, ok, _ in got if not ok]
        self.record.mkdir(exist_ok=True)
        (self.record / "测试输出.txt").write_text("\n\n".join(f"== {name} {'过' if ok else '没过'}\n{out}" for name, ok, out in got), encoding="utf-8")
        say(f"测试 {len(got)} 份，没过 {len(bad)} 份，{self.m.now() - start:.0f} 秒" + (f"：{'、'.join(bad)}" if bad else ""))
        return "" if got and not bad else f"测试没全过，{len(got)} 份里 {len(bad)} 份有毛病，先修好" if got else "一份测试都没找到"

    def look(self):
        if disabled():
            return {"ok": False, "why": STOPPED}
        if doing := self.busy():
            return {"ok": False, "why": WAKING if doing.get("waking") else "已经在上了，等结果。"}
        version = self.version()
        why = self.blocks()
        if not why and (bad := self.test()):
            why = [bad]
        if not why and self.version() != version:
            why = ["看的这会儿又有人改了，再看一遍"]
        return {"ok": False, "why": "；".join(why) + "。"} if why else {"ok": True, "what": self.what(), "version": version}

    # ---- 一次只能一个 ----
    def busy(self):
        """有没有正在上的。有就返回它记的 {"pid", "result"}。"""
        if not self.lock.exists():
            return None
        with open(self.lock) as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return None
            except BlockingIOError:
                try:
                    return json.loads(f.read() or "{}") or {"pid": 0}
                except ValueError:
                    return {"pid": 0}

    def hold(self, lock, **note):
        """占上那把锁，记下是谁。占不上返回 False。"""
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        lock.truncate(0)
        lock.write(json.dumps({"pid": os.getpid(), **note}))
        lock.flush()
        return True

    # ---- 死了自己拉起来 ----
    def alive(self):
        """(机器人真在跑没有, 面板说的状态)。"""
        try:
            now = self.m.status() if self.m.up() and self.m.login() else {}
        except Exception as ex:
            say(f"面板没问成：{type(ex).__name__} {ex}")
            now = {}
        return now.get("bot_state") == "running" and not now.get("callback_is_die") and (now.get("beat") or 0) < HANG, now

    def screen(self):
        try:
            return self.m.screen()
        except Exception as ex:
            say(f"屏幕没看成：{type(ex).__name__} {ex}")
            return {"login": None, "locked": False}

    def window(self):
        """微信主窗口收进托盘，机器人就接不上，先叫出来。返回叫完以后的样子。没叫成也接着走，自检看得出来。"""
        if disabled():
            raise Failed(STOPPED)
        s = self.screen()
        if s["login"] is None and not s["locked"]:
            try:
                say("看不到微信的窗口，叫它出来")
                self.m.show()
            except Exception as ex:
                say(f"没叫成：{type(ex).__name__} {ex}")
            s = self.screen()
        return s

    def glance(self):
        """--查"""
        if disabled():
            return {"disabled": True, "login": None, "locked": None, "up": False}
        with ThreadPoolExecutor(2) as pool:
            screen, alive = pool.submit(self.screen), pool.submit(self.alive)
            return {k: screen.result()[k] for k in ("login", "locked")} | {"up": alive.result()[0]}

    def wake(self):
        """--拉起。返回 {"ok", "did", "say"}。"""
        if disabled():
            return {"ok": True, "did": False, "say": STOPPED}
        self.record.mkdir(exist_ok=True)
        with open(self.lock, "a+") as lock:
            if not self.hold(lock, waking=True):
                return {"ok": True, "did": False, "say": "已经在拉了，没再动。" if (self.busy() or {}).get("waking") else "正在上线，没动。"}
            try:
                ok, did, text = self._wake()
            except BaseException as ex:
                say(traceback.format_exc())
                ok, did, text = False, False, f"没拉起来：半路出错（{type(ex).__name__}），要人去 Windows 上看。"
            return {"ok": ok, "did": did, "say": text}

    def _wake(self):
        if disabled():
            return True, False, STOPPED
        self.until = self.m.now() + WAKE
        good = self.good()
        if good and not GROUP_FILES <= good[1]["files"].keys():
            return False, False, NOT_GROUP
        self.give_back()                    # 上回断在半路的
        up, now = self.alive()
        for n in range(10):                 # 正在启动、正在停的等它一会儿；一次没问到的再问两回，别冤枉它
            if up or now.get("bot_state") in ("stopped", "running") or not now and n >= 2:
                break
            self.m.sleep(2)
            up, now = self.alive()
        if not up and now.get("bot_state") in ("stopped", "stopping") and (by := now.get("stopped_by")) and by != "上线脚本":
            return True, False, "是你在面板上点的停止，没动。" if by == "面板停止" else f"是{by}的，没动。"
        if disabled():
            return True, False, STOPPED
        s = self.screen() if up else self.window()
        if s["login"] is False:
            return False, False, "微信掉登录了，要扫码。"
        if s["locked"]:
            return False, False, "电脑锁着屏，微信点不动，得先解锁。"
        if up:
            return True, False, "好好在跑，没动。"
        if not good:
            return False, False, "机器人停了，可是没存着好的那版，不敢起，要人去看。"
        if not self.m.login_word():
            return False, False, "机器人停了，可是面板的密码对不上，起了也登不进去，要人去看。"
        folder, sheet, _ = good
        if disabled():
            return True, False, STOPPED
        half, on, why = self.hashes(self.code()) != code_only(sheet["files"]), "", ""
        try:
            if half:                        # 有人改到一半：先存一份、记一笔，再换成好的那版
                spare = self.snapshot(f"{datetime.now():%Y%m%d-%H%M%S}-拉起之前")
                write_json(self.aside, {"dir": spare.name, "good": folder.name})
            say("真停了，拉起来")
            if not self.m.stop(40):
                raise Failed("旧进程关不掉")
            if half:
                self.restore(folder, sheet, spare, configs=False)
            on = self.start(0, sheet["files"])
        except Exception as ex:
            if not isinstance(ex, Failed):
                say(traceback.format_exc())
            why = str(ex) if isinstance(ex, Failed) else f"半路出错（{type(ex).__name__}）"
        finally:
            note = self.give_back()
        return (False, False, f"机器人停了，没拉起来：{why}，要人去 Windows 上看。{note}") if why else (True, True, f"机器人刚才停了，已经拉起来，{on}。{note}")

    # ---- 上 ----
    def go(self, version, result):
        """上完把结果写进 result，哪一步出错都写。返回 {"ok", "say"}。"""
        result = Path(result).resolve()
        if disabled():
            got = {"ok": False, "say": STOPPED}
            if result != PERSONAL_STOP.resolve():
                write_json(result, got)
            return got
        self.record.mkdir(exist_ok=True)
        with open(self.lock, "a+") as lock:
            if not self.hold(lock, result=str(result)):
                doing = self.busy() or {}
                got = {"ok": False, "say": WAKING if doing.get("waking") else "已经在上了，等那一次的结果。"}
                if doing.get("result") != str(result):      # 同一个文件的话别写，那是头一个的
                    write_json(result, got)
                return got
            result.unlink(missing_ok=True)      # 上一次的结果别留着，免得当成这一次的
            try:
                ok, text = self._go(version)
            except BaseException as ex:
                say(traceback.format_exc())
                ok, text = False, f"没上成，动手之前就出错了（{type(ex).__name__}），机器人没动。"
            got = {"ok": ok, "say": text}
            write_json(result, got)
            say(text)
            return got

    def _go(self, version):
        if disabled():
            return False, STOPPED
        if self.version() != version:
            return False, "看过以后又改了，再看一遍。机器人没动，还在跑。"
        if why := [w for w in self.blocks() if "还有人在改代码" not in w]:      # 版本一样就是没人改过
            return False, "没上：" + "；".join(why) + "。机器人没动。"
        if read_json(self.record / "看过.json", {}).get("version") != version and (bad := self.test()):
            return False, f"没上：{bad}。机器人没动。"
        if disabled():
            return False, STOPPED
        folder, sheet, _ = self.good()
        stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
        before = self.snapshot(f"{stamp}-上之前")
        self.idle()
        if self.version() != version:
            return False, "正要停的时候又有人改了代码，没上，再看一遍。机器人没动，还在跑。"
        if disabled():
            return False, STOPPED
        done, scripts, reason = self.items(), self.scripts(), ""      # 这会儿就定下来：上的这几分钟里可能又有人往清单里加
        try:
            say("停机器人")
            if not self.m.stop(40):
                return False, self.stuck() if GROUP_FILES <= sheet["files"].keys() else NOT_GROUP
            for script in scripts:
                say("改配置")
                ok, out = self.m.config(script, True)
                say(out)
                if not ok:
                    raise Failed("改配置那一步出错了")
            if bad := self.m.rights():
                raise Failed(f"{'、'.join(bad)}的权限读不出来")
            fresh = self.snapshot(f"{stamp}-这次的")
            files = read_json(fresh / "清单.json", {})["files"]
            if code_only(files) != code_only(read_json(before / "清单.json", {})["files"]):
                raise Failed("正上着又有人改了代码")
            on = self.start(BACK, files)
        except Failed as ex:
            reason = str(ex)
        except Exception as ex:
            say(traceback.format_exc())
            reason = f"半路出错（{type(ex).__name__}）"
        if reason:
            return False, self.back(reason, folder, sheet, before)
        try:                        # 已经在好好跑着了，下面记账出错也不退
            write_json(self.pointer, {"dir": fresh.name, "at": f"{datetime.now():%Y-%m-%d %H:%M}"})
            write_json(self.record / f"{stamp}.json", {"at": f"{datetime.now():%Y-%m-%d %H:%M}", "version": version, "items": done, "good": fresh.name})
            left = [i for i in self.items() if i["id"] not in {d["id"] for d in done}]
            write_json(self.todo, left)
        except Exception as ex:
            say(traceback.format_exc())
            return True, f"上好了，新版在跑，{on}。只是记账没记成（{type(ex).__name__}），得在 Windows 电脑上看一眼。"
        return True, f"上好了，新版在跑，{on}。"

    def stuck(self):
        """旧版的进程关不掉：代码、配置都还没动，让它接着跑。"""
        if disabled():
            return STOPPED
        say("旧版停不下来，让它接着跑")
        try:
            if self.m.up() and self.m.login():
                last = max((e["id"] for e in self.m.logs()), default=1)
                self.m.begin()
                return f"没上成：旧版停不下来，就让它接着跑了，什么都没改，{self.check(self.m.now() + CHECK, last)}。"
        except Exception as ex:             # 出什么错都别往外抛：那样会当成要退回，去动本来没动过的文件
            say(f"{type(ex).__name__} {ex}")
        return "没上成：旧版停不下来，又没能让它接着跑，什么都没改。机器人现在用不了，要人去 Windows 上看。"

    def back(self, reason, folder, sheet, before):
        """退回好的那版，再起、再自检。返回给用户的话。"""
        if disabled():
            return "个人微信已停用，没再启动旧版。请核对上线前的备份。"
        say(f"没成：{reason}。退回去")
        try:
            stopped = self.m.stop(40)
            if not GROUP_FILES <= sheet["files"].keys():
                return f"没上成：{reason}。{NOT_GROUP}新版已备份。" if stopped else f"没上成：{reason}。面板未停干净，需人工核对。"
            self.restore(folder, sheet, before)
            was = read_json(before / "清单.json", {})["files"]
            changed = [f for f in (f"{CONF}/agent.json", f"{CONF}/config.json") if was.get(f) != sheet["files"].get(f)]      # 上线之前就跟好的那版不一样的
            write_json(self.pointer, {**read_json(self.pointer, {}), "failed": before.name})
            if not stopped:
                raise Failed("旧进程关不掉")
            on = self.start(0, sheet["files"])
        except Exception as ex:
            if not isinstance(ex, Failed):
                say(traceback.format_exc())
            why = str(ex) if isinstance(ex, Failed) else type(ex).__name__
            return f"没上成：{reason}。退回旧版也没起来：{why}。机器人现在用不了，要人去 Windows 上看。"
        return (f"没上成：{reason}。已经退回上一次好的那版，现在能用，{on}。新版收在备份里，等我修。"
                + ("配置也退到了那时候，后来单独改过的几处要再改一遍，原样也在备份里。" if changed else ""))

    def telling(self, entries):
        """派活的结果是不是正在往外说：文件还差几个的，或者刚动过账、刚发过一个的。"""
        book = self.root / CONF / "agent_tasks.json"
        files = {j["id"]: min(len(set(re.findall(r"(?m)^[ \t>*\-]*发文件[:：].+", j.get("result") or ""))), 5) for j in read_json(book, []) if isinstance(j, dict)}
        edge = f"{datetime.fromtimestamp(self.m.now() - TAIL):%Y-%m-%d %H:%M:%S}"
        return bool(unfinished(entries, files)) or book.exists() and self.m.now() - book.stat().st_mtime < TAIL or any(e.get("time", "9") > edge and re.match(r"派活 \w+：文件", e["message"]) for e in entries)

    def idle(self, wechat=False):
        """等群里手上的话、图弄完再停。官方的私聊不受这里的启停影响。"""
        if disabled():
            return
        start = self.m.now()
        if not (self.m.up() and self.m.login() and self.m.status().get("bot_state") == "running"):
            return say("机器人本来就没在跑，不用等")
        seen = self.m.logs()
        while not disabled() and self.m.now() - start < IDLE:
            new = self.m.logs(max((e["id"] for e in seen), default=0) or 1)
            have = {e["id"] for e in seen}
            seen += [e for e in new if e["id"] not in have]
            since = f"{datetime.fromtimestamp(self.m.now() - LATELY):%Y-%m-%d %H:%M:%S}"      # 再早的还欠着，就是当时没弄成，不等了
            if not self.telling([e for e in seen if e.get("time", "9") > since]):
                break
            self.m.sleep(2)
        say(f"等手上的弄完，等了 {self.m.now() - start:.0f} 秒")
        self.m.sleep(2)

    # ---- 起来、自检 ----
    def expected(self):
        """只验配置了编号的群。私聊、面板白名单和文件传输助手一律不接。"""
        a, c = (read_json(self.root / CONF / n, {}) for n in ("agent.json", "config.json"))
        return [r["name"] for room, r in (a.get("rooms") or {}).items() if c.get("group_switch") and room.endswith("@chatroom")]

    def start(self, spare, files):
        """起面板、登录、点启动、自检。成了返回接上了谁，没成抛 Failed。spare：至少给后面留多少秒。files：起的时候该是哪些文件。"""
        end = lambda most: self.m.now() + max(min(most, self.until - spare - self.m.now()), 20)
        if disabled():
            raise Failed(STOPPED)
        if not GROUP_FILES <= files.keys():
            raise Failed(NOT_GROUP)
        self.m.start()
        stop = end(UP)
        while not self.m.up():
            if disabled():
                raise Failed(STOPPED)
            if self.m.now() > stop:
                raise Failed("面板没起来")
            self.m.sleep(1)
        if self.hashes(self.code()) != code_only(files):      # 起的这几秒里有人改了代码，跑的说不准是哪版
            raise Failed("正上着又有人改了代码")
        if not self.m.login():
            raise Failed("面板登不进去")
        self.window()
        say("点启动，等它接上微信")
        if disabled():
            raise Failed(STOPPED)
        self.m.begin()
        return self.check(end(CHECK))

    def check(self, stop, last=1):
        """等到该接的都接上。last：这条以前的日志不看。"""
        want, seen, ready = self.expected(), [], None
        while True:
            if disabled():
                raise Failed(STOPPED)
            have = {e["id"] for e in seen}
            seen += [e for e in self.m.logs(max(have, default=last)) if e["id"] not in have and e["id"] > last]
            text = [e["message"] for e in seen]
            state, now = self.m.status(), self.m.now()
            if any(BROKEN in t for t in text):
                raise Failed("接不上微信")
            if ready is None and any(READY in t for t in text):
                ready = now
            if ready is not None and now - ready >= SETTLE or now > stop:
                break
            if ready is None and state.get("bot_state") == "stopped" and any("启动命令已接收" in t for t in text):
                raise Failed("启动以后自己停了")
            self.m.sleep(2)
        if ready is None:
            raise Failed(f"{CHECK // 60} 分钟还没接好")
        allowed = {f"添加{label} {g} 监听完成" for g in want for label in ("群组", "初始化重试")}
        if any(t.startswith("添加") and t.endswith(" 监听完成") and t not in allowed for t in text):
            raise Failed("发现群以外的监听")
        on = [name for name in want if any(t == f"添加群组 {name} 监听完成" for t in text)
              and not any("初始化监听重试失败" in t and repr(name) in t for t in text)]
        if lost := [name for name in want if name not in on]:
            raise Failed("少接了" + "、".join(lost))
        if errors := [e["message"] for e in seen if e.get("level") == "ERROR"]:
            raise Failed(f"日志里有 {len(errors)} 条报错：{tidy(errors[0])[:60]}")
        if state.get("bot_state") != "running" or state.get("callback_is_die"):
            raise Failed("接上以后又停了")
        while not self.m.helper():              # 小助手可能正好在重启，多等会儿
            if self.m.now() > stop:
                raise Failed("小助手连不上")
            self.m.sleep(2)
        return f"{len(on)} 个群接上了：" + "、".join(on) if on else "没有启用群"


def main(argv=None):
    ap = argparse.ArgumentParser(description="群面板归档：不操作真实机器人", allow_abbrev=False)
    ap.add_argument("--查", action="store_true", help="只显示本归档已禁用，不查询现网")
    a = vars(ap.parse_args(argv))
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    # 独立的归档目录不能定位生产标记或操作在用的面板。
    if a["查"]:
        print(json.dumps({"disabled": True, "up": False}))
        return 0
    ap.error("归档副本不执行面板发布或拉起。")


if __name__ == "__main__":
    sys.exit(main())
