"""两个微信入口共用的无状态规则。不收发、不认权限、不保存消息。

入口先按真实账号和会话分队；派活、点头、带话等控制消息标 standalone。
这里只取连续的一小段，原消息的编号、顺序和附件仍由入口逐条保留。
"""
import hashlib
import math
import re
from datetime import datetime
from pathlib import PurePath

GROUP_BEAT = 'only'
_KINDS = {'image', 'text', 'voice'}
_ONLY = re.compile(r'^(?:小黑[，,：: ]*)?(?:对|嗯|是|好|好的|可以|行|确认|同意|继续|允许|批准|不行|不同意|不可以|不|否|不用|别|没问题|ok|yes|no|是的|就这样|选[一二三四五六七八九十0-9]+|[0-9]+)[。！!？?，,\s]*$', re.I)
_CONTROL = re.compile(r'确认发送|同意执行|请示|点头|取消|撤回|重发|别发|转发|带话|发到.{0,25}群|去.{1,25}群|提醒|闹钟|待办|上线|停下|别做|先停|算了|重启|删掉|删除|付款|授权|另外一件|换个话题')
_MORE = re.compile(r'^(?:还有|还要|另加|补充|顺便说|再加|再补|加上|补一句|改成|我是说|不是[，,]|上面|刚才|前面|这[几两三四五六七八九十个张些份]|一起|都算|也要|以及|对比|合在|第[一二三四五六七八九十0-9])')


def _seconds(row):
    when = row.get('time')
    if isinstance(when, str):
        when = datetime.fromisoformat(when)
    return when.timestamp() if isinstance(when, datetime) else float(when)


def _single(row):
    if row.get('kind') not in _KINDS or any(row.get(k) for k in ('me', 'late', 'started', 'standalone', 'quote', 'note')):
        return True
    text = str(row.get('own') or '').strip()
    if row.get('kind') == 'voice':
        text = text.removeprefix('[语音：').removesuffix(']').strip()
    return (row.get('kind') != 'image' and not text or text.startswith(('/', '／', '!', '！'))
            or bool(_ONLY.fullmatch(text) or _CONTROL.search(text)))


def batch_size(rows, *, busy=False, limit=10, window=3.0):
    """队首图片合并并带一个说明；回复途中积压的同一件事也能带紧接的补充。"""
    if not rows:
        return 0
    first = rows[0]
    if not first.get('wxid') or _single(first) or (not busy and first['kind'] != 'image'):
        return 1
    count, images = 1, first['kind'] == 'image'
    for row in rows[1:max(1, min(limit, 20))]:
        if (row.get('wxid') != first['wxid'] or row.get('group') != first.get('group') or _single(row)):
            break
        try:
            gap = _seconds(row) - _seconds(rows[count - 1])
        except (TypeError, ValueError, OverflowError, OSError):
            break
        if not math.isfinite(gap) or not 0 <= gap <= window:
            break
        if not images:
            if not busy or row['kind'] == 'image' or not _MORE.match(str(row.get('own', '')).strip().removeprefix('[语音：')):
                break
        images = row['kind'] == 'image'
        count += 1
        if not images and not busy:
            break
    return count


SHORT_REPLY = 150
# 整体跳过链接和行内代码。小数点、网址里的问号和数字里的逗号都不是句末。
_BREAK = re.compile(r'https?://[^\s，。！？；]+|`[^`\n]*`|'
                    r'(?P<end>\n+|(?:[。！？]+|[.!?](?=\s))[”’」』）]*)|(?P<pause>[，；])', re.I)


def reply_parts(text, limit=1500):
    """按意思分段，短话一条，长话尽量两三条。只有超出微信单条上限才硬切。"""
    text = text.strip()
    if not text:
        return []
    if len(text) <= min(SHORT_REPLY, limit) or '```' in text or '~~~' in text:
        return [text[i:i + limit] for i in range(0, len(text), limit)]
    count = max(math.ceil(len(text) / limit), min(3, math.ceil(len(text) / SHORT_REPLY)))
    out, start = [], 0
    while start < len(text):
        left = len(text) - start
        end = min(start + limit, len(text))
        if count > 1 and left > SHORT_REPLY:
            # 取靠近均分点的完整一句，避开孤零零的开头、尾巴。长复句才在逗号处停。
            target = left / count
            lower = max(40, target * .55, left - limit * (count - 1))
            upper = min(limit, left - 40, target * 1.45)
            choices = [(abs(m.end() - start - target) + (target * .25 if m['pause'] else 0), m.end())
                       for m in _BREAK.finditer(text, start, end)
                       if m.lastgroup and lower <= m.end() - start <= upper]
            if choices:
                end = min(choices)[1]
        part = text[start:end].strip()
        if part:
            out.append(part)
        start, count = end, count - 1
    return out


def notice_text(text, limit=1500):
    """通知在同一条里换行，不因排版多推送一次。保留代码、缩进和原有空行。"""
    if len(text) > limit or '```' in text or '~~~' in text:
        return text
    lines = ['\n'.join(reply_parts(s, limit)) if len(s) > SHORT_REPLY and s == s.strip() else s
             for s in text.split('\n')]
    formatted = '\n'.join(lines)
    return formatted if len(formatted) <= limit else text


def _nth(text, mark, n, pos=0):
    if not isinstance(mark, str) or not mark or type(n) is not int or not 0 <= n < len(text):
        return -1
    for _ in range(n + 1):
        hit = text.find(mark, pos)
        if hit < 0:
            return -1
        pos = hit + len(mark)
    return hit


def selected_quote(full_text, partial_text):
    """选区首尾是第几次出现，不是字节下标；兼容两种 endindex，校验不符不猜。"""
    if not isinstance(full_text, str) or not full_text or not isinstance(partial_text, dict):
        return ''
    p = partial_text
    start = _nth(full_text, p.get('start'), p.get('startindex'))
    if start < 0:
        return ''
    expected = str(p.get('quotemd5') or '').lower()
    for pos in (0, start + len(p['start'])):
        end = _nth(full_text, p.get('end'), p.get('endindex'), pos)
        if end >= start:
            selected = full_text[start:end + len(p['end'])]
            if not expected or hashlib.md5(selected.encode('utf-8', 'replace')).hexdigest() == expected:
                return selected
    return ''


def voice_text(text, transcribe):
    """已有转写优先。原声只作兜底，失败不阻塞同批的图和字。"""
    if isinstance(text, str) and text.strip():
        return text.strip()
    try:
        got = transcribe()
    except Exception:
        return ''
    return got.strip() if isinstance(got, str) else ''


def progress_label(action, status=''):
    """不把工具参数、命令、路径、客户姓名或模型自由文本塞进状态消息。"""
    label = {'search': '查资料', 'read': '读文件', 'analyze': '分析', 'write': '整理文件',
             'draw': '画图', 'send': '传文件', 'task': '处理任务'}.get(action, '处理任务')
    suffix = {'completed': '完成', 'failed': '没成功', 'blocked': '暂停'}.get(status)
    return f'{label}：{suffix}' if suffix else label


def video_name(path):
    """仅供路由分型，不能代替权限、实际内容和体积校验。"""
    return PurePath(str(path)).suffix.lower() == '.mp4'
