"""别人派的活，圈在一个项目里：里头看、改、新建、删、跑命令、上网都随便，不用请示；出了这个项目什么都碰不到。

圈住靠系统，不靠叮嘱，干活的那个连它开的命令、脚本都套在里头：Mac 上是苹果的沙箱，Windows 的 WSL 里是 bwrap，联网另外走 pasta。
别的文件、甲号 的规矩和别处的记忆、钥匙、这台电脑上的服务一样都看不见；中转的 Key 留在助手手里，里头只看得到一个临时的小门，这件活干完就关。
一个人在一个项目里有一个自己的小窝（对话、临时文件）：接着说接得上，翻不到别人的。
哪几个项目能给别人派、除了项目的目录还看得见什么，都写在 others.json。
"""
import asyncio
import hashlib
import json
import os
import re
import secrets
import shutil
import sys
from collections import Counter
from contextlib import asynccontextmanager, contextmanager, nullcontext, suppress
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web

import codex_relay as relay
from store import write_atomic
from workspace import HER, scrub, without_her

HOME = Path.home()
ALIVE = (".claude", ".codex", ".mcp.json", ".git")   # 别的小黑来这个目录干活时，这几样里写的命令会自己跑，那时可没圈着，所以里头不许放、不许改
EMPTY, HELD = '{"mcpServers": {}}', Counter()   # 占位子用的空 .mcp.json；每个目录这会儿有几件活占着

BREW = Path("/opt/homebrew")
CA = BREW / "etc/ca-certificates/cert.pem"
TOOLS = HOME / ".cache/settle-venv"   # 改 Word、表格，认扫描件用的那套
READ = [Path(x) for x in ("/usr/bin", "/usr/lib", "/usr/libexec", "/usr/share", "/bin", "/sbin", "/System/Library", "/Library/Developer", "/Library/Fonts", "/private/etc", "/private/var/select")]
READ += [*(BREW / x for x in ("Cellar", "bin", "opt", "lib", "etc/ca-certificates", "etc/openssl@3", "etc/gitconfig")), TOOLS]
PASTA = HOME / "xiaohei-tools/passt/usr/bin/pasta"   # Ubuntu 自己的 passt 包，解开就能用，不用管理员
OPEN = {"skipWebFetchPreflight": True}   # 打开网页前不去 Anthropic 查网址：那边连不上，查不成就一个网页都打不开
PASS = ("anthropic-version", "anthropic-beta", "openai-beta", "content-type", "content-encoding", "accept", "session_id", "conversation_id")   # 小门只替它带这几样请求头
FILE = re.compile(r"^[ \t>*\-]*发文件[:：][ \t]*[`\"“]?(.+?)[`\"”]?[ \t]*$", re.M)   # 跟微信机器人 job_files.py 的 LINE 认得一样


def claude_key(env):
    """真的地址和 Key：(接口, 请求头)。"""
    real = {"Authorization": "Bearer " + env["ANTHROPIC_AUTH_TOKEN"]} if env.get("ANTHROPIC_AUTH_TOKEN") else {"x-api-key": env["ANTHROPIC_API_KEY"]}
    return env["ANTHROPIC_BASE_URL"].rstrip("/") + "/v1/messages", real


@asynccontextmanager
async def door(url, real, proxy=None):
    """只通模型接口的小门：(端口, 临时口令)。url、real 是真的接口和 Key，在这头才换上；里头只有结尾那一截路，如 /v1/messages。"""
    if urlsplit(url).scheme != "https":
        raise ValueError("中转不是 https 的")
    word = secrets.token_urlsafe(32)
    async with aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=600)) as s:
        async def post(req):
            if not secrets.compare_digest(req.headers.get("Authorization", ""), "Bearer " + word):
                raise web.HTTPForbidden()
            keep = {k: v for k, v in req.headers.items() if k.lower() in PASS}
            async with s.post(url, params={"beta": "true"} if req.query.get("beta") == "true" else None, data=await req.read(), headers=keep | real, allow_redirects=False, proxy=proxy) as r:
                if r.status >= 300:
                    return web.Response(status=r.status, text="模型请求没成")   # 中转的原话里可能有账号，不带进去
                back = web.StreamResponse(headers={"Content-Type": r.headers.get("Content-Type", "application/json")})
                await back.prepare(req)
                with suppress(ConnectionResetError):   # 里头不等了，自己先挂的
                    async for piece in r.content.iter_any():
                        await back.write(piece)
                return back
        app = web.Application(client_max_size=64 * 2 ** 20)
        app.router.add_post("/v1/" + url.rpartition("/")[2], post)
        run = web.AppRunner(app, access_log=None, shutdown_timeout=1)
        await run.setup()
        try:
            await web.TCPSite(run, "127.0.0.1", 0).start()
            yield run.addresses[0][1], word
        finally:
            await run.cleanup()


def wall(exe, nest, cwd, port, look=False, mail=None):
    """Mac：给系统看的规矩，先全不许，再一样样放。文件夹往上的几层只让路过，不让看里头有什么。exe：干活的那个程序，或者它的文件夹。"""
    q = lambda p: json.dumps(str(p), ensure_ascii=False)
    read = [*READ, Path(exe), Path(nest), Path(cwd), *([Path(mail)] if mail else [])]
    return "\n".join([
        "(version 1)", "(deny default)", '(import "system.sb")', "(allow process-exec process-fork)", "(allow signal (target same-sandbox))", "(allow ipc-posix-sem)",
        "(allow file-read-metadata file-test-existence " + " ".join(f"(literal {q(x)})" for x in sorted({x for p in read for x in p.parents})) + ")",
        "(allow file-read* file-map-executable " + " ".join(f"(subpath {q(p)})" for p in read) + ")",
        f'(allow file-write* (subpath {q(nest)}) (literal "/dev/null"))',
        '(allow file-read* file-write* (subpath "/dev/fd") (literal "/dev/stdin") (literal "/dev/stdout") (literal "/dev/stderr"))',   # 命令自己手里开着的口子：<(…)、> /dev/stderr 都走它
        *([] if look else [f"(allow file-write* (subpath {q(cwd)}))", f"(deny file-write-unlink (literal {q(cwd)}))",   # 里头的随便删，文件夹自己不许删、不许改名
                           "(deny file-write* " + " ".join(f"(subpath {q(Path(cwd) / x)})" for x in ALIVE) + ")"]),
        '(allow network-outbound (literal "/private/var/run/mDNSResponder") (remote tcp "*:443") (remote tcp "*:80"))',
        '(deny network-outbound (remote ip "localhost:*"))',
        f'(allow network-outbound (remote tcp "localhost:{int(port)}"))'])


def box(exe, nest, tmp, cwd, port, look=False, mail=None, more=None, home=HOME, pasta=PASTA):
    """WSL：一间空屋子，只搬进来说好的那几样，位置跟外头一样，家目录换成他的小窝。网络另起一份：外网、内网照常，本机的只通小门那一个口。
    exe：干活的那个程序的文件夹。more：others.json 里这个项目那段，“改”是另外能动的，“看”是只能看的。"""
    cwd, more, see = Path(cwd), more or {}, {}
    dns = os.path.realpath("/etc/resolv.conf")

    def bring(how, *paths):
        see.update({str(p): how for p in (Path(x).expanduser() for x in paths) if p.exists()})
    bring("--ro-bind", *more.get("看", ()), exe, *([mail] if mail else ()), *([] if dns.startswith("/etc/") else [dns]))
    bring("--ro-bind" if look else "--bind", *more.get("改", ()), cwd)
    bring("--ro-bind", *(cwd / x for x in ALIVE))   # 单独搬进来的，挪不走也换不掉
    if (cwd / ".git/config").is_file() and not look:   # 真是个仓库：提交照常，会自己跑的那两样不给动
        bring("--bind", cwd / ".git")
        bring("--ro-bind", cwd / ".git/hooks", cwd / ".git/config")
    return [str(pasta), "--config-net", "--no-map-gw", "-t", "none", "-u", "none", "-T", str(int(port)), "-U", "none", "-q", "--",
            "bwrap", "--unshare-user", "--uid", str(os.getuid()), "--gid", str(os.getgid()), "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--unshare-cgroup-try", "--new-session", "--die-with-parent",
            "--ro-bind", "/usr", "/usr", "--ro-bind", "/etc", "/etc", *(w for x in ("bin", "sbin", "lib", "lib64") for w in ("--symlink", f"usr/{x}", f"/{x}")),
            "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/run", "--bind", str(tmp), "/tmp", "--bind", str(nest), str(home),
            *(w for p, how in sorted(see.items(), key=lambda x: x[0].count("/")) for w in (how, p, p)), "--chdir", str(cwd), "--"]


@contextmanager
def held(cwd):
    """WSL 那种圈法拦不住新建，所以项目里没有的那几样先占上位子。几件同时在干的，最后一件干完才收走：早收了，还在干的就拦不住了。"""
    spots = [Path(cwd) / x for x in ALIVE]
    for p in spots:
        if not p.exists():
            p.write_text(EMPTY) if p.suffix else p.mkdir()
    HELD[str(cwd)] += 1
    try:
        yield
    finally:
        HELD[str(cwd)] -= 1
        for p in () if HELD[str(cwd)] else spots:
            with suppress(OSError):   # 空的才是占位子的，上回没来得及收的也一起收
                (p.read_text() == EMPTY and p.unlink()) if p.suffix else p.rmdir()


def nest(root, by, project, old=False):
    """这个人在这个项目里的小窝。只有找以前的对话才算上在哪儿说的。"""
    if not old:
        by = {k: by[k] for k in ("who", "name")}
    return Path(root) / hashlib.sha256(json.dumps([by, project], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]


def copy_memory(source, to):
    """只给一份能看的抄本。原件没了的，抄本也不留。"""
    to.mkdir(mode=0o700, parents=True, exist_ok=True)
    old = set(to.glob("*.md"))
    for f in Path(source).expanduser().glob("*.md"):
        if HER.search(f.name) or f.is_symlink() or not f.is_file():
            continue
        write_atomic(to / f.name, scrub(without_her(f.read_text(encoding="utf-8"))))
        old.discard(to / f.name)
    for f in old:
        f.unlink()


def handed(text, roots):
    """要交的文件只认他能动的那几处：微信机器人照着“发文件：”那几行去拿，它可没圈着。"""
    roots = [os.path.realpath(Path(r).expanduser()) for r in roots]
    return FILE.sub(lambda m: m[0] if any(Path(os.path.realpath(m[1])).is_relative_to(r) for r in roots) else f"（{os.path.basename(m[1])} 没放在这个项目里，没发）", text)


@asynccontextmanager
async def ring(see, gate, env, home, id, cwd, look=False, mail=None, more=None):
    """圈起来：前面要套的那串命令、里头的环境、小门的口和临时口令。see：干活的那个程序在哪个文件夹。gate：真的接口和 Key，见 door。"""
    home, tmp, mac = Path(home), Path(home) / "临时" / id, sys.platform == "darwin"
    tmp.mkdir(mode=0o700, parents=True, exist_ok=True)
    home.chmod(0o700)
    if mac:
        where = {"HOME": str(home), "TMPDIR": str(tmp), "LANG": "en_US.UTF-8", "PATH": f"{TOOLS}/bin:/opt/homebrew/bin:/Library/Developer/CommandLineTools/usr/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                 **({"SSL_CERT_FILE": str(CA), "CURL_CA_BUNDLE": str(CA)} if CA.is_file() else {})}
    else:
        where = {"HOME": str(HOME), "TMPDIR": "/tmp", "LANG": "C.UTF-8", "USER": env.get("USER", ""), "PATH": ":".join(p for p in env.get("PATH", "").split(":") if p.startswith(("/usr/", "/bin", f"{HOME}/.nvm/", f"{HOME}/.local/bin"))),
                 **{k: v for k, v in env.items() if k.upper() in ("HTTP_PROXY", "HTTPS_PROXY")}, **{k: ",".join(filter(None, (env.get(k), "localhost,127.0.0.1"))) for k in ("NO_PROXY", "no_proxy")}}
    try:
        with nullcontext() if mac or look else held(cwd):
            async with door(*gate, env.get("HTTPS_PROXY") or env.get("https_proxy")) as (port, word):
                yield (["/usr/bin/sandbox-exec", "-p", wall(see, home, cwd, port, look, mail)] if mac else box(see, home, tmp, cwd, port, look, mail, more)), where | {"SHELL": "/bin/bash"}, port, word
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@asynccontextmanager
async def codex(exe, env, model, effort, home, id, cwd, look=False, mail=None, more=None):
    """圈起来的 Codex：(要跑的那串, 环境, (小门的地址, 模型清单))。它的会话、设置都在这个人的小窝里，跟甲号 的 Codex 不沾边。"""
    exe, own = Path(exe).resolve(strict=True), Path(home) / "codex"
    native = next(exe.parents[1].glob("node_modules/@openai/codex-*/vendor/*/bin/codex"), exe)   # npm 装的那个是个壳，里头没有 node，直接用真身
    url, key = relay.source()
    models = await asyncio.to_thread(relay.catalog, str(exe), env, model)
    own.mkdir(mode=0o700, parents=True, exist_ok=True)
    async with ring(native.parents[1] if native != exe else exe.parent, (url + "/responses", {"Authorization": "Bearer " + key}), env, home, id, cwd, look, mail, more) as (head, where, port, word):
        shutil.copy(models, own / "models.json")
        (own / "rules").mkdir(exist_ok=True)
        (own / "rules/xiaohei.rules").write_text(relay.RULES, encoding="utf-8")
        inner = Path(where["HOME"]) / "codex"
        gate = f"http://127.0.0.1:{port}/v1", str(inner / "models.json")
        yield [*head, str(native), *relay.options(None, None, model, effort, gate)], where | {"CODEX_HOME": str(inner), relay.WORD: word}, gate


@asynccontextmanager
async def inside(args, env, home, id, cwd, look=False, mail=None, more=None):
    """停用 Codex 后，圈起来的 claude 走这儿。args：原来要跑的那串。换成圈起来跑的，连环境一起给。"""
    exe = str(Path(args[0]).resolve(strict=True))
    try:
        his = json.loads((HOME / ".claude/settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        his = {}
    model, deep = his.get("model"), his.get("effortLevel")   # 里头看不到他的设置，得从这儿带。下面只带给 GPT，GPT 认的就是顶层这个
    if "gpt" not in env.get("ANTHROPIC_DEFAULT_OPUS_MODEL", ""):
        deep = None
    run = [exe, *args[1:], "--strict-mcp-config", "--settings", json.dumps(OPEN), *(["--model", model] if model else []), *(["--effort", deep] if deep else []), *(["--add-dir", str(mail)] if mail else [])]
    async with ring(exe if sys.platform == "darwin" else Path(exe).parent, claude_key(env), env, home, id, cwd, look, mail, more) as (head, where, port, word):
        yield [*head, *run], where | {k: v for k, v in env.items() if k.startswith("ANTHROPIC_DEFAULT_")} | {
            "CLAUDE_CODE_TMPDIR": where["TMPDIR"], "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_AUTOUPDATER": "1", "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}", "ANTHROPIC_AUTH_TOKEN": word}
