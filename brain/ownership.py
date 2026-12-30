"""Codex 会话的文件归属。只在钩子里读文件状态和 Git 索引，不执行用户命令。"""
import ast
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from bisect import bisect_left
from functools import cached_property
from pathlib import Path

import guard


def mark():
    # APFS 复制、解包会还原出生时间，同卷直接比文件编号。
    if sys.platform == 'darwin':
        with tempfile.TemporaryFile(dir='/private/tmp') as f:
            st = os.fstat(f.fileno())
            return [time.time(), st.st_dev, st.st_ino]
    return [time.time(), None, 0]


def path_key(path):
    # 命令的普通参数也可能长得像路径。只用摘要对名字，避免把命令正文记进账。
    return hashlib.sha256(os.fsencode(path)).hexdigest()[:32]


def finish(data, call, end):
    if entry := data['running'].pop(call, None):
        start, absent, *changes = entry
        data['spans'].append([start, end, list(absent)])
        if changes:
            deleted, remote = changes
            for p, before in deleted.items():
                if guard.identity(p) != before:  # 同一条命令先删后建；没删成的不动
                    data['old'].pop(p, None)
            if remote:
                data['remote'] = {p:v for p,v in (data.get('remote', {}) | remote).items() if v}
        for p in absent.values() if isinstance(absent, dict) else absent:
            if p and (stamp := guard.identity(p)) and not stamp[2]:
                data['owned'][p] = stamp


def git(at, *args):
    env = {k:v for k,v in os.environ.items() if not k.startswith('GIT_')}
    return os.fsdecode(subprocess.check_output(
        ['git', '--no-optional-locks', '-c', 'core.quotePath=false', '-c', 'core.fsmonitor=false', *args],
        cwd=at, env=dict(env, LC_ALL='C'), stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4))


def repository(path):
    path = Path(path)
    return next((d for d in (path, *path.parents) if os.path.lexists(d / '.git')), None)


def worktree(at, name):
    """git 也接受工作树末尾那一段名字。"""
    listing = git(at, 'worktree', 'list', '--porcelain', '-z')
    matches = [p[9:] for p in listing.split('\0') if p.startswith('worktree ') and p.endswith('/'+name.rstrip('/'))]
    return matches[0] if len(matches)==1 else os.path.join(at, name)


def indexed(root, at, names):
    """Git 的路径写法与 shell 不同，问 Git 实际匹配哪些文件。"""
    paths = git(at, 'ls-files', '-z', '--full-name', '--', *names)
    return (os.path.join(root, p) for p in paths.split('\0') if p)


def dirty(root, at, cmd, args, names):
    """只列会被撤掉的本地改动。diff 的路径相对仓库根，pathspec 相对命令所在目录。"""
    spec = [] if cmd == 'reset' else names
    result = set()
    flags = ''.join(a[1:] for a in args if re.fullmatch('-[SWqpf]+', a))
    staged = '--staged' in args or 'S' in flags
    tree = (cmd == 'checkout' and any(not a.startswith('-') for a in args)
            or cmd == 'restore' and any(a.startswith(('-s','--source')) for a in args))
    for cached in (False, True):
        if cached and not (staged or tree or cmd == 'reset'):
            continue
        if not cached and staged and '--worktree' not in args and 'W' not in flags:
            continue
        out = git(at, 'diff', '--name-only', '-z', '--no-ext-diff', '--no-textconv', '--no-renames',
                  *(['--cached'] if cached else []), '--', *spec)
        result.update(str(root / p) for p in out.split('\0') if p)
    return result


def clean(at, args):
    """只重建 clean 允许的选项，去掉静默，绝不把关闭预演的参数交给 Git。"""
    flags, it = [], iter(args)
    for a in it:
        if a == '--' or not a.startswith('-'):
            flags.extend(['--', *([] if a == '--' else [a]), *it])
            break
        if a == '--dry-run' or re.fullmatch('-[dfiqxX]*n[dfiqxX]*',a):
            return
        if a in ('-e','--exclude'):
            flags += ['-e', next(it)]
        elif a.startswith(('-e','--exclude=')) or a == '--force':
            flags.append(a)
        elif re.fullmatch('-[dfqxX]+', a):
            if a.strip("-q"):
                flags.append(a.replace('q',''))
        elif a != '--quiet':
            raise ValueError
    for line in git(at, 'clean', '-n', *flags).splitlines():
        if line.startswith('Would remove '):
            path = line[len('Would remove '):]
            yield path if not path.startswith('"') else ast.literal_eval(path)


class Files:
    def __init__(self, data, ledger=None):
        self.data, self.ledger = data, ledger
        self.old = data.setdefault('old', {})
        self.absent, self.index = {}, {}
        self.moved, self.removed, self.remote = set(), set(), {}

    def start(self):
        deleted = {}
        if self.removed:
            for p in self.old.keys() - self.moved:
                if p in self.removed or any(str(d) in self.removed for d in Path(p).parents):
                    deleted[p] = guard.identity(p)
        return [mark(), self.absent, deleted, self.remote]

    @cached_property
    def others(self):
        """只在要删自己的东西时读一次。按点过的名字找命令，包括还在跑的。"""
        names = {}
        if not self.ledger:
            return names
        since = time.time() - 86400
        for path in self.ledger.parent.glob('*.json'):
            try:
                if path == self.ledger or path.lstat().st_mtime < since or path.is_symlink():
                    continue
                other = json.loads(path.read_text())
            except FileNotFoundError:  # 新会话恰好清掉了旧账
                continue
            spans = other.get('spans', [])
            spans.extend([start, self.data['rounds'][-1][1], keys] for start, keys, *_ in other.get('running', {}).values())
            for span in spans:
                if len(span) == 3:  # 旧账只记了起止
                    for key in span[2]:
                        names.setdefault(key, []).append(span)
        return names

    def unfinished(self, path):
        """挂到后台的命令，那一轮收工以后才跑完就没有收尾通知。它点过名、跑之前没有的，也是自己的。"""
        if running := self.data.get('running'):
            keys = {path_key(p) for p in (path, *Path(path).parents)}
            for start, absent, *_ in running.values():
                if keys & set(absent):
                    yield start, self.data['rounds'][-1][1]

    @staticmethod
    def within(stamp, span):
        (dev, ino, birth), (start, end) = stamp, span[:2]
        if dev == start[1] == end[1]:
            return start[2] < ino < end[2] or (start[2]-3 <= ino <= end[2]+3 and start[0] <= birth <= end[0])
        margin = .01 if sys.platform == 'linux' else 0  # 内核的文件时间有几毫秒误差
        return start[0]-margin <= birth <= end[0]+margin

    def seen(self, path):
        """头一回见到、又不是自己的，记进 old：True 是老的。还有命令没跑完、文件正是这中间冒出来的，说不准是谁的，记下它是哪个文件，跑完再认。"""
        stamp = guard.identity(path)
        return stamp if stamp and any(self.within(stamp, (start, self.data['rounds'][-1][1])) for start, *_ in self.data.get('running', {}).values()) else True

    def mine(self, path, *, deleting=True):
        path = str(path)
        first = self.old.get(path)
        if first is True or not (stamp := guard.identity(path)):
            return False
        if first and not any(self.within(first, span) for span in self.data.get('spans', ())):   # 按头一眼见到的认，后来被换掉的不算
            return False
        if not stamp[2] and sys.platform == 'linux':
            return self.data.get('owned', {}).get(path, [])[:2] == stamp[:2]

        def during(span):
            return self.within(stamp, span)

        if not any(map(during, self.data.get('spans', ()))) and not any(map(during, self.unfinished(path))):
            parent = os.path.dirname(path)
            if parent == path or not any(map(during, self.data.get('rounds', ()))) or not self.mine(parent, deleting=deleting):
                return False
        return not deleting or not self.others or not any(
            during(span) for p in (path, *Path(path).parents) for span in self.others.get(path_key(p), ()))

    def note(self, path):
        if path in self.moved:
            return
        if os.path.lexists(path):
            if not self.mine(path, deleting=False):
                self.old.setdefault(path, self.seen(path))
            return
        self.old.pop(path, None)
        key = path_key(path)
        self.absent[key] = None
        if sys.platform == 'linux':
            # /mnt/c 等没有出生时间的盘，跑完要再看一眼文件是否真的出现。
            parent = Path(path).parent
            while not parent.exists() and parent != parent.parent:
                parent = parent.parent
            if not guard.birth(parent):
                self.absent[key] = path

    def branches(self, at, names):
        common = git(at, 'rev-parse', '--path-format=absolute', '--git-common-dir').strip()
        refs = set(git(at, 'for-each-ref', '--format=%(refname:strip=2)', 'refs/heads').splitlines())
        for name in names:
            log = Path(common) / 'logs/refs/heads' / name
            if name in refs and not self.mine(log):
                yield str(log)

    def tracked(self, path):
        root = repository(Path(path).parent)
        if not root or self.mine(root / '.git'):
            return False
        if root not in self.index:
            self.index[root] = sorted(indexed(root, root, []))
        names = self.index[root]
        for key in (path, path + '/'):
            i = bisect_left(names, key)
            if i < len(names) and (names[i] == path or names[i].startswith(path + '/')):
                return True
        return False

    def spare(self, path):
        if self.tracked(path):
            return False
        f = Path(path)
        if f.name == '.DS_Store' and not f.is_dir():
            return True
        if any(d.name in guard.CACHE - {'.DS_Store'} and d.is_dir() and not d.is_symlink() for d in (f, *f.parents)):
            return True
        if not self.mine(path):
            return False
        if os.path.islink(path) or not f.is_dir():
            return True
        paths = []
        def fail(error):
            raise error
        for root, dirs, files in os.walk(path, onerror=fail):
            paths.extend(os.path.join(root,n) for n in dirs + files)
            if len(paths) > 3000:
                return True
        for p in paths:
            if not self.mine(p):
                # 本地 clone 的对象库复用原仓库的硬链接，删副本不会动原件。
                if '/.git/objects/' in p and os.lstat(p).st_nlink > 1 and self.mine(p.split('/objects/')[0]):
                    continue
                return False
        return True
