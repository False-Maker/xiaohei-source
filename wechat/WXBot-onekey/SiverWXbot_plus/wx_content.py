# -*- coding: utf-8 -*-
"""把微信库里的原始消息整理成人能读的一句话。纯函数，不碰微信、不联网。

微信库里的群消息带 ``发送人编号:\\n`` 前缀，图片/表情/引用/链接是整段 XML。原样交给模型，
它既读不懂引用，又白费大量 token，所以入口处统一整理：

    图片 -> [图片]    引用 -> 自己说的话 [引用 某人: 原话]    链接 -> [链接] 标题 网址

``text`` 是发送人自己说的话，``full`` 才带引用的内容。判断有没有 @ 机器人只能看 ``text``，
否则别人引用一句“@小黑 …”也会被当成在叫它。
"""
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime

QUOTE_MAX = 200      # 引用的原话最多留多少字
_XML_HEAD = re.compile(r'^\s*(<\?xml|<msg\b|<sysmsg\b|<appmsg\b)')
# 只在不知道发送人时用（老记忆）：wxid 或字母开头的微信号
_ANY_PREFIX = re.compile(r'^(wxid_[0-9A-Za-z_\-]+|[A-Za-z][A-Za-z0-9_\-]{5,19}|\d+@chatroom):\s*\n')
_REF_KIND = {'3': '[图片]', '34': '[语音]', '42': '[名片]', '43': '[视频]', '47': '[表情]', '48': '[位置]'}
# 74 是对方刚发、还在传的文件，传完微信把这一行改写成 6
_APP_LABEL = {'6': '文件', '74': '文件', '33': '小程序', '36': '小程序', '19': '聊天记录', '51': '视频号',
              '63': '视频号直播', '87': '群公告', '2000': '转账', '2001': '红包'}
# 转发的聊天记录里，一条是什么。文字和图见过真的，别的照说明写，认不出的当 other，标题照留
_RECORD_KIND = {'1': ('text', ''), '2': ('image', '[图片]'), '3': ('voice', '[语音]'), '4': ('video', '[视频]'), '5': ('link', '[链接]'), '6': ('other', '[位置]'),
                '8': ('file', '[文件]'), '15': ('video', '[视频]'), '17': ('merge', '[聊天记录]'), '37': ('emotion', '[表情]')}
RECORD_MOST, RECORD_DEEP = 100, 3      # 一份最多拆几条、套几层
_APP_KIND = {'6': 'file', '74': 'file', '33': 'miniapp', '36': 'miniapp', '19': 'merge', '2000': 'money', '2001': 'money'}
THINGS = ('image', 'voice', 'video', 'file', 'merge')      # 里面还有东西可看的，光看这一句的字不够


@dataclass
class Parsed:
    kind: str            # text/image/emotion/voice/video/quote/link/file/miniapp/merge/money/pat/system/other
    text: str            # 发送人自己说的话（或占位，如 [图片]）
    quote: str = ''      # 引用的内容，形如 “某人: 原话”
    quote_from: str = '' # 引用的是谁的话（内部编号，少数引用里没有）
    sticker: tuple = ()  # 发的、或者引用的是个表情：(指纹, 下载地址)，看图在 sticker.py
    thing: str = ''      # 引用的是 THINGS 里的一样：它在微信库里的编号。引用里微信只留个空壳，里面的得回库里找
    record: tuple = ()   # 转发的聊天记录里的每一条：{sender, text, own, kind, time, key 编号, md5 和 size 原图的指纹和大小, small_md5 和 small_size 小图的, to 回复的是哪条的编号, quote 回复的那句}，时间认不出是 None
    card: tuple = ()     # 那张卡片：(界面上的字, 点开后窗口的标题)，见 record_media.py
    joined: tuple = ()   # 有人进群的系统消息：新来的是谁，((编号, 昵称), …)
    puller: str = ''     # “某某邀请你加入了群聊”：把小黑拉进来的是谁，编号
    file: tuple = ()     # 发的是个文件、视频、图：(指纹, 大小)，还在传的没有指纹，见 chat_files.py
    pat: tuple = ()      # 拍一拍：(谁拍的, 拍了谁)，都是内部编号

    @property
    def full(self):
        if not self.quote:
            return self.text
        return f'{self.text} [引用 {self.quote}]'.strip()


def strip_sender(raw, sender_wxid=''):
    """去掉群消息正文前的 ``发送人编号:\\n``。知道发送人时只认他的编号，免得误删正文。"""
    raw = raw or ''
    if sender_wxid:
        head = sender_wxid + ':'
        if raw.startswith(head):
            return raw[len(head):].lstrip('\r\n')
        return raw
    return _ANY_PREFIX.sub('', raw, count=1)


def _tree(xml):
    # 群里谁都能发消息：带实体声明的一律不解析，避免恶意 XML 撑爆内存
    if '<!DOCTYPE' in xml or '<!ENTITY' in xml:
        return None
    try:
        return ET.fromstring(re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', xml).strip())
    except ET.ParseError:
        return None


def _get(node, path):
    return ' '.join((node.findtext(path) or '').split()) if node is not None else ''


def _cut(text, size=QUOTE_MAX):
    text = ' '.join((text or '').split())
    return text if len(text) <= size else text[:size] + '…'


def _seconds(node, attr, unit=1):
    try:
        n = round(int(node.get(attr) or 0) / unit)
    except (TypeError, ValueError):
        n = 0
    return f' {n}秒' if n > 0 else ''


def _sticker(node):
    """表情的指纹和下载地址。自己刚发的那条还没有地址，没有指纹就是空的。"""
    md5, url = (node.get('md5') or '').lower(), node.get('cdnurl') or ''
    return (md5, url) if re.fullmatch('[0-9a-f]{32}', md5) else ()


def _quoted_sticker(ref):
    body = strip_sender(ref.findtext('content') or '') if _get(ref, 'type') == '47' else ''
    root = _tree(body) if _XML_HEAD.match(body) else None
    node = root.find('emoji') if root is not None else None
    return _sticker(node) if node is not None else ()


def _quoted(ref):
    kind, body = _get(ref, 'type'), ref.findtext('content') or ''
    if kind in _REF_KIND:
        said = _REF_KIND[kind]
    else:
        said = parse(body).text if _XML_HEAD.match(strip_sender(body)) else strip_sender(body)
    who = _get(ref, 'displayname')
    return f'{who}: {_cut(said)}' if who else _cut(said)


def _number(text):
    return int(text) if text.isdigit() else 0


def _when(text):
    try:
        return datetime.fromisoformat(text).replace(tzinfo=None)
    except ValueError:
        return None


def _record(info, deep=0):
    """<recordinfo> 里的每一条，套着的记录接着拆开。"""
    out = []
    for one in info.findall('datalist/dataitem')[:RECORD_MOST] if info is not None and deep < RECORD_DEEP else ():
        kind, label = _RECORD_KIND.get(one.get('datatype') or '', ('other', '[卡片]'))
        said = ' '.join((one.findtext('datadesc') or '' if kind == 'text' else _get(one, 'datatitle')).split())
        said = f'{label} {said}'.strip()
        out.append({'sender': _get(one, 'sourcename'), 'text': said, 'own': said, 'kind': kind, 'time': _when(_get(one, 'sourcetime')), 'key': _get(one, 'fromnewmsgid'),
                    'md5': _get(one, 'fullmd5').lower(), 'size': _number(_get(one, 'datasize')),
                    'small_md5': _get(one, 'thumbfullmd5').lower(), 'small_size': _number(_get(one, 'thumbsize')), 'to': _get(one, 'refermsgitem/svrid'), 'quote': _cut(one.findtext('refermsgitem/referdesc') or '')})
        if kind == 'merge':
            out += _record(one.find('.//recordinfo') if one.find('.//recordinfo') is not None else _tree(one.findtext('.//recorditem') or ''), deep + 1)
    return out[:RECORD_MOST]


def _app(app):
    kind, title = _get(app, 'type'), _get(app, 'title')
    if kind == '57':
        ref = app.find('refermsg')
        kind = _get(ref, 'type')
        inside = kind in ('3', '34', '43') or kind == '49' and parse(strip_sender(ref.findtext('content') or '')).kind in THINGS
        return Parsed('quote', app.findtext('title') or '', _quoted(ref) if ref is not None else '', _get(ref, 'chatusr'),
                      _quoted_sticker(ref) if ref is not None else (), _get(ref, 'svrid') if inside else '')
    if kind == '62':
        return Parsed('pat', title or '拍了拍', pat=(_get(app, 'patinfo/fromusername'), _get(app, 'patinfo/pattedusername')))
    if kind in _APP_LABEL:
        # 红包、转账只留名目：正文里的收款链接不能进模型，更不能被它念出来
        more = '' if kind in ('2000', '2001') else (title or _get(app, 'des'))
        inside = app.find('recorditem') if kind == '19' else None
        info = None if inside is None else inside.find('recordinfo') if inside.find('recordinfo') is not None else _tree(inside.text or '')
        return Parsed(_APP_KIND.get(kind, 'other'), f'[{_APP_LABEL[kind]}] {_cut(more)}'.strip(), record=tuple(_record(info)),
                      card=(f"聊天记录{title}{_get(app, 'des')}", title) if kind == '19' and title else (),
                      file=(_get(app, 'md5').lower(), _number(_get(app, 'appattach/totallen'))) if _APP_KIND.get(kind) == 'file' else ())
    url = _get(app, 'url').split('&chksm=')[0]
    if url:
        return Parsed('link', f'[链接] {_cut(title)} {url[:400]}'.strip())
    return Parsed('other', f'[卡片] {_cut(title)}'.strip())


def _joined(root):
    """新进群的是谁。别人拉进来的写在 names 那一栏，自己扫码进来的写在 adder。"""
    if '群聊' not in (root.findtext('.//content_template/template') or ''):
        return ()
    links = {link.get('name'): link for link in root.iter('link')}
    link = next((links[n] for n in ('names', 'adder') if n in links), ())
    return tuple((_get(m, 'username'), _get(m, 'nickname')) for m in (link.iter('member') if len(link) else ()))


def _puller(root):
    if '邀请你' not in (root.findtext('.//content_template/template') or ''):
        return ''
    return next((_get(m, 'username') for link in root.iter('link') if link.get('name') == 'username' for m in link.iter('member')), '')


def _system(root):
    if root.find('revokemsg') is not None:
        return _get(root, 'revokemsg/content') or _get(root, 'revokemsg/replacemsg') or '撤回了一条消息'
    tpl = root.find('.//content_template')
    if tpl is None:
        return _cut(' '.join(root.itertext())) or '[系统消息]'
    said = tpl.findtext('template') or ''
    for link in tpl.iter('link'):
        names = [n for n in (_get(m, 'nickname') for m in link.iter('member')) if n]
        shown = '、'.join(names) or _get(link, 'plain') or _get(link, 'title')
        # 欢迎语按英文双引号取新人的名字，这里保持微信原来的写法
        said = re.sub(r'"?\$%s\$"?' % re.escape(link.get('name') or ''), lambda _: f'"{shown}"', said)
    return ' '.join(said.split())


def parse(raw, sender_wxid='', plain=False):
    """整理一条消息。``plain``：库里标明是文本，就算长得像 XML 也不拆。"""
    body = strip_sender(raw, sender_wxid)
    if plain or not _XML_HEAD.match(body):
        return Parsed('text', body.strip())
    root = _tree(body)
    if root is None:
        # 解析不了（截断、格式怪）：按标签认个大概，绝不把原文放出去
        for tag, kind, word in (('<img', 'image', '[图片]'), ('<emoji', 'emotion', '[表情]'),
                                ('<videomsg', 'video', '[视频]'), ('<voicemsg', 'voice', '[语音]')):
            if tag in body:
                return Parsed(kind, word)
        title = re.search(r'<title>(?:<!\[CDATA\[)?([^<\]]+)', body)
        return Parsed('other', f'[卡片] {_cut(title.group(1))}' if title else '[未识别的消息]')
    if root.tag == 'sysmsg':
        return Parsed('system', _system(root), joined=_joined(root), puller=_puller(root))
    if root.find('img') is not None:
        return Parsed('image', '[图片]', file=((root.find('img').get('md5') or '').lower(), _number(root.find('img').get('length') or '')))
    if root.find('emoji') is not None:
        return Parsed('emotion', '[表情]', sticker=_sticker(root.find('emoji')))
    if root.find('videomsg') is not None:
        clip = root.find('videomsg')
        return Parsed('video', f"[视频{_seconds(clip, 'playlength')}]", file=((clip.get('md5') or '').lower(), _number(clip.get('length') or '')))
    if root.find('voicemsg') is not None:
        return Parsed('voice', f"[语音{_seconds(root.find('voicemsg'), 'voicelength', 1000)}]")
    if root.find('location') is not None:
        return Parsed('other', f"[位置] {root.find('location').get('poiname') or ''}".strip())
    app = root if root.tag == 'appmsg' else root.find('appmsg')
    if app is not None:
        return _app(app)
    return Parsed('other', '[名片]' if root.get('nickname') else '[未识别的消息]')


def clean_stored(content):
    """整理以前存下的记忆（带前缀和 XML 的那批）。已经干净的原样返回。"""
    content = str(content or '')
    body = strip_sender(content)
    return parse(body).full if _XML_HEAD.match(body) else body
