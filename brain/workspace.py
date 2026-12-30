"""电脑上的事，拿给大脑之前先在这里收拾：哪个目录是哪个项目、去掉不该带出去的东西、从对话文件里摘出“交代了什么、结论是什么”。

只有电脑助手用。原始对话、没登记的项目的内容，都不离开这台电脑。
"""
import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

from agents import TAILS
from store import one_line, write_atomic

# 不是人打的字：后台任务跑完、别的会话来消息时，Claude Code 自己开的一轮
MACHINE = re.compile(r"^\s*(\[[^\]]{1,80}\]\s*)?<(wake|relay|system-reminder|system-note|task-notification|cross-session-message|agent-message)[\s>]")

GONE = "（已隐去）"
SECRET = [(re.compile(p, re.I), r) for p, r in (
    (r"\ue200[^\ue201]*\ue201", ""),   # 不是密钥：GPT 搜过网，话里会夹着给程序看的引用记号
    (r"-----BEGIN [^-]+-----.*?(-----END [^-]+-----|$)", GONE),
    (r"(\w+://)[^\s/@:]+:[^\s/@]+@", r"\1" + GONE + "@"),
    (r"\b((?:sk|pk|rk|ghp|gho)[-_]|github_pat|glpat|xox[a-z]|AKIA|LTAI|AIza|eyJ)[-_A-Za-z0-9.]{4,}", GONE),   # 前五种真钥匙都带横线，不带的是 skills、skip… 这种普通词
    (r"\bBearer\s+\S+", "Bearer " + GONE),
    (r"((?:密码|口令|验证码|密钥|私钥|秘钥|passw(?:or)?d|passwd|pwd|secret|token|api[-_ ]?key|access[-_ ]?key)[\"'`*]*\s*(?:是|为|改成|[:：=])\s*[\"'`*]*)[^\s，。；,;、\"'`*）)]+", r"\1" + GONE),
    (r"((?:密码|口令|验证码|密钥|私钥|passw(?:or)?d)[^。；;\n]{0,12}?)(?<![\w-])(?=[^\s，。、]*\d)[\w!@#$%^&*.+=-]{4,}", r"\1" + GONE),   # “密码就是默认的 123456”
    (r"((?:密码|口令|验证码|密钥|私钥|秘钥)\s*)(?=[\x21-\x7e]*[\d@#$%^&*!])[A-Za-z0-9][\x21-\x7e]{3,}", r"\1" + GONE),   # “密码ab12@cd”，中间什么都没有
    (r"(?<![\w./:@-])((?:root|admin|administrator|ubuntu)(?:[ \t]+|[ \t]*[/／][ \t]*))(?=[!-~]*\d)(?=[!-~]*[A-Z])(?=[!-~]*[a-z])[^\s\"'`，。；、）)]{8,}", r"\1" + GONE),   # “root Abc123..”，用户名后面直接跟着口令
    (r"(day\.app/)\w+", r"\1" + GONE),   # 推手机的那把钥匙
    (r"(?<![\d.])(?!127\.0\.0\.1|0\.0\.0\.0)\d{1,3}(\.\d{1,3}){3}(?![\d.])", GONE),   # 服务器地址
    (r"(?<![\d.])\d(?:[ -]?\d){12,18}[\dXx]?(?![\d.])", GONE),   # 卡号、身份证
    (r"(?<![\w/])(?=[\w-]*\d)(?=[\w-]*[A-Za-z])[A-Za-z0-9_-]{24,}(?![\w/])", GONE),   # 又长又乱的一串，多半是钥匙
    (r"((?:keys?|secret|token|密钥|私钥|(?<![a-z])(?:pw|pass))(?![a-z_])[^\w\n\[\]]{1,6})(?=[^\s，。；、）)`]*\d)(?=[^\s，。；、）)`]*[a-z])[\w!@#$%^&*.+=/-]{6,}", r"\1" + GONE),   # “key `ab12cd”“S2A_PW=…”，中间没有“是”
)]
COLUMN = re.compile(r"密码|口令|密钥|私钥|passw|pwd|secret|token|\bkey\b", re.I)
WORDS = re.compile(r"(?<![\w/.-])[A-Za-z0-9]{10,23}(?![\w/])")
HER = re.compile("乙号|示例别称乙|示例全名乙|secondary", re.I)


def hers(path):
    """乙号的文件夹和下面各个项目，项目名里不一定有她的名字。"""
    return Path(path).expanduser().resolve().is_relative_to((Path.home() / "projects/乙号").resolve())


def without_her(text):
    """沾乙号的整行拿掉。"""
    return "".join(line for line in text.splitlines(True) if not HER.search(line))


def columns(text):
    """表格里标着“密码”“密钥”的那几列，整格去掉：格子里只有值，前面没有“密码”两个字可认。"""
    out, bad = [], None
    for line in text.split("\n"):
        if not line.lstrip().startswith("|"):
            bad = None
        else:
            cells = line.split("|")
            if bad is None:  # 表头
                bad = [i for i, c in enumerate(cells) if COLUMN.search(c)]
            else:
                for i in bad:
                    if i < len(cells) and re.search(r"\w", cells[i]):
                        cells[i] = f" {GONE} "
                line = "|".join(cells)
        out.append(line)
    return "\n".join(out)


def jumble(m):
    """大小写和数字来回跳的一串，是随机生成的密码；单词拼起来的名字跳得少。"""
    w = m[0]
    kinds = ["d" if c.isdigit() else "u" if c.isupper() else "l" for c in w]
    return GONE if len(set(kinds)) == 3 and sum(a != b for a, b in zip(kinds, kinds[1:])) >= 0.4 * len(w) else w


def scrub(text):
    text = columns(text)
    for p, r in SECRET:
        text = p.sub(r, text)
    return WORDS.sub(jumble, text)


def short(text, most):
    """太长的截掉，截了就写明白，别让看的人以为全在这儿。"""
    return text if len(text) <= most else f"{text[:most]}\n（太长，后面还有 {len(text) - most} 字没带过来）"


def plain(text):
    """去掉代码块、表格线这些念不出来的，只留话。"""
    text = re.sub(r"```.*?(```|$)", " ", text, flags=re.S)
    text = re.sub(r"^\s*\|?[\s:|-]+\|[\s:|-]*$", " ", text, flags=re.M)
    text = re.sub(r"^\s*\|(.*)\|\s*$", lambda m: "，".join(c.strip() for c in m[1].split("|") if c.strip()) + "。", text, flags=re.M)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"^\s*(#+|[-*+]|\d+\.|>)\s+", "", text, flags=re.M)
    return re.sub(r"\*\*|__|`", "", text)


def bare(prompt):
    """去掉小黑转话时加的尾巴。"""
    for s in TAILS:
        prompt = prompt.replace(s, "")
    return prompt


ASKING = re.compile(r"[？?]|要不要|是不是|行不行|说一声|告诉我|你定|你选|等你|回我|你点头|你确认|跟我说")


def question(text):
    """它最后问了他什么：末尾两段里有问他的才算，连着上下文一起给；没问是空。"""
    ps = [p for p in re.split(r"\n\s*\n", re.sub(r"```.*?(```|$)", " ", text, flags=re.S)) if re.search(r"\w", p) and not p.lstrip().startswith("|")][-2:]
    while ps and not ASKING.search(ps[-1]):
        ps.pop()
    out = "\n".join(l.rstrip() for l in re.sub(r"\*\*|__|`|(?m:^\s*(#+|>)\s+)", "", "\n".join(ps)).splitlines() if l.strip())
    if len(out) > 500 and ps:   # 长了只留最后，从一句的开头起
        out = re.sub(r"^.*?[。！？!?\n；;]", "", out[-500:], count=1, flags=re.S) or out[-500:]
    return out.strip()


class Projects:
    def __init__(self, projects=None, ignore=""):
        """projects：{念出来的名字: 目录，或者几个目录}。ignore：小黑自己的 claude 待的目录，那里的不算。"""
        self.paths = {os.path.realpath(os.path.expanduser(p)): n for n, ps in (projects or {}).items()
                      for p in ([ps] if isinstance(ps, str) else ps)}
        self.ignore = os.path.realpath(ignore) if ignore else ""

    def name(self, cwd):
        """返回 (屏幕上显示的名字, 念出来的名字)。没登记过的项目只显示、不念：念的话要发给语音合成。"""
        path = os.path.realpath(cwd)
        for p, n in sorted(self.paths.items(), key=lambda x: -len(x[0])):  # 项目套着项目时，认最里面那个
            if path == p or path.startswith(p + os.sep):
                return n, n
        return os.path.basename(path) or "Claude", ""

    def spoken(self, cwd):
        """这个目录属于哪个登记过的项目，没登记就是空。"""
        return self.name(cwd)[1]

    def tag(self, e):
        """把钩子事件收拾成大脑要的样子：配上项目名，只带用得着的几样。小黑自己的 claude 返回空。"""
        cwd, prompt = e.get("cwd") or "", str(e.get("prompt") or "")
        if not e.get("session_id") or not e.get("hook_event_name") or (self.ignore and os.path.realpath(cwd).startswith(self.ignore)):
            return None
        shown, spoken = self.name(cwd)
        out = {k: e[k] for k in ("session_id", "hook_event_name", "notification_type", "tool_name") if e.get(k)}
        out |= {"shown": shown, "spoken": spoken}
        if any(s in prompt for s in TAILS):   # 他从微信上、桌上发来的，不在电脑前：再短的活干完也告诉他
            out["far"] = True
        if MACHINE.match(prompt):
            out["machine"] = True
        if e.get("background_tasks"):
            out["background_tasks"] = [{"status": t.get("status", "running")} if isinstance(t, dict) else {} for t in e["background_tasks"]]
        if spoken:  # 没登记的项目不带内容
            out |= {"prompt": scrub(one_line(bare(prompt), 200)), "last_assistant_message": scrub(one_line(e.get("last_assistant_message") or "", 400))}
            if e.get("tool_name") == "AskUserQuestion":
                out["tool_input"] = e.get("tool_input")
        return out


class Diary:
    """接着上次读到的地方往下读对话文件，摘出一条一条：你交代了什么，最后结论是什么。"""

    def __init__(self, projects, file, skip=(), root=None, days=30):
        """skip：不记的项目。"""
        self.projects, self.file, self.skip, self.days = projects, file, set(skip), days
        self.root = root or Path.home() / ".claude" / "projects"
        self.state = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}

    def changed(self):
        """哪些对话文件比上次读的时候长了。"""
        old = datetime.now().timestamp() - self.days * 86400
        out = []
        for f in self.root.glob("*/*.jsonl"):
            try:
                s = f.stat()
            except OSError:
                continue
            if s.st_mtime > old and s.st_size != self.state.get(str(f), {}).get("at", 0):
                out.append(str(f))
        return out

    def read(self, path):
        """返回 (新的或者变了的几条, 读到哪儿了)。大脑收下以后再 done()，没收下就等下次重读。"""
        was = self.state.get(path, {})
        at, now, out = was.get("at", 0), dict(was.get("now") or {}), {}
        with open(path, "rb") as f:
            if os.fstat(f.fileno()).st_size < at:  # 文件变短了，是换过的，从头读
                at, now = 0, {}
            f.seek(at)
            for line in f:
                if not line.endswith(b"\n"):  # 正写到一半
                    break
                at += len(line)
                if b'"type":"user"' not in line and b'"type":"assistant"' not in line:
                    continue
                try:
                    m = json.loads(line)
                except ValueError:
                    continue
                if m.get("isSidechain") or m.get("type") not in ("user", "assistant"):
                    continue
                text = _text(m)
                if m["type"] == "assistant":
                    if text and now:
                        now["result"] = text
                elif (m.get("origin") or {}).get("kind") == "human" and not m.get("isMeta"):
                    self._keep(out, now)
                    now = {"id": m.get("uuid"), "at": _local(m.get("timestamp")), "cwd": m.get("cwd") or "", "ask": text}
        self._keep(out, now)
        # 还没完的那条留着，下次接着听它的结论；太长的话不存全文
        return list(out.values()), {"at": at, "now": {k: v[:4000] for k, v in now.items()}}

    def done(self, path, state):
        self.state[path] = state
        self.state = {p: s for p, s in self.state.items() if os.path.exists(p)}
        write_atomic(self.file, json.dumps(self.state, ensure_ascii=False))
        os.chmod(self.file, 0o600)

    def forget(self, paths):
        """这几个目录刚登记上，以前跳过去的重新摘一遍；编号一样的，大脑不会记两条。"""
        heads = tuple(re.sub(r"[^A-Za-z0-9]", "-", p) for p in paths)
        self.state = {f: s for f, s in self.state.items() if not Path(f).parent.name.startswith(heads)}

    def _keep(self, out, now):
        if not now.get("result") or not now.get("id") or not now.get("at"):
            return
        project = self.projects.spoken(now["cwd"])
        if not project or project in self.skip or datetime.fromisoformat(now["at"]) < datetime.now() - timedelta(days=self.days):
            return
        ask, result = (one_line(scrub(plain(t)), n) for t, n in ((bare(now["ask"]), 300), (now["result"], 1200)))
        if ask and result:
            out[now["id"]] = {"id": now["id"], "at": now["at"], "project": project, "ask": ask, "result": result}
            if hers(now["cwd"]):
                out[now["id"]]["hers"] = True


def _text(m):
    c = (m.get("message") or {}).get("content")
    return c if isinstance(c, str) else "\n".join(x.get("text", "") for x in c or [] if isinstance(x, dict) and x.get("type") == "text").strip()


def _local(stamp):
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).astimezone().replace(tzinfo=None).isoformat(timespec="seconds")
    except ValueError:
        return ""
