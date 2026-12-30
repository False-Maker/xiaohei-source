"""微信发不出去的时候（掉登录、Win小黑没连着），推到主角色手机上；点开是云上的一页，等他回的都在上面，当场能回。

推送走 Bark（苹果手机上的小软件），要过别人的服务器，所以只说有几件，不带项目名和内容。
设置在 data/手机.json：{"bark": Bark 首页那条链接, "word": 进这一页的口令, "seen": [进过的手机]}，没有这个文件就全关着。用 cloud/手机.sh 写。
"""
import hashlib
import hmac
import html
import json
import logging
import secrets
import time
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web

from store import write_atomic

log = logging.getLogger("phone")
COOKIE, YEAR = "xiaohei", 365 * 86400
WRONG, WINDOW = 5, 900   # 十五分钟里口令最多错几回，每个地址；所有地址加起来是它的六倍
STYLE = """:root{color-scheme:light dark;--bg:#f5f5f2;--card:#fff;--ink:#1c1c1a;--dim:#6b6b66;--line:#dcdcd6;--go:#1f6f4a}
@media(prefers-color-scheme:dark){:root{--bg:#161615;--card:#222220;--ink:#eeeeea;--dim:#a0a099;--line:#3a3a36;--go:#3f9d70}}
*{box-sizing:border-box}body{margin:0;padding:20px 16px 48px;background:var(--bg);color:var(--ink);font:17px/1.55 -apple-system,system-ui,sans-serif;max-width:640px;margin:auto}
h1{font-size:20px;margin:0 0 16px}form,.done{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;margin:0 0 14px}
h2{font-size:16px;margin:0 0 6px}p{margin:0 0 12px;white-space:pre-wrap;overflow-wrap:anywhere}label{display:block;padding:9px 0;border-top:1px solid var(--line)}small{color:var(--dim)}
input[type=text],input[type=password]{width:100%;font:inherit;padding:11px;border:1px solid var(--line);border-radius:10px;background:var(--bg);color:inherit;margin:4px 0 12px}
button{font:inherit;min-height:46px;padding:0 20px;border-radius:10px;border:1px solid var(--line);background:none;color:inherit;margin-right:8px}button.go{background:var(--go);border-color:var(--go);color:#fff}
details{margin:0 0 12px;color:var(--dim)}pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:13px}"""
e = html.escape


def shell(body):
    return web.Response(text=f'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>小黑</title><style>{STYLE}</style>{body}</html>', content_type="text/html",
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY", "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'"})


def card(c):
    """一件等他回的。c：{"key", "title", "text", "more" 原样的命令, "ask" 选择题, "talk" 只要他回句话, "tell" 看过就行}"""
    out = [f'<form method="post"><input type="hidden" name="key" value="{e(c["key"], True)}"><h2>{e(c["title"])}</h2><p>{e(c["text"])}</p>']
    if c.get("tell"):
        return "".join(out) + '<button class="go" name="do" value="ok">知道了</button></form>'
    if c.get("more"):
        out.append(f'<details><summary>看原样的命令</summary><pre>{e(c["more"])}</pre></details>')
    for n, q in enumerate(c.get("ask") or ()):
        out.append(f'<p><b>{e(q["question"])}</b>{"（可以选好几个）" if q["multi"] else ""}</p>')
        out += [f'<label><input type="{"checkbox" if q["multi"] else "radio"}" name="q{n}" value="{k}"> {e(o["label"])}' + (f'<br><small>{e(o["detail"])}</small>' if o["detail"] else "") + "</label>" for k, o in enumerate(q["options"])]
        out.append(f'<input type="text" name="t{n}" placeholder="或者写自己的想法" autocomplete="off">')
    if not c.get("ask"):
        out.append(f'<input type="text" name="say" placeholder="{"怎么回它" if c.get("talk") else "要交代的话，可以不写"}" autocomplete="off">')
    out.append('<button class="go" name="do" value="ok">发给它</button>' if c.get("talk") else f'<button class="go" name="do" value="ok">{"就这么选" if c.get("ask") else "可以"}</button><button name="do" value="no">{"先不答" if c.get("ask") else "不行"}</button>')
    return "".join(out) + "</form>"


class Phone:
    def __init__(self, file, public, waiting, answer):
        """public：外面连进来的地址。waiting()：等他回的，[card 要的那种]。answer(key, ok, say, answers)：他回了，返回一句结果。"""
        self.file, self.public, self.waiting, self.answer = file, public, waiting, answer
        self.wrong, self.sulk = {}, 0   # 口令错过的：{地址: [什么时候]}；推不出去时歇到什么时候

    @property
    def conf(self):
        try:
            c = json.loads(self.file.read_text(encoding="utf-8"))
            return c if self.public and c.get("bark") and len(c.get("word") or "") >= 8 else {}
        except (OSError, ValueError):
            return {}

    async def ring(self, n, lost=True):
        """推一条，返回推成没有。lost：微信那头确实没发出去。"""
        c = self.conf
        if not c or time.time() < self.sulk:
            return False
        u = urlsplit(c["bark"])
        body = {"device_key": u.path.strip("/").split("/")[0], "title": "小黑", "body": f"有 {n} 件事等你看，{'微信那头发不出去' if lost else '微信上一直没等到你'}。点开就行。", "group": "小黑", "level": "timeSensitive", "url": self.public + "/me"}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s, s.post(f"https://{u.netloc}/push", json=body) as r:
                if r.status == 200:
                    log.info("推到他手机上了：%d 件", n)
                    return True
                log.warning("手机推送没成：%s", r.status)
        except (aiohttp.ClientError, TimeoutError, OSError) as ex:
            log.warning("手机推送没成：%s", type(ex).__name__)
        self.sulk = time.time() + 300
        return False

    # ---- 那一页 ----
    def known(self, req, c):
        t = req.cookies.get(COOKIE, "")
        return bool(t) and any(hmac.compare_digest(hashlib.sha256(t.encode()).hexdigest(), s) for s in c.get("seen") or ())

    def locked(self, who):
        old = time.time() - WINDOW
        self.wrong = {k: v for k, v in ((k, [t for t in v if t > old]) for k, v in self.wrong.items()) if v}
        return len(self.wrong.get(who, ())) >= WRONG or sum(map(len, self.wrong.values())) >= 6 * WRONG

    async def page(self, req):
        c, who = self.conf, req.headers.get("X-Real-IP") or req.remote or ""
        if not c or req.method == "POST" and req.headers.get("Origin", self.public) not in (self.public, "null"):
            return web.Response(status=404)
        form = await req.post() if req.method == "POST" else {}
        if not self.known(req, c):
            return self.enter(c, who, str(form.get("word") or "").strip())
        said = ""
        if form.get("key"):
            answers = []
            while f"t{len(answers)}" in form:
                n = len(answers)
                answers.append(str(form.get(f"t{n}") or "").strip() or "、".join(str(int(k) + 1) for k in form.getall(f"q{n}", []) if str(k).isdigit()))
            said = await self.answer(str(form["key"]), form.get("do") == "ok", str(form.get("say") or "").strip()[:1500], answers)
        cards = [card(x) for x in self.waiting()]
        return shell("<h1>等你回的</h1>" + (f'<div class="done">{e(said)}</div>' if said else "") + ("".join(cards) or "<p>没有在等你的，都在往下走。</p>") + '<p><small><a href="/me">刷新</a></small></p>')

    def enter(self, c, who, word):
        """头一次进来要口令，记住这部手机，往后不用再输。"""
        ask = lambda note="": shell(f'<h1>小黑</h1><form method="post"><p>{note or "头一次来，输一下口令，往后这部手机不用再输。"}</p><input type="password" name="word" autocomplete="current-password" autofocus><button class="go">进去</button></form>')
        if self.locked(who):
            return web.Response(status=429, text="错太多回了，过一刻钟再来。")
        if not word:
            return ask()
        if not hmac.compare_digest(word.encode(), c["word"].encode()):
            self.wrong.setdefault(who, []).append(time.time())
            log.warning("手机那页口令不对：%s", who)
            return ask("口令不对，再试一次。")
        t = secrets.token_urlsafe(32)
        write_atomic(self.file, json.dumps(c | {"seen": [*(c.get("seen") or ()), hashlib.sha256(t.encode()).hexdigest()][-5:]}, ensure_ascii=False))
        self.file.chmod(0o600)
        log.info("新手机进来了：%s", who)
        r = web.HTTPSeeOther("/me")
        r.set_cookie(COOKIE, t, max_age=YEAR, secure=True, httponly=True, samesite="Strict", path="/me")
        return r
