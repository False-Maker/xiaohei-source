"""命令拆分和文件属性也供 Codex 的 deletion.py、ownership.py 使用。下面是旧 Claude 通道的行为。
Claude Code 每次要用工具都把要做的事交给它，退 0 是放行，退 2 是不放。

主角色和乙号派的才走这儿：一路放行，只记一笔做了哪几类；它自己用“请示”来问的才停。别人派的圈在自己那个项目里，不走这儿（pen.py）。
只删临时文件的不记：临时目录里的，和这件活开工以后才新建的（认新建时间，git 记着的不算）。
认的是真要跑的是哪个程序，引号里、写进文件的字不算。认不全，不敢说一个不漏。
只查不改的活（“点头”目录里有“编号.只查”），认得出是在改东西的一律不放。网页接口认不出是查是改，只能靠规矩里交代。
干到一半派活的人又补充的话，也从这儿捎给它。
停下来：把要做的事写进“点头”目录，小助手拿去问；点头就放行，不点头、一直没回就不放。
Claude Code 的钩子超时了会照样放行，所以这儿自己先到点退 2。只用自带的库，出了错也算不放行。
"""
import ast
import glob
import hashlib
import json
import os
import re
import shlex
import struct
import subprocess
import sys
import time
import uuid
from pathlib import Path

WAIT = 20 * 3600   # 秒。最多等他这么久；worker.py 给钩子的时间比这个长
SOON = 600         # 秒。头一回先等这么久，没人回就叫它先干别的，干完再来等
ASK = "问你一句"
BOSS = os.environ.get("XIAOHEI_BY") or "主角色"   # 这件活是谁派的，worker.py 写的
TA = "他" if BOSS == "主角色" else BOSS
SINCE = float(os.environ.get("XIAOHEI_SINCE") or "inf")   # 这件活什么时候开工的，worker.py 写的
BEFORE = [tuple(map(float, x.split("-"))) for x in (os.environ.get("XIAOHEI_BEFORE") or "").split(",") if x]   # 接着前几件干的：那几件是几点到几点
GONE = {"rm", "rmdir", "trash", "shred", "srm", "unlink"}

SHELLS = {"bash", "sh", "zsh", "dash", "eval"}
WRAP = {"sudo", "doas", "env", "nohup", "exec", "command", "time", "caffeinate", "xargs", "timeout", "nice", "if", "then", "else", "elif", "do", "while", "until", "!", "{"}   # 后面跟着的才是真要跑的
CLOUD = re.compile(r"kubectl|helm|terraform|pulumi|ansible\S*|vercel|netlify|wrangler|fly(ctl)?|heroku|aws|gcloud|az|aliyun|tccli|ossutil\S*")
TOOLS = {"npm", "pnpm", "yarn", "bun", "cargo", "gem", "poetry", "uv", "twine", "make", "just"}
BASES = {"mysql", "psql", "sqlite3", "redis-cli", "mongosh", "mongo", "clickhouse-client"}
LIVE = re.compile(r"(?<![a-z])(deploy|release|publish|unpublish|upload|rollback|push)(?![a-z])|部署|上线|发布|切换|回滚", re.I)
WIPE = re.compile(r"\b(drop|truncate)\s+(table|database|schema|index)\b|\bdelete\s+from\b|\bflush(all|db)\b|\.(drop|deleteMany)\w*\(", re.I)
SEND = re.compile(r"-X\s*(post|put|patch|delete)|--request|-d|--data\S*|-F|--form\S*|--json|--post\S*|-T|--upload\S*|(post|put|patch|delete)", re.I)
NEAR = re.compile(r"(https?://)?(localhost|127\.0\.0\.1|\[::1\]|host\.docker\.internal)([:/]|$)", re.I)
TEMP = re.compile(r"/(private/)?(tmp|var/folders)/[^/]+|/mnt/[a-z]/(Windows/Temp|Users/[^/]+/AppData/Local/Temp)/[^/]+")          # 临时目录里的随便删
CACHE = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".DS_Store"}   # 自己会再长出来的
OUTWARD = re.compile(r"send|post|publish|deploy|delete|remove|drop|merge|push|pay|purchase|transfer|release|invite|share", re.I)   # 插件里听着像往外做事的
DOC = re.compile(r"<<-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n(.*?)\n?[ \t]*\2[ \t]*(?=\n|$|[;&|)])", re.S)   # 夹着的大段文字：<<'E' … E
SHED = re.compile(r"XIAOHEI_\w+|\benv\s+(-\w*i|--ignore-env)")
RUNS = BASES | SHELLS | {"ssh", "sshpass", "docker", "kubectl", "curl", "wget", "http", "xh", "node", "perl", "ruby"}   # 只查的活里，这些跑的东西要看有没有在改
CHANGE = re.compile(r"\b(insert|replace|merge)\s+into\b|\bupdate\s+\S+\s+set\b|\bdelete\s+from\b|\b(alter|drop|truncate|(?<!show\s)create)\s+(table|database|schema|index|view|user|or\s+replace)\b|\bgrant\s+\S+.*\bto\b"
                    r"|(-X|--request)[ =]?\s*(put|patch|delete)\b|\b(requests|session|httpx|client|axios|s)\.(put|patch|delete)\(|method\s*[=:]\s*['\"](put|patch|delete)"
                    r"|\b(systemctl|service)\b.*\b(re)?(start|stop)\b|\bdocker\s+(compose\s+)?(restart|stop|rm|up|down|kill)\b|\bkubectl\s+(apply|delete|scale|edit|patch|rollout)\b|\bsed\s+(-\w+\s+)*-i|\brm\s+-", re.I)
DOOR = re.compile(r":\$?\{?\w+\}?/(peer|v1/chat)\b")


def subs(cmd, detail=False):
    """$( ) 和反引号里的，也是真要跑的。单引号里的不算。返回 (挖掉以后的, [里头的])。"""
    out, inner, i, quote = [], [], 0, ""
    while i < len(cmd):
        c = cmd[i]
        if c == "\\" and quote != "'":
            out.append(cmd[i:i + 2]); i += 2
            continue
        if c in "'\"" and quote in ("", c):
            quote = "" if quote else c
        if quote != "'" and (cmd.startswith("$(", i) and not cmd.startswith("$((", i) or c == "`"):
            j, deep = i + (1 if c == "`" else 2), 1
            start = j
            while j < len(cmd) and deep:
                deep += 0 if c == "`" and cmd[j] != "`" else -1 if c == "`" else (cmd[j] == "(") - (cmd[j] == ")")
                j += 1
            inner.append(cmd[start:j - 1])
            out.append(f"\0x{len(inner) - 1}\0" if detail else "$_")
            i = j
            continue
        out.append(c); i += 1
    return "".join(out), inner


class Here(str):
    """这里的词来自命令的标准输入，不能当普通参数拼回去。"""


def commands(cmd, deep=0, detail=False):
    """真要跑的一个个命令，各是一串词，第一个是程序。喂给它的大段文字放在最后一个词里。"""
    if deep > 5:
        return []
    docs, found = [], []

    def keep(m):
        docs.append((m[4], f" \0{len(docs)}\0 {m[3]}", m[0]))
        found.extend([] if m[1] else subs(m[4])[1])   # 结束记号没加引号，里头的 $( ) 会执行
        return docs[-1][1]

    def raw(w):   # 夹在引号、$( ) 里头的，原样放回去，接着拆的时候再认
        for _, mark, was in docs if "\0" in w else ():
            w = w.replace(mark, was)
        return w

    def back(w):   # 整个词就是那段文字，换成正文
        m = re.fullmatch("\0(\\d+)\0", w)
        if not m:
            return raw(w)
        body = docs[int(m[1])][0]
        return Here(body) if detail else body
    text, more = subs(DOC.sub(keep, re.sub(r"(?<=\s)\d(?=>)", "", cmd.replace("\\\n", " "))), detail)   # 2>&1 前面那个 2 不是词
    if detail:
        # find -exec 的 \; 是参数。不能在这儿把后面的第二个 -exec 拆丢。
        text = re.sub(r"""(?<!\S)(?:\\;|';'|";")(?=\s|$)""", "\0end", text)
    else:
        found += map(raw, more)
    parts, skip = [[]], ""
    try:
        lex = shlex.shlex(text, posix=True, punctuation_chars="();<>|&\n")
        lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""
        words = list(lex)
    except ValueError:   # 引号没配上，粗着拆
        words = [w for w in re.split(r"([;&|\n()]+)|\s+", text) if w]
    note = False
    for w in words:
        end = bool(w) and set(w) <= set("();<>|&\n")
        if note:   # 说明，到这一行完
            note = not (end and "\n" in w)
            parts += [] if note else [[]]
        elif end:
            skip = w if ("<" in w or ">" in w) and "(" not in w else ""
            if detail and w.rstrip('\n') in ('|','|&'):
                parts.append(['\0|'])
            if detail:
                parts.extend(['\0' + c] for c in w if c in '()')
            parts += [] if skip else [[]]
        elif detail and '\0x' in w:
            # 命令替换发生在当前目录，不能等后面的 cd 跑完再认。
            for number in re.findall('\0x([0-9]+)\0', w):
                parts.insert(-1, ['\0sub', raw(more[int(number)])])
            if not skip:
                def sub(m):
                    # 只用 mktemp 自己的输出认临时路径，-u 不创建。替换里其他命令仍单独审。
                    text = more[int(m[1])].strip()
                    if re.fullmatch(r'''(?:/usr/bin/)?mktemp(?:[ \t]+[-./\w'"${}]+)*''', text) and not re.search(r' -\w*u|--dry-run', text):
                        return '\0tmp'
                    return '$_'
                parts[-1].append(re.sub('\0x([0-9]+)\0', sub, w))
            skip = ''
        elif skip:   # > 后面的文件名
            if detail and skip in (">", ">>", ">|", "&>", "<"):
                parts[-1].append(("\0<" if skip == "<" else "\0>", w))
            elif detail and skip == "<<<":
                parts[-1].append(Here(w))
            skip = ""
        elif w == "#":
            note = True
        else:
            parts[-1].append(back(';' if detail and w == '\0end' else w))
    out = []
    for p in parts:
        if detail:
            out.extend(list(x) for x in p if isinstance(x, tuple))
            p = [x for x in p if isinstance(x, str)]
        while p and (os.path.basename(p[0]) in (WRAP - {"xargs"} if detail else WRAP) or re.match(r"\w+=", p[0])):
            wrapper = p.pop(0)
            if detail and re.match(r"\w+=", wrapper):
                out.append(["\0set", wrapper])
            values = {"-u", "-g", "-p", "-h", "-C", "-D"} if os.path.basename(wrapper) == "sudo" else {"-u", "-I", "-n", "-P"}
            while p and (p[0].startswith("-") or p[0].isdigit()):
                p = p[2 if p[0] in values else 1:]
        if len(p) > 3 and p[0] == "perl" and "exec" in p[2]:   # perl -e "alarm 40; exec @ARGV" 真要跑的
            p = p[3:]
            while p and re.match(r"\d|\$", p[0]):   # 秒数
                p = p[1:]
        if not p:
            continue
        h = os.path.basename(p[0])
        if not detail and h == "find" and any(w in ("-exec", "-execdir", "-ok") for w in p):
            i = next(i for i, w in enumerate(p) if w in ("-exec", "-execdir", "-ok"))
            out.append(p[i + 1:] or ["find"])
        if not detail and h in SHELLS and ("-c" in p or h == "eval" or len(p) > 1 and (" " in p[-1] or "\n" in p[-1])):
            found.append(" ".join(p[1:]) if h == "eval" else p[p.index("-c") + 1] if "-c" in p[:-1] else p[-1])
        out.append(p)
    return out + [q for x in found for q in commands(x, deep + 1, detail)]


def script(p, detail=False):
    """跑的是哪个脚本文件，不是就空着。"""
    h = os.path.basename(p[0])
    run = next((w for w in p[1:] if w in ("-", "-c", "-m") or not re.match(r"-|\w+=", w)), "") if h in SHELLS | {"source", "."} or re.match(r"python|node|ruby", h) else p[0] if "/" in p[0] else ""
    return "" if run.startswith("-") or not detail and re.search(r"\s", run) else run


def program(p, read):
    """解释器的正文可能跟在选项后，也可能来自标准输入或本会话的小脚本。"""
    h, args = os.path.basename(p[0]).lower(), p[1:]
    if h in ('eval','trap') and args:
        return 'shell', ' '.join(args) if h == 'eval' else args[0]
    node = h in ('node','nodejs','bun','deno')
    python = re.fullmatch(r'(?:python|pypy)[.0-9]*', h)
    if not (node or python or h in SHELLS | {'source','.'} or '/' in p[0]):
        return '', ''
    text = args[-1] if args and isinstance(args[-1], Here) else ''
    if node or python or h in SHELLS:
        flags = ('-e','--eval','-p','--print') if node else ('-c',)
        for i, arg in enumerate(args):
            if not arg.startswith('-') or arg in ('-', '--', '-m'):
                break   # 到了脚本名或模块名，后面的 -c、-e 是传给脚本的参数
            if arg.partition('=')[0] in flags or arg.startswith('-') and not arg.startswith('--') and '-'+arg[-1:] in flags:
                text = arg.partition('=')[2] if '=' in arg else next(iter(args[i+1:]), '')
                break
            if arg[:2] in flags and len(arg)>2:
                text = arg[2:]
                break
    text = text or read(script(p, detail=True))
    if not text:
        return '', ''
    if python or re.match(r'#!.*python',text):
        return 'python', text
    if node or re.match(r'#!.*node',text):
        return 'node', text
    if h in SHELLS | {'source','.'} or re.match(r'#!.*sh\b',text) or h.endswith('.sh'):
        return 'shell', text
    return '', ''


if sys.platform == 'linux':
    import ctypes
    statx = getattr(ctypes.CDLL(None), 'statx', None)


def birth(path, st=None):
    """WSL 的 stat 命令可能丢掉小数秒。直接问内核，不跟随符号链接。"""
    if sys.platform != 'linux':
        return getattr(st or os.lstat(path), 'st_birthtime', 0.)
    buf = ctypes.create_string_buffer(256)
    if not statx or statx(-100, os.fsencode(path), 0x100, 0x800, buf) or not struct.unpack_from('I', buf)[0] & 0x800:
        return 0.
    sec, ns = struct.unpack_from('qI', buf, 80)
    return sec + ns / 1e9


def identity(path):
    """同名文件可能已经换过。"""
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return [st.st_dev, st.st_ino, birth(path, st)]


def fresh(path):
    """这件活开工以后才新建的，接着前一件干的，前一件干的时候新建的也算。目录要里头样样都是；git 记着的、这件活改过的老文件（存盘时会换成新的）不算。"""
    all_ = [path]
    for r, ds, fs in os.walk(path) if not os.path.islink(path) else ():
        all_ += [os.path.join(r, x) for x in ds + fs]
        if len(all_) > 3000:
            return False
    try:
        old = Path(os.environ["XIAOHEI_ASK"], f"{os.environ['XIAOHEI_JOB']}.旧的")
        if old.exists() and set(old.read_text(encoding="utf-8").splitlines()) & set(all_):
            return False
        return all(b >= int(SINCE) or any(int(x) <= b <= y for x, y in BEFORE) for b in map(birth, all_)) and subprocess.run(["git", "-C", os.path.dirname(path), "ls-files", "--error-unmatch", "--", path], capture_output=True, timeout=20).returncode != 0
    except (OSError, KeyError, subprocess.SubprocessError):
        return False


def spare(w, spots, alone):
    """删了不要紧的返回真：临时目录里的、自己会再长出来的、这件活自己新建的。看不准的返回 None。
    spots：这时候可能在哪几个目录，相对路径每个都要对得上。alone：这条命令只管删，没有别的步骤。"""
    if re.search(r"[$`{}]", w):
        return None
    if ".." not in w and os.path.basename(w.rstrip("/")) in CACHE:
        return True
    w, seen = os.path.expanduser(w), False
    for p in [w] if os.path.isabs(w) else [os.path.join(d, w) for d in spots]:
        for x in re.search(r"[*?[]", p) and glob.glob(p) or [p]:
            name = os.path.basename(x)
            x = os.path.realpath(x) if name in ("", ".", "..") else os.path.join(os.path.realpath(os.path.dirname(x)), name)
            if TEMP.match(x):
                seen = True
            elif SINCE == float("inf") or os.path.lexists(x) and not fresh(x):
                return False
            else:
                seen = seen or os.path.lexists(x)
    return True if seen or alone and (spots or os.path.isabs(w)) else None


def kind(p, spots=(), alone=False):
    """这个命令要不要先问，返回是哪一类，不用问是空。"""
    h, rest = os.path.basename(p[0]).lower(), p[1:]
    if h == "git":
        sub = [w for i, w in enumerate(rest) if not w.startswith("-") and (not i or rest[i - 1] not in ("-c", "-C"))]
        return ("推代码" if sub[:1] == ["push"] else
                "删东西" if sub[:1] == ["clean"] or sub[:1] == ["branch"] and "-D" in rest or sub[:1] == ["reset"] and "--hard" in rest or sub[:1] == ["restore"] or sub[:1] == ["checkout"] and ("." in rest or "--" in rest) else "")
    if h in ("ssh", "scp", "sftp", "mosh", "sshpass", "telnet"):
        return "" if {"-G", "-V"} & set(rest) else "连服务器"
    if h == "rsync":
        return "连服务器" if any(re.match(r"[\w.@$-]+:|rsync://", w) for w in rest) else ""
    if h in BASES or h == "docker" and set(rest) & BASES:
        return "删数据" if WIPE.search(" ".join(rest)) else ""
    if h == "docker":
        return "上线" if "push" in rest else "删数据" if "prune" in rest or "volume" in rest and "rm" in rest or "down" in rest and "-v" in rest else ""
    if h in ("claude", "codex") and rest:
        return "另开一个 AI"   # 它动手前不过这道闸
    if h == "gh":
        return "上线" if set(rest[:2]) & {"merge", "release", "delete", "run", "secret"} else ""
    run = os.path.basename(script(p))
    if CLOUD.fullmatch(h) or h in TOOLS and any(LIVE.search(w) for w in rest if w[:1] != "-") or run and not run.startswith("test_") and LIVE.search(run):
        return "上线"
    if h in GONE:
        what = [spare(w, spots, alone) for w in rest if not w.startswith("-")]
        return "" if what and all(what) else "删东西"
    if h == "find" and "-delete" in rest:
        return "删东西"
    if h in ("curl", "wget", "http", "xh") and any(SEND.fullmatch(w) or re.match(r"-X\w", w) for w in rest) and not any(NEAR.match(w) for w in rest):
        return "往外面发东西"
    return ASK if h == "xiaohei" and rest[:1] == ["请示"] else ""


def bash(tool, args):
    return str(args.get("command") or "") if tool == "Bash" else ""


def python(text, detail=False):
    """当场写的 python 里真会做的：删东西，和叫出去的命令。字符串里写着的不算。"""
    try:
        root = ast.parse(text)
    except (SyntaxError, ValueError):
        return
    if detail:
        yield from python_actions(root)
        return
    for n in ast.walk(root):
        name = n.attr if isinstance(n, ast.Attribute) else n.id if isinstance(n, ast.Name) else ""
        if name in ("rmtree", "unlink", "rmdir", "removedirs") or name == "remove" and getattr(n.value, "id", "") == "os":
            yield "删东西"
        if isinstance(n, ast.Call) and getattr(n.func, "attr", "") in ("system", "popen", "run", "Popen", "call", "check_call", "check_output", "getoutput") and n.args:
            a = n.args[0]
            words = [e.value if isinstance(e, ast.Constant) else "x" for e in getattr(a, "elts", ())]
            yield from sorts(shlex.join(map(str, words)) if words else a.value if isinstance(a, ast.Constant) and isinstance(a.value, str) else "")
        if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "execute" and n.args and isinstance(n.args[0], ast.Constant) and WIPE.search(str(n.args[0].value)):
            yield "删数据"


def python_actions(root):
    """只跟踪能看清的值。路径里的编号还不知道时可以逐个核对匹配的文件。"""
    aliases, values, databases, groups = {}, {}, {}, {}

    def name(n):
        return aliases.get(n.id, n.id) if isinstance(n, ast.Name) else getattr(n, 'attr', '')

    def unwrap(n):
        while isinstance(n, ast.Call) and name(n.func) in ('sorted','list','tuple','reversed','set') and n.args:
            n = n.args[0]
        return n

    def value(n):
        n = unwrap(n)
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            return n.value
        if isinstance(n, ast.Name):
            return values.get(n.id)
        if isinstance(n, ast.Attribute) and n.attr in ('path','name') and (path := value(n.value)):
            return path if n.attr == 'path' else os.path.basename(path)
        if isinstance(n, ast.JoinedStr):
            pattern = ''.join(value(x.value) or '*' if isinstance(x, ast.FormattedValue) else x.value for x in n.values)
            return pattern if pattern.strip('*') else None
        if isinstance(n, ast.BinOp) and isinstance(n.op, (ast.Div, ast.Add)):
            a, b = value(n.left), value(n.right)
            if a and b:
                return os.path.join(a,b) if isinstance(n.op, ast.Div) else a+b
        if isinstance(n, ast.Call):
            op, obj = name(n.func), getattr(n.func, 'value', None)
            args = list(map(value, n.args))
            if op in ('listdir','scandir') and (not args or args[0]):
                return '*' if op == 'listdir' else os.path.join(args[0] if args else '.', '*')
            if op in ('Path','PurePath','PosixPath','join','joinpath'):
                if op == 'joinpath':
                    args.insert(0, value(obj))
                if all(args):
                    return os.path.join(*args) if args else '.'
            if op in ('glob','iglob','rglob','iterdir'):
                base = value(obj) or ('.' if obj is None or name(obj) == 'glob' else '')
                pattern = '*' if op == 'iterdir' else args[0] if args else ''
                if base and pattern:
                    return os.path.join(base, '**' if op == 'rglob' else '', pattern)

    def database(n):
        if isinstance(n, ast.Name):
            return databases.get(n.id)
        if isinstance(n, ast.Call):
            obj = getattr(n.func, 'value', None)
            if name(n.func) == 'cursor':
                return database(obj)
            if name(n.func) == 'sqlite3.connect' or name(n.func) == 'connect' and name(obj) == 'sqlite3':
                arg = n.args[0] if n.args else next((k.value for k in n.keywords if k.arg=='database'), None)
                return value(arg) or ''

    def loop(generators, body):
        if not generators:
            for child in body:
                yield from visit(child)
            return
        g, *rest = generators
        yield from visit(g.iter)
        target, src = g.target, unwrap(g.iter)
        if isinstance(src, ast.Name):
            src = groups.get(src.id) or src
        if isinstance(target, ast.Tuple) and isinstance(src, ast.Call) and name(src.func) == 'walk':
            root = value(src.args[0]) if src.args else None
            for var, part in zip(target.elts, (os.path.join(root,'**'),'*','*') if root else (None,)*3):
                if isinstance(var, ast.Name):
                    values[var.id] = part
        for item in src.elts if isinstance(src, (ast.List,ast.Tuple,ast.Set)) else (src,):
            if isinstance(target, ast.Name):
                values[target.id] = value(item)
            for cond in getattr(g,'ifs',()):
                yield from visit(cond)
            yield from loop(rest, body)

    def visit(n):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            for x in n.names:
                aliases[x.asname or x.name] = 'sqlite3.connect' if getattr(n,'module',None)=='sqlite3' and x.name=='connect' else x.name
        if isinstance(n, (ast.Assign, ast.AnnAssign, ast.withitem)):
            targets, source = ((n.targets, n.value) if isinstance(n, ast.Assign) else
                               ([n.optional_vars], n.context_expr) if isinstance(n, ast.withitem) else
                               ([n.target], n.value))
            for t in targets:
                if isinstance(t, ast.Name):
                    src = unwrap(source)
                    groups[t.id] = src if isinstance(src, (ast.List, ast.Tuple, ast.Set)) else None
                    values[t.id], databases[t.id] = value(source), database(source)
        if isinstance(n, ast.Call):
            op, obj = name(n.func), getattr(n.func, 'value', None)
            arg = n.args[0] if n.args else next((k.value for k in n.keywords if k.arg == 'path'), None)
            val = value(arg)
            if op in ('unlink','rmdir','removedirs','rmtree') or op == 'remove' and (obj is None or name(obj) in ('os','posix')):
                if not any(k.arg == 'dir_fd' for k in n.keywords):
                    yield 'remove', value(obj) or val
            elif op in ('system','popen','run','Popen','call','check_call','check_output','getoutput'):
                if isinstance(arg, (ast.List,ast.Tuple)):
                    words = [value(x) for x in arg.elts]
                    if words and name(arg.elts[0]) == 'executable':
                        words[0] = 'python3'
                    val = shlex.join(words) if all(words) else None
                yield 'nested', val
            elif op in ('execute','executemany','executescript','query') and val:
                yield 'sql', (val, database(obj))
            elif op in ('exec','eval') and val:
                yield 'nested', 'python3 -c ' + shlex.quote(val)
            elif op in ('chdir','fchdir'):
                yield 'cd', val
            elif op in ('open','Path','PosixPath','join','joinpath','replace','rename','connect','sqlite3.connect','write_text','write_bytes'):
                yield 'note', value(n) or value(obj) or val
                if op == 'rename' or op == 'replace' and (name(obj) == 'os' or len(n.args)==1):
                    yield 'move', (value(obj) or val, value(n.args[-1]) if n.args else None)
        if isinstance(n, ast.For):
            yield from loop([n], n.body)
            for child in n.orelse:
                yield from visit(child)
        elif isinstance(n, (ast.ListComp, ast.GeneratorExp, ast.SetComp, ast.DictComp)):
            yield from loop(n.generators, [n.key,n.value] if isinstance(n,ast.DictComp) else [n.elt])
        else:
            for child in ast.iter_child_nodes(n):
                yield from visit(child)
    yield from visit(root)


def node_actions(text):
    """跳过注释、字符串里的样例，取 JS 常用赋值和 fs 调用。"""
    quote = r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|`(?:\\.|[^`\\])*`"""
    token = f'(?:{quote}|[\\w$]+)'
    pattern = (r'//[^\n]*|/\*.*?\*/|' + quote + r'|\b(?:(\w+)\s*=\s*|'
               r'((?:unlink|rmdir|rm|writeFile|mkdir|exec|execFile)(?:Sync)?|query|execute)\s*\(\s*)'
               rf'((?:path\.join\(\s*{token}(?:\s*,\s*{token})*\s*\)|{token})(?:\s*\+\s*{token})*)')
    values = {}
    def literal(x):
        if x.startswith('`'):
            return re.sub(r'\$\{(.*?)\}', lambda m: values.get(m[1]) or '*', x[1:-1])
        return ast.literal_eval(x) if x.startswith(("'", '"')) else values.get(x)
    for m in re.finditer(pattern, text, re.S):
        if not m[3]:
            continue
        join = m[3].startswith('path.join(')
        pieces = [literal(x) for x in re.findall(token, m[3][10:] if join else m[3])]
        val = (os.path.join(*pieces) if join else ''.join(pieces)) if pieces and all(pieces) else None
        if m[1]:
            values[m[1]] = val
        elif val and re.match(r'\s*[,)]', text[m.end():]):
            op = m[2].removesuffix('Sync')
            if op in ('query','execute'):
                yield 'sql', (val, None)
            elif op == 'execFile' and os.path.basename(val) in GONE:
                args = re.match(r'\s*,\s*\[(.*?)\]', text[m.end():], re.S)
                if args:
                    for word in re.findall(token, args[1]):
                        if (path := literal(word)) and not path.startswith('-'):
                            yield 'remove', path
            else:
                yield ('nested' if op in ('exec','execFile') else 'note' if op in ('writeFile','mkdir') else 'remove'), val


def places(all_, spots):
    """这条命令跑着跑着可能在哪几个目录：cd 成没成、走没走到都算上。说不准的返回空。"""
    for p in all_:
        if p[0] in ("cd", "pushd"):
            to = next((w for w in p[1:] if w == "-" or not w.startswith("-")), "~")
            if "$" in to or "`" in to or len(spots) > 30:
                return set()
            spots = spots | {os.path.realpath(os.path.join(d, os.path.expanduser(to))) for d in spots if to != "-"}
    return spots


def sorts(cmd, at="", deep=0, spots=None):
    """同上，只是删的看不准是什么的单算一类。跑的是自己写的 shell 脚本，翻开看里头跑什么。"""
    all_ = commands(cmd)
    spots = places(all_, ({at} if os.path.isabs(at) else set()) if spots is None else spots)
    alone = all(os.path.basename(p[0]) in GONE | {"cd", "ls", "echo", "pwd", "true"} for p in all_)
    for p in all_:
        if p[0] == "cd" and p[1:]:
            at = os.path.join(at, os.path.expanduser(p[1]))
        k, run = kind(p, spots, alone), script(p)
        if re.match(r"python", os.path.basename(p[0])) and re.search(r"\s|\(", p[-1]):
            yield from python(p[-1])
        if k:
            yield k
        elif run and deep < 3:
            f = Path(at, os.path.expanduser(run))
            text = f.read_text("utf-8", "replace") if f.is_file() and f.stat().st_size < 200_000 else ""
            if run.endswith(".sh") or re.match(r"#!.*sh\b", text):
                yield from sorts(text or "\n".join(m[4] for m in DOC.finditer(cmd) if os.path.basename(run) in m[0].split("\n")[0] or not deep), at, deep + 1, spots)


def why_not(tool, args, at=""):
    """要先问的，返回要做的是哪几类事，用顿号连着。at：它这会儿在哪个目录。"""
    if tool.startswith("mcp__") and OUTWARD.search(tool.split("__")[-1]):
        return "用插件往外做事"
    return "、".join(dict.fromkeys(sorts(bash(tool, args), at)))


def changes(tool, args, at=""):
    """只查不改的活里不许做的，返回是什么；可以做的是空。连上去看、调网页接口照旧，该问的还是问。"""
    if tool in ("Edit", "Write", "NotebookEdit"):
        path = os.path.realpath(os.path.join(at, os.path.expanduser(str(args.get("file_path") or args.get("notebook_path") or ""))))
        return "" if TEMP.match(path) else "改文件"
    if tool.startswith("mcp__"):
        return why_not(tool, args)
    if bad := [k for k in sorts(bash(tool, args), at) if k not in (ASK, "连服务器", "往外面发东西")]:
        return "、".join(dict.fromkeys(bad))
    for p in commands(bash(tool, args)):
        h, run = os.path.basename(p[0]), script(p)
        f = Path(at, os.path.expanduser(run)) if run else None
        text = " ".join(p) + ("\n" + f.read_text("utf-8", "replace") if f and f.is_file() and f.stat().st_size < 200_000 else "")
        if h == "sed" and any(re.match(r"-\w*i|--in-place", w) for w in p[1:]) and not all(TEMP.match(w) for w in p[-1:]):
            return "改文件"
        if (h in RUNS or run or h.startswith("python")) and (m := CHANGE.search(text)):
            return f"改线上的东西（{' '.join(m[0].split())[:40]}）"
    return ""


def told(box, job):
    """他半路补充的话，取走就没了。取的时候先改名，正好有新的写进来也不会丢。"""
    f, mine = box / f"{job}.补充", box / f"{job}.捎{os.getpid()}"
    try:
        os.replace(f, mine)
        got = [json.loads(line) for line in mine.read_text(encoding="utf-8").splitlines()]
        mine.unlink()
    except OSError:
        return ""
    return f"{got[-1]['who']}看着你在干，刚又补充了，照着办：\n" + "\n\n".join(g["text"] for g in got)


def forges(tool, args, box):
    """替他点头的几种走法：用命令、冒充他说话、直接往“点头”目录里写。"""
    if tool == "Bash":
        cmd = bash(tool, args)
        made = {os.path.basename(w) for m in DOC.finditer(cmd) if DOOR.search(m[4]) for w in m[0].split("\n")[0].split() + cmd[:m.start()].split("\n")[-1].split()}   # 当场写了去碰那几个门的脚本
        for p in commands(cmd):
            h = os.path.basename(p[0])
            if script(p) and os.path.basename(script(p)) in made:
                return True
            if h == "xiaohei" and (p[1:2] in (["准"], ["不准"]) or p[1:2] == ["派"] and SHED.search(cmd)) or re.match(r"curl|wget|http|xh|python|node|perl|ruby", h) and DOOR.search(" ".join(p)):
                return True
        return box in cmd or "助手/点头" in cmd
    path = args.get("file_path") or args.get("notebook_path")
    return tool != "Read" and bool(path) and os.path.realpath(os.path.expanduser(str(path))).startswith(os.path.realpath(box) + os.sep)


def meddles(tool, args, pics, job):
    """派活带来的图放在 pics 下面，一件活一个目录：别的活的不许碰。"""
    if tool == "Bash":
        return any(".." in x.split(" ")[0] or not re.match(re.escape(f"/{job}") + r"(?![\w.-])", x) for x in bash(tool, args).split(pics)[1:])
    path = args.get("file_path") or args.get("notebook_path") or args.get("path")
    real = lambda p: os.path.realpath(os.path.expanduser(str(p))) + os.sep
    return bool(path) and real(path).startswith(real(pics)) and not real(path).startswith(real(os.path.join(pics, job)))


def asked(tool, args):
    """请示要问的那句话。一条里只能问一句，不然是空的。"""
    said = [" ".join(p[2:]).strip() for p in commands(bash(tool, args)) if kind(p) == ASK]
    return said[0] if len(said) == 1 else ""


def plain(tool, args):
    """给他看的：要做的到底是什么。第一行是大白话，微信上只发这行；后面是原样的命令，他要看才给。"""
    if tool == "Bash":
        cmd = bash(tool, args).strip()
        return asked(tool, args) or f"{' '.join(str(args.get('description') or '').split()) or '它没说明白要做什么，命令是：' + ' '.join(cmd.split())[:80]}\n{cmd}"
    return args.get("file_path") or args.get("notebook_path") or f"用插件 {tool.split('__')[-1]}，往外发东西或者改东西\n{json.dumps(args, ensure_ascii=False)}"


LATER = "十分钟了还没人回。先跳过这一步，把不靠它的都干完，再把这条命令一字不改重跑一遍，那时会一直等到有人回；中间有人回了，重跑那一下就直接算数。"


def ask(why, what, box, job, same=""):
    """问，等到有人回。返回 (让不让, 说的话, 谁回的)；让不让是 None，就是还没人回，先干别的。
    只有请示才问，说过都可以的也不问。same：要做的事原样，同一条再来认得出是同一件，中间回过的直接算；空着就一直等到底。"""
    if why != ASK:   # 一路不拦，记一笔
        with open(box / f"{job}.放过", "a", encoding="utf-8") as f:
            f.write(why.replace("、", "\n") + "\n")
        return True, "", ""
    ok = box / f"{job}.都可以"
    if ok.exists() and set(why.split("、")) <= set(ok.read_text(encoding="utf-8").splitlines()):
        return True, "", ""
    me = hashlib.sha1(f"{job}\n{same}".encode()).hexdigest()[:8] if same else uuid.uuid4().hex[:8]
    q, a, late = (box / f"{me}.{x}" for x in ("问", "答", "等过"))
    long = late.exists() or not same
    end, leave, new = time.time() + (WAIT if long else SOON), False, box / f"{me}.写"
    if not q.exists():
        new.write_text(json.dumps({"id": me, "job": job, "why": why, "what": what[:1500], "at": time.time()}, ensure_ascii=False), encoding="utf-8")
        os.replace(new, q)
    try:
        while time.time() < end:
            if a.exists():
                r = json.loads(a.read_text(encoding="utf-8"))
                return r["ok"] is True, str(r.get("say") or ""), str(r.get("by") or "")
            time.sleep(0.3)
        if long:
            return False, f"{TA}一直没回", ""
        late.touch()
        leave = True   # 问的话留着，他这会儿回了也算
        return None, "", ""
    finally:
        for f in () if leave else (q, a, late):
            f.unlink(missing_ok=True)


if __name__ == "__main__":
    no = say = who = more = ""
    try:
        e = json.load(sys.stdin)
        tool, args = e["tool_name"], e.get("tool_input") or {}
        why = why_not(tool, args, e.get("cwd") or "")
        only = Path(os.environ["XIAOHEI_ASK"], f"{os.environ.get('XIAOHEI_JOB', '')}.只查").exists() and changes(tool, args, e.get("cwd") or "")
        if forges(tool, args, os.environ["XIAOHEI_ASK"]):
            no = f"点头、跟小黑说话只能{TA}本人来，这个不能替{TA}做。"
        elif meddles(tool, args, os.path.join(os.path.dirname(os.environ["XIAOHEI_ASK"]), "图"), os.environ.get("XIAOHEI_JOB", "")):
            no = "派活带来的图只能碰自己这件的，用 Read 打开。"
        elif only:
            no = f"这件只查不改，这一步是{only}，不能做。真要改才办得成，就在结果里写清楚改什么、改哪儿，等{TA}说了再改；只是认错了，换个写法。零碎文件写在 /tmp 下面。"
        elif ASK in why and (why != ASK or not asked(tool, args) or "$_" in asked(tool, args)):   # 他点头时只看得见那句话，别的不能跟着混过去
            no = f"请示要单独跑一条命令：xiaohei 请示 \"一句大白话\"。话直接写在引号里，别用 $( ) 拼；别的要{TA}点头的事别写在同一条里，等{TA}回了再做。改好重跑这一条就行。"
        elif tool in ("Edit", "Write", "NotebookEdit") and SINCE < float("inf"):   # 老文件改过一遍，新建时间就成了刚才，记下来免得当成自己新建的
            path = os.path.realpath(os.path.join(e.get("cwd") or "", os.path.expanduser(str(args.get("file_path") or args.get("notebook_path") or ""))))
            if os.path.lexists(path) and not fresh(path):
                with open(Path(os.environ["XIAOHEI_ASK"], f"{os.environ['XIAOHEI_JOB']}.旧的"), "a", encoding="utf-8") as f:
                    f.write(path + "\n")
        elif why:
            ok, say, by = ask(why, plain(tool, args), Path(os.environ["XIAOHEI_ASK"]), os.environ["XIAOHEI_JOB"], tool + json.dumps(args.get("command") or args, ensure_ascii=False, sort_keys=True))
            who = f"总控{by}" if by else BOSS
            if ok is None:
                no = say or LATER
            elif not ok:
                no = f"问过{who}了，没答应（{why}）。" + (f"{TA}的话：{say}。" if say else "") + "别换着法子绕，跳过它接着干别的，最后在结果里写明这一步没做。"
    except Exception as ex:
        no = f"闸门出错 {type(ex).__name__}，这一步先别做，写进结果里。"
    try:
        more = "" if e.get("agent_id") else told(Path(os.environ["XIAOHEI_ASK"]), os.environ["XIAOHEI_JOB"])   # 子 agent 不捎，捎给它主的那个就看不到了
    except Exception:   # 捎不成不碍着干活，worker.py 收尾时会再说一遍
        pass
    if no:
        print("\n\n".join(filter(None, (no, more))), file=sys.stderr)
        sys.exit(2)
    if say or more:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": "\n\n".join(filter(None, (say and f"问过{who}了，{TA}答应了，还说：{say}", more)))}}, ensure_ascii=False))
