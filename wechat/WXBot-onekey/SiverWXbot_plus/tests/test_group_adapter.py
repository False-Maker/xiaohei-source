"""群收发回归。所有账号、群、消息和窗口均为测试生成，不连接真实客户端。"""
import logging
from pathlib import Path
import sqlite3
import sys
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import group_adapter as A

ROOM = 'a@chatroom'
OTHER = 'b@chatroom'
ME = 'demo'
LABEL = '示例群'


def row(seq, **kw):
    return dict(dict(local_id=seq, sort_seq=seq, create_time=int(time.time()), shard='sample',
                     type='文本', content='收到', sender_username='guest', key=str(seq)), **kw)


class Reader:
    user = ME
    member = True
    duplicate = False
    label = LABEL

    def __init__(self):
        self.data = {ROOM: [row(1)], OTHER: []}
        self.queries = []

    def get_self_info(self):
        return dict(username=self.user, nick_name='示例账号')

    def _contact_conn(self):
        db = sqlite3.connect(':memory:')
        db.executescript("""
            CREATE TABLE contact(id INTEGER, username TEXT, nick_name TEXT, remark TEXT, alias TEXT);
            CREATE TABLE chat_room(id INTEGER, username TEXT, ext_buffer BLOB, owner TEXT);
            CREATE TABLE chatroom_member(room_id INTEGER, member_id INTEGER);
        """)
        db.executemany("INSERT INTO contact VALUES(?,?,?,?,?)", [
            (1, ME, '示例账号', '', 'tester'), (2, 'guest', '演示成员', '', ''),
            (3, ROOM, self.label, '', ''), (4, OTHER, '第二群', self.label if self.duplicate else '', '')])
        db.executemany("INSERT INTO chat_room VALUES(?,?,NULL,?)", [(3, ROOM, ME), (4, OTHER, ME)])
        db.executemany("INSERT INTO chatroom_member VALUES(?,?)", [(3, 2), (4, 1)])
        if self.member:
            db.execute("INSERT INTO chatroom_member VALUES(3,1)")
        return db

    def get_messages(self, user, limit):
        return list(reversed(self.data[user]))[:limit]

    def get_new_messages(self, user, since_seq):
        self.queries.append(user)
        return [item for item in self.data[user] if item['sort_seq'] > since_seq]


class Listener:
    def __init__(self):
        self._callbacks, self._inflight, self._watermark = {}, {}, {}
        self._wm_lock = threading.Lock()
        self.queue = []

    def add_listener(self, uid, deliver):
        self._callbacks[uid] = [deliver]

    def _dispatch(self, uid, rows):
        for item in rows:
            self.queue.append((self._callbacks[uid][0], dict(item, username=uid)))

    def flush(self):
        while self.queue:
            callback, item = self.queue.pop(0)
            callback(item, self)


class GroupsTest(unittest.TestCase):
    def setUp(self):
        self.stop = self.enterContext(mock.patch.object(A.personal_stop, 'disabled', return_value=False))
        self.db, self.listener = Reader(), Listener()
        self.groups = A.Groups(self.db, ME, {'甲': ROOM, '乙': OTHER})
        self.results = []
        self.callback = lambda item, source, sub: self.results.append((sub.name, item['local_id']))

    def subscribe(self):
        return self.groups.subscribe(self.listener, '甲', self.callback)

    def poll(self):
        self.groups.poll(self.listener)
        self.listener.flush()

    def test_stopped_before_account_read(self):
        self.stop.return_value = True
        reader = mock.Mock()
        with self.assertRaises(RuntimeError):
            A.Groups(reader, ME, {'甲': ROOM})
        reader.get_self_info.assert_not_called()

    def test_wrong_account_invalid_or_duplicate_room(self):
        for rooms in ({}, {'甲': 'friend'}, {'甲': 'filehelper'}, {'甲': ROOM, '乙': ROOM}):
            with self.assertRaises(ValueError):
                A.Groups(self.db, ME, rooms)
        with self.assertRaises(ValueError):
            A.Groups(self.db, 'other', {'甲': ROOM})
        with self.assertRaises(ValueError):
            self.groups.subscribe(self.listener, '丙', self.callback)

    def test_real_mentions_and_receipt_id_do_not_mutate_reader(self):
        make = lambda r, maps: {'content': '测试'}
        reader = NS(_msg_row_to_dict=make)
        db = A.group_reader(reader)
        data = db._msg_row_to_dict({'source': '<atuserlist><![CDATA[demo]]></atuserlist>', 'server_id': 7})
        self.assertEqual((data['at'], data['key']), ((ME,), '7'))
        self.assertIs(reader._msg_row_to_dict, make)

    def test_skip_backlog_self_wrong_group_and_duplicates(self):
        sub = self.subscribe()
        self.db.data[ROOM] += [row(2, create_time=sub.since - 1), row(3, sender_username=ME),
                               row(4, username=OTHER), row(5), row(5), row(6)]
        self.poll()
        self.poll()
        self.assertEqual(self.results, [('甲', 5), ('甲', 6)])
        self.assertEqual(set(self.db.queries), {ROOM})

    def test_wrong_room_cannot_move_the_cursor(self):
        self.subscribe()
        self.db.data[ROOM].append(row(99, username=OTHER))
        self.poll()
        self.db.data[ROOM].append(row(2))
        self.poll()
        self.assertEqual(self.results, [('甲', 2)])

    def test_rename_duplicate_title_and_stop(self):
        sub = self.subscribe()
        self.assertTrue(self.groups.bound(sub, LABEL))
        self.db.label = '改名'
        self.assertFalse(self.groups.bound(sub, LABEL))
        self.assertTrue(self.groups.bound(sub, '改名'))
        self.db.duplicate = True
        self.assertFalse(self.groups.bound(sub, '改名'))
        self.stop.return_value = True
        self.poll()
        self.assertFalse(self.groups.current(sub))
        self.assertFalse(self.db.queries)

    def test_switch_account_before_dispatch(self):
        sub = self.subscribe()
        self.db.data[ROOM].append(row(2))
        self.groups.poll(self.listener)
        self.db.user = 'other'
        self.listener.flush()
        self.assertFalse(self.results)
        self.assertFalse(self.groups.bound(sub, LABEL))

    def test_departure_and_new_registration_invalidate_old_queue(self):
        sub = self.subscribe()
        self.db.data[ROOM].append(row(2))
        self.groups.poll(self.listener)
        self.db.member = False
        self.groups.poll(self.listener)
        self.assertFalse(self.groups.current(sub))
        with self.assertRaises(ValueError):
            self.subscribe()
        self.db.member = True
        self.subscribe()
        self.db.data[ROOM].append(row(3))
        self.poll()
        self.assertEqual(self.results, [('甲', 3)])

    def test_one_group_failure_does_not_block_other_group(self):
        self.subscribe()
        self.groups.subscribe(self.listener, '乙', self.callback)
        self.db.data[ROOM].append({})
        self.db.data[OTHER].append(row(2))
        with self.assertLogs(A.LOG, logging.WARNING):
            self.poll()
        self.assertEqual(self.results, [('乙', 2)])
        self.assertNotIn(ROOM, self.groups.active)

    def test_text_receipt_must_be_unique_new_self_and_confirmed(self):
        def check(*rows):
            return A.receipt(rows, ROOM, ME, {('sample', 1)}, 'text', '收到')
        message = row(2, sender_username=ME)
        self.assertTrue(check(message))
        for wrong in (row(1, sender_username=ME), row(3), dict(message, key='0'),
                      dict(message, content='别的'), dict(message, username=OTHER)):
            self.assertFalse(check(wrong))
        self.assertFalse(check(message, row(3, sender_username=ME)))

    def test_file_receipt_checks_full_filename_and_finished_upload(self):
        xml = '<msg><appmsg><type>6</type><title>说明.txt</title></appmsg></msg>'
        entry = row(4, content=xml, sender_username=ME, type='文件/链接/卡片')
        def check(item, name):
            return A.receipt([item], ROOM, ME, set(), 'file', name)
        self.assertTrue(check(entry, '说明.txt'))
        self.assertFalse(check(entry, '明.txt'))
        self.assertFalse(check(dict(entry, content=xml.replace('>6<', '>74<')), '说明.txt'))


if __name__ == '__main__':
    unittest.main()
