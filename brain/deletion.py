"""从工具输入取出删除目标。只读本机状态，不执行待审命令，也不请求用户。"""
import fnmatch
import glob
import hashlib
import os
import re
import shlex
from copy import copy
from pathlib import Path

import guard
import ownership


class Unclear(Exception):
    """目标还没有写清楚。"""


DYNAMIC = re.compile(r'[$`{}*?\[\x00-\x1f]')
SQL = re.compile(r'\b(?:drop\s+(?:table|database|schema|index)|truncate(?:\s+table)?|delete\s+from)\s+(?:if\s+exists\s+)?'
                 r'[\w."`-]+(?:\s*,\s*[\w."`-]+)*(?!\s*,)(?=\s|;|$)|\b(?:flushall|flushdb)\b|[\w.]+\.(?:drop\w*|deleteMany)\(', re.I)


def absolute(name, cwd):
    """只解析父目录。删符号链接本身和删它指向的文件是两件事。"""
    if not name or '\0' in name:
        raise Unclear
    name = os.path.expanduser(name)
    if not cwd and not os.path.isabs(name):
        raise Unclear
    path = os.path.join(cwd or '', name)
    parent, leaf = os.path.split(path)
    if not leaf and os.path.islink(parent):
        raise Unclear
    return os.path.realpath(path) if leaf in ('', '.', '..') else os.path.join(os.path.realpath(parent), leaf)


def fixed(name, cwd):
    """方括号也可能就是文件名，如 pages/[id]。授权只记确切的路径。"""
    if not re.search(r'[$`{}*?\x00-\x1f]', name):
        path = absolute(name, cwd)
        if '[' not in name or os.path.lexists(path):
            return path


def grant(name, cwd):
    if name.startswith('@') and ' #' in name:
        return name
    try:
        if path := fixed(name, cwd):
            return path
    except Unclear:
        pass
    raise ValueError('--准删 后面写一个确定的路径，多个路径就重复写 --准删。')


def operands(args, values=()):
    args = iter(args)
    for x in args:
        if x == '--':
            yield from args
            break
        if x in values:
            next(args, None)
        elif not x.startswith('-'):
            yield x


def server(host, options, port='-p'):
    address = re.search(r'(?:^|\s)(?:' + port + r'\s*|(?:-o\s*)?Port=)(\d+)\b', ' '.join(options))
    return 'ssh ' + host + (':' + address[1] if address else '') + ' '


def destination(src, dest):
    return os.path.join(dest,os.path.basename(src)) if dest.endswith('/') or dest in ('/tmp','/var/tmp') else dest


class Review:
    def __init__(self, cwd, data, ledger=None):
        self.cwd, self.files = cwd, ownership.Files(data, ledger)
        self.need, self.undo, self.tracked = set(), set(), set()
        self.scripts, self.env = {}, {}
        self.remote = self.cmd = ''
        self.depth = 0

    def note(self, name):
        if (not self.remote and self.cwd and '\0' not in self.cwd and name and not isinstance(name, guard.Here)
                and not name.startswith('-') and len(name) < 4096 and (path := fixed(name.rstrip('/') or '/', self.cwd))):
            self.files.note(path)
            return path

    def move(self, pair):
        src, dest = map(self.note, pair)
        if src and dest and src in self.files.old:
            if os.path.isdir(dest) or pair[1].endswith('/'):
                dest = os.path.join(dest, os.path.basename(src))
            self.files.moved.add(dest)
            self.files.old[dest] = self.files.old[src]

    def special(self, label):
        if not label or DYNAMIC.search(self.remote + label):
            raise Unclear
        # 同名卷、库表和远端文件不能串。连接串和 SQL 条件不落盘。
        from workspace import scrub
        tag = hashlib.sha256((self.cmd + str(self.cwd)).encode()).hexdigest()[:12]
        self.need.add(f'@{scrub(self.remote)}{label} #{tag}')

    def temporary(self, host, path, create=True):
        """只认同一台服务器上写明的临时目标。账里不存主机和命令，删完收回。"""
        if DYNAMIC.search(host + path) or '..' in path.split('/'):
            return False
        path = os.path.normpath(path)
        if not path.startswith(('/tmp/','/var/tmp/')):
            return False
        key = hashlib.sha256((host + path).encode()).hexdigest()
        if create or self.files.remote.get(key, key in self.files.data.get('remote', {})):
            self.files.remote[key] = create
            return True
        return False

    def outputs(self, h, a):
        if h in ('scp','rsync') and len(a)>1 and (m := re.fullmatch(r'([^/:\s]+):(/.+)', a[-1])):
            self.temporary(server(m[1],a[:-2],'-P' if h=='scp' else '-p'), destination(a[-2],m[2]))
        if not self.remote.startswith('ssh ') or not self.cwd or not a:
            return
        if h in ('\0>','tee','mkdir'):
            names = operands(a, ('-m','--mode'))
        elif h == 'cp' and len(a)>1:
            names = [destination(a[-2],a[-1])]
        elif h == 'curl' or h == 'tar' and any(x == '--extract' or re.fullmatch(r'-?[zjJv]*x\w*',x) for x in a):
            flag = r'(?:-\w*?o|--output=?)' if h == 'curl' else r'(?:-C|--directory=?)'
            names = [m[1] or nxt for x,nxt in zip(a,a[1:]+['']) if (m := re.fullmatch(flag+'(.*)',x))]
        else:
            return
        for n in names:
            if n and not isinstance(n,guard.Here):
                self.temporary(self.remote, os.path.join(self.cwd,n))

    def remove(self, name, *, literal=False, script=False):
        if not literal and '\0tmp' in (name.split('/')[0], self.cwd) and '..' not in name.split('/') and not os.path.isabs(name):
            return
        if not name or not self.cwd and not os.path.isabs(name) or not literal and re.search(r'[$`{}\x00-\x1f]',name):
            if script:
                return
            raise Unclear
        if self.remote:
            path = os.path.join(self.cwd or '', name)
            if not self.temporary(self.remote, path, False):
                self.special(path)
            return
        if not literal and glob.has_magic(name):
            pattern = os.path.expanduser(name)
            for path in glob.iglob(pattern, root_dir=self.cwd, recursive=True, include_hidden=script):
                self.remove(path, literal=True)
            if not fixed(name, self.cwd):
                return
        path = absolute(name, self.cwd)
        if (any(os.path.commonpath([p,path]) in (p,path) for p in self.tracked | self.files.moved)
                or os.path.lexists(path) and not self.files.spare(path)):
            self.need.add(path)
            self.files.removed.add(path)

    def patch(self, patch):
        last = ''
        for op, name in re.findall(r'^\s*\*\*\* (Add File|Delete File|Update File|Move to): (.+)$', patch, re.M):
            if op == 'Delete File':
                self.remove(name.strip(), literal=True)
            elif op == 'Move to':
                self.move((last,name.strip()))
            else:
                last = name.strip()
                self.note(last)

    def nested(self, cmd, remote='', at='.'):
        if self.depth >= 6:
            raise Unclear
        child = copy(self)
        child.depth += 1
        child.env = {} if remote else self.env.copy()
        if remote:
            child.remote += remote
            child.cwd = at
        child.scan(cmd)

    @staticmethod
    def output(p):
        if isinstance(p[-1], guard.Here):
            return p[-1]
        if p[0] == 'echo':
            return ' '.join(p[1:])
        if p[0] == 'printf' and len(p)>1:
            return '\n'.join(p[2:]) if p[1].startswith('%s') else p[1].replace(r'\n', '\n')

    def scan(self, cmd):
        self.cmd += '\n' + cmd
        parts, stack = guard.commands(cmd, detail=True), []
        for i, part in enumerate(parts):
            h = os.path.basename(part[0])
            if h == '\0(':
                stack.append((self.cwd,self.env.copy()))
            elif h == '\0)':
                if stack:
                    self.cwd, self.env = stack.pop()
            elif h == '\0sub':
                self.nested(part[1])
            elif h == '\0|':
                if i and i+1 < len(parts) and (body := self.output(parts[i-1])):
                    parts[i+1].append(guard.Here(body))
            else:
                if not self.remote and self.cwd:
                    self.env['PWD'] = self.cwd
                args = [x if isinstance(x,guard.Here) else re.sub(r'\$(?:\{(\w+)\}|(\w+))',
                        lambda m:self.env.get(m[1] or m[2], m[0]), x) for x in part[1:]]
                if h == '\0>' and i+1 < len(parts) and (path := self.note(args[0])):
                    if body := self.output(parts[i+1]):
                        self.scripts[path] = body
                self.command([part[0], *args])

    def command(self, p):
        h, a = os.path.basename(p[0]).lower(), p[1:]
        for word in a:
            self.note(word)
        if self.remote or h in ('scp','rsync'):
            self.outputs(h,a)
        if h == 'tee' and a and isinstance(a[-1], guard.Here):
            for name in operands(a[:-1]):
                if path := self.note(name):
                    self.scripts[path] = a[-1]
        elif h in ('\0set','export','local','declare','typeset'):
            for word in a:
                key, sep, val = word.partition('=')
                if sep:
                    self.env[key] = val
        elif h in ('read','unset','for'):
            for word in a:
                self.env.pop(word, None)
        elif h in ('cd','pushd','popd'):
            to = a[-1] if a else '~'
            if to == '\0tmp':
                self.cwd = to
                return
            self.cwd = None if h == 'popd' or to == '-' or DYNAMIC.search(to) or not self.cwd else (
                os.path.join(self.cwd,to) if self.remote else absolute(to,self.cwd))
        elif h == 'mv' and a:
            for src in operands(a[:-1]):
                self.move((src,a[-1]))
        elif h in guard.GONE:
            for name in operands(a, ('-n','-s','--iterations','--size') if h == 'shred' else ()):
                self.remove(name)
        elif h == 'find':
            self.find(a)
        elif h == 'xargs' and any(os.path.basename(x) in guard.GONE or re.search(r'\brm\s', x) for x in a):
            raise Unclear
        elif h == 'git':
            self.git(a)
        elif h == 'sshpass' and (cmd := next((x for x in a if x in ('ssh','scp','rsync')),None)):
            self.command(a[a.index(cmd):])
        elif h == 'ssh' and not {'-G','-V'} & set(a):
            self.remote_command(h, a, ('-p','-o','-i','-J','-l','-F','-L','-R','-D','-b','-S','-W','-w','-E'))
        elif h == 'docker' and 'exec' in a:
            self.remote_command('docker exec', a[a.index('exec') + 1:], ('-u','-w','-e','--user','--workdir','--env','--env-file','--detach-keys'))
        elif h in ('docker','docker-compose'):
            volumes = any(x == '--volumes' or re.fullmatch(r'-[fs]*v[fs]*', x) for x in a)
            if ('volume' in a or volumes) and any(x in a for x in ('rm','remove')):
                i = next(i for i,x in enumerate(a) if x in ('rm','remove'))
                action = 'docker volume rm ' if 'volume' in a[:i] else 'docker rm -v '
                for name in list(operands(a[i + 1:])) or ['当前项目']:
                    self.special(action + name)
            elif 'prune' in a or 'down' in a and volumes:
                i = a.index('prune' if 'prune' in a else 'down')
                self.special('docker ' + (a[i-1] + ' ' if i and a[i-1].isalpha() else '') + a[i] + (' -v' if a[i]=='down' else ''))
        elif h in guard.BASES:
            db = next(operands(a, ('-cmd','-init','-separator')), '') if h == 'sqlite3' else None
            self.sql(' '.join(a), db)
        elif h == 'dropdb':
            self.special('dropdb ' + (a[-1] if a else ''))
        elif h == 'apply_patch' and a:
            self.patch(a[-1])
        elif h == 'xiaohei' and a[:1] in (['准'], ['干']):
            raise Unclear
        else:
            language, text = guard.program(p, self.read)
            if language == 'shell':
                self.nested(text)
            elif language:
                actions = guard.python(text, detail=True) if language == 'python' else guard.node_actions(text)
                copy(self).script(actions)

    def read(self, name):
        path = self.note(name)
        if not path:
            return ''
        if path in self.scripts:
            return self.scripts[path]
        if self.files.mine(path, deleting=False) and os.path.isfile(path) and os.path.getsize(path)<=200_000:
            return Path(path).read_text('utf-8','replace')
        return ''

    def script(self, actions):
        for op, val in actions:
            if op == 'remove' and val:
                self.remove(val, script=True)
            elif op == 'sql':
                self.sql(*val, python=True)
            elif op == 'cd':
                self.command(['cd',val or '$unknown'])
            elif val:
                getattr(self,op)(val)

    def remote_command(self, kind, a, values):
        at, original = '.', a
        while a and a[0].startswith('-'):
            if kind == 'docker exec':
                if a[0] in ('-w', '--workdir') and len(a)>1:
                    at = a[1]
                elif a[0].startswith('--workdir='):
                    at = a[0].partition('=')[2]
            a = a[2 if a[0] in values else 1:]
        if len(a) > 1:
            scope = server(a[0], original[:-len(a)]) if kind == 'ssh' else kind + ' ' + a[0] + ' '
            args = a[1:]
            if isinstance(args[-1], guard.Here):
                body = args.pop()
                # ssh host bash -s、docker exec -i ...、远端直接用登录 shell。
                if not args or any(os.path.basename(x) in guard.SHELLS for x in args[0].split() + args):
                    self.nested(body, scope, at)
                elif args:
                    self.nested(shlex.join([*shlex.split(' '.join(args)),body]), scope, at)
            if args:
                self.nested(' '.join(args) if kind == 'ssh' else shlex.join(args), scope, at)

    def git(self, a):
        at = self.cwd
        custom = any(x.startswith(('--git-dir','--work-tree','--pathspec-from-file')) for x in a)
        while a and a[0].startswith('-'):
            if a[0].startswith('-C'):
                d = a[0][2:] or a[1]
                at = None if DYNAMIC.search(d) or not at else os.path.join(at,d) if self.remote else absolute(d,at)
            a = a[2 if a[0] in ('-C','-c','--git-dir','--work-tree') else 1:]
        if not a:
            return
        cmd, args = a[0], a[1:]
        worktree = a[:2] == ['worktree','remove']
        opts = args[:args.index('--')] if '--' in args else args
        if cmd == 'rm' and set(opts) & {'--cached','--dry-run','-n'}:
            return
        if not (worktree or cmd in ('add','rm') or guard.kind(['git',*a]) == '删东西' or cmd == 'branch' and {'-d','--delete'} & set(args)):
            return
        if not at or custom or any('$' in x for x in args):
            if cmd == 'add':
                return
            raise Unclear
        names = args[args.index('--')+1:] if '--' in args else list(operands(args, ('-s','--source')))
        if self.remote:
            if cmd != 'add':
                self.special(f'git {cmd} {at} ' + ' '.join(args))
            return
        root = ownership.repository(at) if os.path.isdir(at) else None
        if not root:
            return
        if worktree:
            self.remove(ownership.worktree(at, names[-1]), literal=True)
        elif cmd == 'branch':
            self.need.update(self.files.branches(at, names))
        elif cmd == 'rm' and names:
            for path in ownership.indexed(root, at, names):
                self.remove(path, literal=True)
            if self.tracked:  # 本条命令里刚 add 的还没进索引
                for name in names:
                    self.remove(os.path.join(at,name))
        elif not self.files.mine(root / '.git', deleting=cmd != 'add'):
            if cmd == 'add':
                self.tracked.update(absolute(n,at) for n in names or ['.'])
            elif cmd == 'clean':
                for n in ownership.clean(at,args):
                    self.remove(os.path.join(at,n),literal=True)
            elif cmd != 'rm':
                self.undo.update(ownership.dirty(root,at,cmd,opts,names))
                self.need.update(self.undo)

    def find(self, a):
        ops = [i for i,x in enumerate(a) if x in ('-exec','-execdir','-ok','-okdir','-delete')]
        if not ops:
            return
        if len(ops)>1:
            raise Unclear
        pos, = ops
        rest = a[pos+1:]
        if a[pos] != '-delete':
            if not rest or os.path.basename(rest[0]) not in guard.GONE:
                return self.nested(shlex.join(rest))
            if list(operands(rest[1:])) not in (['{}','+'],['{}',';'],['{}']):
                raise Unclear
        if self.remote:
            return self.special('find ' + ' '.join(a[:pos] or ['.']) + ' -delete')
        args, roots, filters = a[:pos], [], {}
        while args and not args[0].startswith('-'):
            roots.append(args.pop(0))
        prune = args[-1:] == ['-prune']
        if prune:
            args.pop()
        while args:
            if len(args)<2 or args[0] not in ('-name','-type','-mindepth','-maxdepth') or '$' in args[1]:
                raise Unclear
            filters[args[0]] = args[1]
            args = args[2:]
        def visit(path, depth):
            kind = 'l' if path.is_symlink() else 'd' if path.is_dir() else 'f'
            if depth >= int(filters.get('-mindepth',0)) and kind == filters.get('-type',kind) and fnmatch.fnmatchcase(path.name, filters.get('-name','*')):
                self.remove(str(path),literal=True)
                if prune:
                    return
            if kind == 'd' and depth < int(filters.get('-maxdepth',1000)):
                for sub in path.iterdir():
                    visit(sub, depth+1)
        for root in roots or ['.']:
            if not self.cwd or DYNAMIC.search(root):
                raise Unclear
            visit(Path(absolute(root, self.cwd)), 0)

    def sql(self, text, db=None, python=False):
        if db is not None and not self.remote:
            if python:
                text = re.sub(r'\bdelete\s+from\b','',text,flags=re.I)
            if db == ':memory:' or not (SQL.search(text) or guard.WIPE.search(text)):
                return
            if (path := self.note(db)) and (not os.path.exists(path) or self.files.mine(path)):
                return
        for m in SQL.finditer(text):
            self.special(' '.join(m[0].replace(chr(96), '"').split()) + (' (' + db + ')' if db else ''))
        if guard.WIPE.search(SQL.sub('', text)):
            raise Unclear
