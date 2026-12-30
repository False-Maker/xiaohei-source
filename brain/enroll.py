"""这台电脑上哪些目录是项目：开过 Claude Code 的，还有放项目的地方（PLACES）下面的 git 仓库。小助手每五分钟找一遍，新开的自己登记上。

跟Mac小黑同一个项目的，用同一个名字：看目录名和 git 远端对不对得上。远端地址只比指纹，不送原文，里面可能带着口令。
"""
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from workspace import HER

PLACES = ("projects", "orca/projects")   # 在家目录下面
BAG = {"desktop", "downloads", "documents", "桌面", "下载", "文档", "projects", "code", "src", "workspace", "tmp"}   # 装东西的大目录，不是项目


def remote(path):
    r = subprocess.run(["git", "-C", str(path), "remote", "get-url", "origin"], capture_output=True, text=True, timeout=10).stdout.strip().lower()
    r = re.sub(r"^\w+://", "", r)
    r = re.sub(r"^[^/@]*@", "", r).replace(":", "/")
    return "git:" + hashlib.sha256(re.sub(r"(\.git)?/*$", "", r).encode()).hexdigest()[:16] if r else ""


def main(path):
    """git 另开的工作区，返回它主目录在哪；别的原样返回。"""
    if not (Path(path) / ".git").is_file():
        return str(path)
    r = subprocess.run(["git", "-C", str(path), "rev-parse", "--path-format=absolute", "--git-common-dir"], capture_output=True, text=True, timeout=10).stdout.strip()
    return os.path.dirname(os.path.realpath(r)) if os.path.basename(r) == ".git" else str(path)


def keys(path):
    path = main(path)
    return {k for k in (Path(path).name.lower(), remote(path) if os.path.isdir(path) else "") if k}


def marks(projects):
    """{名字: [认得出它的几样]}，给对方比对用。"""
    return {n: sorted({n.lower()}.union(*(keys(p) for p in ps))) for n, ps in projects.items()}


def signed(projects, over):
    """{名字: [目录]}：设置里写的，加上后来登记、改名、去掉的。over：{目录: 名字}，空名字是不要了的。"""
    where, out = {os.path.realpath(os.path.expanduser(p)): n for n, ps in projects.items() for p in ([ps] if isinstance(ps, str) else ps)}, {}
    for p, n in (where | over).items():
        if n:
            out.setdefault(n, []).append(p)
    return out


def private(projects, skip):
    """不外带的那几个项目叫什么、里面的中文目录叫什么：别的电脑上也有同名的，一样不登记。"""
    out = set(skip)
    for p in projects:
        out.add(Path(p).name)
        out |= {d.name for d in Path(p).iterdir() if d.is_dir() and re.search(r"[\u4e00-\u9fff]", d.name)} if os.path.isdir(p) else set()
    return sorted(out)


def worked(root):
    """Claude Code 在哪些目录开过。"""
    out = set()
    for f in Path(root).glob("*/*.jsonl"):
        with open(f, encoding="utf-8", errors="replace") as h:
            for _, line in zip(range(300), h):
                if '"cwd"' in line:
                    try:
                        out.add(os.path.realpath(json.loads(line)["cwd"]))
                        break
                    except (ValueError, KeyError, TypeError):
                        continue
    return out


def top(path, home):
    """git 仓库的话取最外面那层，不然就是它自己。"""
    for p in (Path(path), *Path(path).parents):
        if p == home or p == Path("/"):
            break
        if (p / ".git").exists():
            return str(p)
    return path


def find(root, theirs, skip, ours, home=None):
    """返回 ({名字: [目录]}, 按规矩不登的有几个, 不像项目的目录)。ours：小黑自己的目录，不算。"""
    home = Path(os.path.realpath(home or Path.home()))
    own = [os.path.realpath(p) for p in (ours, home / ".claude", tempfile.gettempdir(), "/tmp")]
    under = lambda p, q: p == q or p.startswith(q + os.sep)
    dirs, odd, held = set(), set(), set()
    for w in worked(root) | {os.path.realpath(g.parent) for b in PLACES for g in (home / b).glob("*/.git")}:
        if not os.path.isdir(w) or any(under(w, q) for q in own):
            continue
        p = top(w, home)
        if HER.search(p) or any(s in p for s in skip):
            held.add(p)
        elif p in (str(home), "/") or re.fullmatch(r"/mnt/\w(/users(/[^/]+)?)?", p, re.I) or re.match(r"/mnt/\w/windows(/|$)", p, re.I) or (
                Path(p).name.lower() in BAG and not (Path(p) / ".git").exists()):
            odd.add(p)
        else:
            dirs.add(p)
    dirs = {p for p in dirs if (Path(p) / ".git").exists() or not any(q != p and under(q, p) for q in dirs)}   # 里面还套着别的项目的，是装项目的目录
    out = {}
    for p in sorted(dirs):
        mine = keys(p)
        name = next((n for n, k in theirs.items() if mine & set(k)), Path(main(p)).name)
        out.setdefault(name, []).append(p)
    return out, len(held), sorted(odd)
