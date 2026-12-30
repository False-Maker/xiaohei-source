"""回顾的资料入口。大脑只给已认证的 Mac 助手送变化的工作摘要、本子和会议纪要。
本人原话只在 Mac 就地读，既不在这里传，也不再保存一份。"""
import hashlib
import json
import re
from datetime import date, datetime, timedelta

from meeting import plain
from names import HIM, WIN
from notebook import Notebook, PASTED
from store import one_line
from workspace import scrub

DAYS = 30
# 每帧上限 4MB；按 UTF-8 计数，留足 JSON 封装空间。
PAGE = 800_000


def clean(s):
    text = PASTED.sub('（贴文略）', str(s or ''))
    text = re.sub(r'(?m)^Mac交件：[^\n]+', '', text)
    return one_line(scrub(text), 2000)


def row(at, source, key, who, text, project=''):
    return (at[:19], source, str(key)[:100], clean(who)[:32], clean(text), clean(project)[:60])


def _jobs(path, skip):
    # 和原来翻记录一致：同编号最后一份算数，再判是否允许带出。
    for j in Notebook(path.parent.parent)._load(path).values():
        if j['project'] in skip or not j['id'] or not j['at'].startswith(path.stem):
            continue
        source = 'Windows' if j.get('where') == WIN else 'Mac'

        for k, label in [('ask', '交代'), ('result', '小黑')]:
            if j.get(k):
                yield row(j['at'], source, path.stem+':'+str(j['id']), label, j[k], j['project'])


def _minutes(path):
    meta = json.loads(path.read_text(encoding='utf-8'))
    if not meta.get('end'):
        return
    md, txt = path.with_suffix('.md'), path.with_suffix('.txt')
    f = md if md.exists() else txt
    if not f.is_file() or f.is_symlink():
        return
    at = datetime.fromtimestamp(meta['at']).isoformat(timespec='seconds')
    # 只读整理出的纪要，不查录音、逐字稿和未结束的会议。
    text = re.split(r'(?m)^\s*#*\s*(?:附[：:]\s*)?(?:完整)?逐字稿|^—+\s*桌面小黑当场听到的', f.read_text(encoding='utf-8'), 1)[0]
    section = ''
    for n, line in enumerate(plain(scrub(text)).splitlines()):
        s = line.strip()
        if not s or s in ('无', '无。'):
            continue
        if re.match(r'^(?:[一二三四五六七八九十\d]+[、. ]\s*)?(?:要做的|待办|行动项|定下来的|决议|还没定|时间|讨论|没听清|其他)', s):
            section = s.split('：', 1)[0][:16]
        if s.endswith('：') or '负责人' in s and ('截止' in s or '事项' in s):
            continue
        yield row(at, '纪要', f'{path.stem}:{n}', section or '纪要', s, meta.get('title', ''))


def _notes(path):
    for n, line in enumerate(path.read_text(encoding='utf-8').splitlines()):
        if m := re.match(r'^- (\d\d:\d\d) (.+)$', line):
            yield row(path.stem+'T'+m[1], '记事', f'{path.stem}:{n}', '记事', m[2])


def _tasks(path):
    for t in json.loads(path.read_text(encoding='utf-8')):
        if 'when' in t:
            yield row(t['when'], '提醒', t['id'], '到点', t['text'])
        elif t.get('closed'):
            yield row(t['closed'], '待办', t['id'], '已完成' if t.get('done') else '不做了', t['text'])
        else:
            yield row(t['at'], '待办', t['id'], '未完成', t['text'])


def sources(root, since, skip):
    for folder, pattern, read in [('记事本', '*.jsonl', lambda f: _jobs(f, skip)), ('记事', '*.md', _notes), ('会议', '*.json', _minutes)]:
        d = root / folder
        if d.is_symlink():
            continue
        for f in sorted(d.glob(pattern), reverse=True):
            if not f.is_file() or f.is_symlink():
                continue
            try:
                day = datetime.strptime(f.stem, '%Y%m%d-%H%M%S' if folder == '会议' else '%Y-%m-%d').date()
            except ValueError:
                continue
            if since <= day <= date.today():
                yield f, read
    for name in ('待办.json', '提醒.json'):
        f = root / name
        if f.is_file() and not f.is_symlink():
            yield f, _tasks


def _stamp(path):
    if path.is_symlink() or not path.is_file():
        return None
    st = path.stat()
    return st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def page(root, skip, known, days):
    """每个文件一版，删除/更正即失效。按整条断页，客户端拿到同一版的全部分片才使用。"""
    since = date.today() - timedelta(days=max(1, min(DAYS, int(days))) - 1)
    manifest, changed, errors, size = {}, {}, 0, 0
    for f, read in sources(root, since, skip):
        tag = str(f.relative_to(root))
        parts = [f] if f.parent.name != '会议' else [f, f.with_suffix('.md'), f.with_suffix('.txt')]
        try:
            stats = [_stamp(p) for p in parts]
            version = hashlib.sha256(repr((stats, sorted(skip))).encode()).hexdigest()[:24]
            cached = known.get(tag, {})
            same = cached.get('version') == version
            manifest[tag] = version
            if same and cached.get('done') or size >= PAGE:
                continue
            start = int(cached.get('count', 0)) if same else 0
            rows, done = [], True
            for i, r in enumerate(read(f)):
                if i < start:
                    continue
                n = len(json.dumps(r, ensure_ascii=False).encode()) + 2
                if rows and size+n > PAGE:
                    done, size = False, PAGE
                    break
                size += n
                rows.append(r)
            if stats != [_stamp(p) for p in parts]:
                raise ValueError('读取中来源有变化')
            changed[tag] = {'rows': rows, 'done': done, 'start': start}
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
            errors += 1
            manifest.pop(tag, None)
    return {'manifest': manifest, 'changed': changed, 'errors': errors}


def conversations(root, since):
    """只认现有原话搜索允许的本人问答；不靠文件名猜说话人。"""
    folder = root / '聊天'
    if folder.is_symlink():
        return
    for path in sorted(folder.glob('????-??-??.md')):
        if path.stem < since or path.is_symlink() or not path.is_file():
            continue
        lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
        channel = '桌上'
        for n, line in enumerate(lines[:-1]):
            if line.startswith('## '):
                channel = '微信' if line.endswith(' 微信') else '群里' if line.endswith(' 群里') else '桌上'
                continue
            m = re.fullmatch(rf'- (\d\d:\d\d) {re.escape(HIM)}：(.+)', line)
            if not m or not lines[n+1].startswith('- 小黑：'):
                continue
            source, said = channel, m[2]
            if g := re.match(r'（在群「(.{1,50})」里）(.*)', said):
                source, said = '群·'+clean(g[1]), g[2]
            key = f'{path.stem}:{n+1}'
            yield row(path.stem+'T'+m[1], source, key, '你', said)
            reply = lines[n+1].removeprefix('- 小黑：')
            if reply and reply not in ('（没接）', '（没说话）'):
                yield row(path.stem+'T'+m[1], source, key, '小黑', reply)
