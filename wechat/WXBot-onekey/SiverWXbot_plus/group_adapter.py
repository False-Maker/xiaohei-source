"""Windows 群适配的收件与核对规则。只使用调用方已授权的读取对象。"""
from contextlib import closing
from copy import copy
from dataclasses import dataclass
from pathlib import Path
import logging
import re
import threading
import time

import group_people
import personal_stop
import wx_content

LOG = logging.getLogger(__name__)
INTERVAL = 0.5


def group_reader(reader):
    """保留 SDK 已经解析的内容。只在独立副本上补齐真提及和服务器消息号。"""
    make = getattr(reader, '_msg_row_to_dict', None)
    if make is None:
        return reader  # 读取端已经提供 at、key 字段

    def convert(row, maps=None):
        data = make(row, maps)
        source = row['source']
        if not isinstance(source, str):
            source = reader._friendly_content(source or b'', '')
        return dict(data, at=group_people.at_ids(source), key=str(row['server_id'] or ''))

    db = copy(reader)
    if db is reader:
        raise ValueError('需要独立的群读取对象')
    db._msg_row_to_dict = convert
    return db


def file_receipt(content, name):
    root = wx_content._tree(content)
    if root is None:
        return False
    if root.tag == 'title':
        return root.text == name
    app = root if root.tag == 'appmsg' else root.find('appmsg')
    return (app is not None and app.findtext('type') == '6'
            and len(app.findall('title')) == 1 and app.findtext('title') == name)


KINDS = {'text': {'文本'}, 'image': {'图片'}, 'file': {'文件/链接/卡片'},
         'video': {'视频', '小视频'}, 'sticker': {'动画表情', '表情', '图片'}}


def receipt(rows, uid, me, before, kind, value):
    """只确认目标群中本账号新出现且带服务器编号的唯一记录。"""
    found = []
    for row in rows:
        item = (row.get('shard'), row['local_id'])
        if (item in before or row.get('username', uid) != uid or row.get('sender_username') != me
                or row.get('type') not in KINDS[kind] or row.get('key') in ('', None, '0', 0)):
            continue
        body = wx_content.strip_sender(row.get('content') or '', me)
        if kind == 'text' and body.replace('\r\n', '\n') != value.replace('\r\n', '\n'):
            continue
        if kind == 'file' and not file_receipt(body, Path(value).name):
            continue
        found.append(item)
    return len(found) == 1


@dataclass(frozen=True)
class Subscription:
    name: str
    uid: str
    since: int
    edge: int
    callback: object


class Groups:
    """只轮询显式选择且仍在群的会话。每个订阅有独立的开始时间与序号。"""

    def __init__(self, reader, account, rooms):
        if personal_stop.disabled():
            raise RuntimeError(personal_stop.STOPPED)
        if (not isinstance(account, str) or not account.strip() or not isinstance(rooms, dict) or not rooms
                or not all(isinstance(k, str) and k.strip() and isinstance(v, str)
                           and re.fullmatch(r'[\w-]{1,100}@chatroom', v) for k, v in rooms.items())
                or len(set(rooms.values())) != len(rooms)):
            raise ValueError('需要当前账号和不重复的群名、群编号')
        self.rooms = rooms.copy()
        self.reader = reader
        self.db = group_reader(reader)
        self.me = account
        self.lock = threading.RLock()
        self.active = {}
        info = self.reader.get_self_info()
        if info.get('username') != account:
            raise ValueError('当前账号与授权账号不符')
        self.nickname = info.get('nick_name') or account

    def online(self):
        return not personal_stop.disabled() and self.reader.get_self_info().get('username') == self.me

    def title(self, uid, *, unique=False):
        """按群号查本账号是否仍是成员。发送还须排除同名群、好友和备注。"""
        if uid not in self.rooms.values() or not self.online():
            return ''
        with closing(self.db._contact_conn()) as c:
            rows = c.execute(
                'SELECT g.nick_name FROM contact g JOIN chatroom_member m ON g.id=m.room_id '
                'JOIN contact u ON u.id=m.member_id WHERE g.username=? AND u.username=?',
                (uid, self.me)).fetchall()
            if len(rows) != 1 or not rows[0][0]:
                return ''
            name = rows[0][0]
            if unique:
                ids = {r[0] for r in c.execute(
                    'SELECT username FROM contact WHERE nick_name=? OR remark=?', (name, name))}
                if ids != {uid} or name == '微信' or name.strip() != name:
                    return ''
            return name

    def current(self, sub):
        with self.lock:
            return sub is not None and self.active.get(sub.uid) is sub

    def bound(self, sub, title):
        return bool(title and self.current(sub) and self.title(sub.uid, unique=True) == title
                    and self.current(sub))

    def drop(self, listener, uid, expected=None):
        with self.lock:
            if expected is not None and self.active.get(uid) is not expected:
                return
            self.active.pop(uid, None)
            listener._callbacks.pop(uid, None)

    def subscribe(self, listener, name, callback):
        uid = self.rooms.get(name)
        if not uid or not callable(callback) or not self.title(uid):
            raise ValueError('群未获准、成员关系无法核实或回调无效')
        with self.lock:
            if uid in self.active:
                if self.active[uid].callback != callback:
                    raise ValueError('群已注册其他回调')
                return self.active[uid]
            latest = self.db.get_messages(uid, limit=1)
            if latest and latest[0].get('username', uid) != uid:
                raise ValueError('起点与当前群不符')
            edge = int(latest[0]['sort_seq']) if latest else 0
            edge = max(edge, listener._watermark.get(uid, 0), listener._inflight.get(uid, 0))
            sub = Subscription(name, uid, int(time.time()), edge, callback)

            def deliver(row, source):
                try:
                    if (source is listener and self.current(sub) and row.get('username') == uid
                            and self.title(uid) and self.current(sub)):
                        callback(row, source, sub)
                except Exception as exc:
                    # 回调可能已经发过消息，不能因为异常重复派发。日志不带消息原文。
                    LOG.warning('群回调失败，未重试 (%s)', type(exc).__name__)

            listener._watermark[uid] = edge
            listener.add_listener(uid, deliver)
            self.active[uid] = sub
            return sub

    def poll(self, listener):
        """SDK 分群排队前核对来源。底层派发会重写 username，不能等回调再查。"""
        with self.lock:
            subscriptions = tuple(self.active.values())
        for sub in subscriptions:
            uid = sub.uid
            try:
                if not self.current(sub):
                    continue
                if not self.title(uid):
                    self.drop(listener, uid, sub)
                    continue
                since = max(sub.edge, listener._watermark.get(uid, 0), listener._inflight.get(uid, 0))
                batch = [row for row in self.db.get_new_messages(uid, since_seq=since)
                         if row.get('username', uid) == uid]
                if not batch:
                    continue
                last = max(int(row['sort_seq']) for row in batch)
                seen, pending = set(), []
                for row in sorted(batch, key=lambda item: int(item['sort_seq'])):
                    key = (row.get('shard'), row['local_id'])
                    if (int(row['sort_seq']) <= since
                            or (row.get('create_time') or 0) < sub.since or key in seen
                            or row.get('sender_username') == self.me):
                        continue
                    pending.append(dict(row))
                    seen.add(key)
                with self.lock:
                    if not self.current(sub):
                        continue
                    with listener._wm_lock:
                        if last <= listener._inflight.get(uid, 0):
                            continue
                        listener._inflight[uid] = last
                    if pending:
                        listener._dispatch(uid, pending)
            except Exception as exc:
                # 一组失效不牵连其它组。恢复后需显式重新注册，避免补发期间的消息。
                self.drop(listener, uid, sub)
                LOG.warning('已暂停一个群的订阅 (%s)', type(exc).__name__)
