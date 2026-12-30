"""Codex 删除钩子。只记路径和文件身份，不保存命令、对话或凭据。"""
import fcntl
import json
import os
import re
import secrets
import shlex
import signal
import sys
import tempfile
import time
import warnings
from contextlib import contextmanager
from pathlib import Path

if __name__ == '__main__':   # -I 下只从程序目录导入，不看项目的同名模块
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import ownership

REWRITE = '没看清要删什么。这一步已拦下，不要请示。把每个目标写成确定的完整路径后再试。'
STOP = '删除检查没能正常运行，这一步已拦下。请检查小黑的 Codex 钩子。'
SESSION = re.compile(r'[a-zA-Z0-9_-]{1,100}')


def prune(root):
    cutoff = time.time() - 30 * 86400
    for p in root.iterdir():
        if p.suffix not in ('.json', '.lock') or not SESSION.fullmatch(p.stem):
            continue
        path, lock = p.with_suffix('.json'), p.with_suffix('.lock')
        try:
            if p.lstat().st_mtime >= cutoff or path.is_symlink() or lock.is_symlink():
                continue
            with lock.open('a') as f:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if not path.exists() or path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
                    lock.unlink()
        except (BlockingIOError, FileNotFoundError, PermissionError, IsADirectoryError):
            continue  # 旧会话正在用或刚被收走，别等它


@contextmanager
def session(home, sid):
    if not SESSION.fullmatch(sid):
        raise ValueError
    root = Path(home) / 'deletions'
    root.mkdir(mode=0o700, exist_ok=True)
    path = root / (sid + '.json')
    if root.is_symlink() or path.is_symlink():
        raise ValueError
    while True:
        with path.with_suffix('.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not os.fstat(lock.fileno()).st_nlink:
                continue  # 等锁时旧账已清，重新拿新锁
            data = json.loads(path.read_text()) if path.exists() else {}
            yield data
            with tempfile.NamedTemporaryFile(mode='w', dir=root, delete=False) as tmp:
                json.dump(data, tmp)
            os.replace(tmp.name, path)
            return


DELETE = re.compile(r'\b(?:rm|trash|shred|srm|rmdir|rmtree|remove|removedirs|unlink)(?:Sync)?\b|'
                    r'\b(?:delete|drop|truncate|flushdb|flushall|prune|clean|reset|checkout|restore|branch|down)\b', re.I)


def agrees(prompt):
    from workspace import MACHINE
    if MACHINE.match(prompt) or re.search(r'别|留|等|先不|不(?:行|[要用许想]?删|能|可以|同意|准)|取消|没(?:有)?(?:说|让|同意)|自动|'
                                         r'[?？吗么谁哪]|为啥|怎样|能否|是否|为何|重写', prompt):
        return False
    return re.search(r'删|清|去掉|可以|准|同意|确认|对|是的|嗯|没问题|随便|搞|弄|干|继续(?!改)|[行好](?=$|[\W的了吧啊呀])|(?<![a-z])(?:ok|yes)(?![a-z])', prompt, re.I)


def permitted(path, allowed):
    return path in allowed or (path.startswith('/') and any(str(p) in allowed for p in Path(path).parents))


UNDO = '@undo '


def describe(paths):
    """只改给人看的说法。实际授权保留完整目标，撤改动的许可不能拿去删文件。"""
    from workspace import scrub
    def show(x, width=0):
        if x.startswith('@'):
            x = re.sub(r' #[a-f0-9]{12}$', '', x[1:])
            x = re.sub(r'^ssh \S+ ', '服务器上的 ', x)
            x = re.sub(r'^docker exec (\S+) ', r'容器 \1 里的 ', x)
            x = re.sub(r'^docker volume rm ', 'docker 数据卷 ', x)
            x = re.sub(r'(?i)^drop table ', '数据表 ', x)
            x = re.sub(r'(?i)^(?:drop database|dropdb) ', '数据库 ', x)
        elif '.git/logs/refs/heads/' in x:
            x = '分支 ' + x.split('/logs/refs/heads/',1)[1]
        x = ' '.join(scrub(x).splitlines())
        return x if not width or len(x) <= width else x[:width//2] + '…' + x[-width//2:]

    def names(batch):
        text = '、'.join(map(show,batch))
        if len(text) <= 330 and len(batch) <= 6:
            return text
        parent = os.path.commonpath([os.path.dirname(x) for x in batch]).rstrip('/') if all(x.startswith('/') for x in batch) else ''   # 只有根目录是共同的，就写全路径
        text = '、'.join(show(os.path.relpath(x,parent) if parent else x,80) for x in batch[:3])
        return text + f'，一共 {len(batch)} 个' + (f'，都在 {show(parent,100)} 目录下' if parent else '')

    remove = [p for p in paths if not p.startswith(UNDO)]
    undo = [p[len(UNDO):] for p in paths if p.startswith(UNDO)]
    return '，还要'.join(filter(None, ('删 ' + names(remove) if remove else '',
                                    '撤掉 ' + names(undo) + ' 里没提交的改动' if undo else '')))


def instructions(paths):
    from workspace import scrub
    return '\n'.join(f'{describe([p])}（--准删 {shlex.quote(scrub(p.removeprefix(UNDO)))}）' for p in paths)


def check(home, event, mode, job='', approved=()):
    """异常也要在 Codex 超时前给出结果。无关命令不因解析或记账失败而停下。"""
    try:
        return inspect(home, event, mode, job, approved)
    except Exception:
        cmd = (event.get('tool_input') or {}).get('command')
        return '' if isinstance(cmd, str) and cmd and not DELETE.search(cmd) else STOP


def inspect(home, event, mode, job, approved):
    sid, turn, kind = event['session_id'], event.get('turn_id'), event['hook_event_name']
    if mode not in ('work','app','window') or not turn and not event.get('agent_id'):
        raise ValueError
    with session(home, sid) as data:
        now = ownership.mark()
        submit = kind == 'UserPromptSubmit'
        if submit and not data:
            prune(Path(home) / 'deletions')
        same = data.get('mode') == mode and data.get('job') == job
        if not submit and not same:
            raise ValueError
        # steer 也投递开场，自动续跑却可能没有开场。帮手和迟到的收尾都不切主轮次。
        if not event.get('agent_id') and kind != 'PostToolUse' and (not same or turn != data['turn']):
            allow = []
            if submit and same and mode == 'window' and agrees(event.get('prompt','').strip()):
                allow = [p for batch in data['pending'].values() for p in batch]
            data.update(mode=mode, job=job, turn=turn, pending={}, allow=allow, seen=0)
            data.setdefault('rounds', []).append([now, now])
            for key, empty in (('running',{}), ('spans',[]), ('owned',{})):
                data.setdefault(key, empty)
        data['rounds'][-1][1] = now
        if submit:
            return ''
        call = event['tool_use_id']
        if not call:
            raise ValueError
        if kind == 'PostToolUse':
            ownership.finish(data, call, now)
            return ''
        if kind != 'PreToolUse':
            raise ValueError
        tool = event['tool_name']
        if tool not in ('Bash', 'apply_patch'):
            return ''
        data['seen'] += 1
        command = event['tool_input']['command']
        if not command or not os.path.isabs(event['cwd']):
            raise ValueError
        from deletion import Review, Unclear
        review = Review(event['cwd'], data, Path(home) / 'deletions' / (sid + '.json'))
        try:
            (review.scan if tool == 'Bash' else review.patch)(command)
        except Unclear:
            return REWRITE
        except Exception:
            if DELETE.search(command):
                return STOP
            # 普通命令即使看不懂，仍要记下本次调用，让执行后钩子能配对。
        allowed = set(approved if mode == 'work' else data['allow'])
        need = []
        for p in sorted(review.need):
            key = UNDO + p if p in review.undo and p not in review.files.removed else p
            if key not in allowed and not permitted(p, allowed):
                need.append(key)
        if not need:
            data['running'][call] = review.files.start()
            return ''
        code = next((k for k,v in data['pending'].items() if v == need), None) or secrets.token_hex(3)
        data['pending'][code] = need
        if mode == 'app':
            action = f'调用 xiaohei_confirm 工具，question 写“准删 {code} 删除理由”。程序会附上目标。同意后再试。'
        elif mode == 'window':
            action = '在这个窗口的本轮末尾用文字列出目标和原因，问能不能删。结束本轮，等用户下轮回复。别用提问工具或微信。'
        else:
            action = '先做别的，最后列出要删的目标和理由，交总控问派活人。'
        return f'已拦下，须经同意才能{describe(need)}。{action}'


def pending(home, sid, job, turn, code, answer=None):
    """点头与拦下时的会话、任务、轮次、编号绑定。请求发出和收到答复时各核对一次。"""
    with session(home, sid) as data:
        if data.get('mode') != 'app' or data.get('job') != job or data.get('turn') != turn:
            return []
        paths = data['pending'].get(code, [])
        if answer is not None:
            data['pending'].pop(code, None)
            if paths and paths == answer:
                data['allow'].extend(paths)
        return paths


def report(home, sid, job, ran=False):
    with session(home, sid) as data:
        if data.get('job') != job or ran and not data.get('seen'):
            raise ValueError(STOP)
        return sorted({p for batch in data['pending'].values() for p in batch})


def main():
    def expire(*_):
        raise TimeoutError
    warnings.simplefilter('ignore')   # 看别人的 python 时，解析器的英文警告别混进提示里
    signal.signal(signal.SIGALRM, expire)
    signal.alarm(10)    # 小于 hooks.json 的 30 秒，先退 2，绝不在钩子里等人
    try:
        home = os.environ.get('CODEX_HOME')
        if not home:   # 手开的窗口也用派活的账本，可能还没派过活
            home = Path.home() / '.local/share/xiaohei/codex'
            home.mkdir(mode=0o700, parents=True, exist_ok=True)
        mode = os.environ.get('XH_DELETE_MODE', 'window')
        if sys.argv[1:] == ['--probe']:
            with tempfile.TemporaryDirectory(dir=home) as root:
                sample = dict(session_id='probe', turn_id='one', cwd=root, tool_name='Bash', tool_use_id='try',
                              tool_input={'command':'rm "$unknown"'})
                check(root, dict(sample, hook_event_name='UserPromptSubmit'), mode)
                reason = check(root, dict(sample, hook_event_name='PreToolUse'), mode)
        else:
            reason = check(home, json.load(sys.stdin), mode, os.environ.get('XH_DELETE_JOB',''), json.loads(os.environ.get('XH_DELETE_ALLOW','[]')))
    except BaseException as error:
        reason = STOP + type(error).__name__
    if reason:
        print(reason, file=sys.stderr)
        sys.exit(2)


if __name__ == '__main__':
    main()
