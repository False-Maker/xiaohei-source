"""隔离回归测试。只使用临时目录和假身份，不联系微信。"""
import base64
import hashlib
import importlib.util
import json
import os
import secrets
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import lobby


def rnd():
    return secrets.token_urlsafe(32)


def fp(s):
    return hashlib.sha256(s.encode()).hexdigest()


class Invite(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.home = Path(work.name)
        self.guest, self.worker = rnd(), rnd()
        self.cfg = dict(guest=fp(self.guest), worker=fp(self.worker), name='测试')
        self.start = self.home / 'issued'
        self.spent = self.home / 'used'
        self.site = lobby.Lobby(self.cfg, self.start, self.spent)
        self.start.write_text(str(int(time.time())))
        self.img = base64.b64encode(b'\x89PNG\r\n\x1a\nunit-test').decode()

    def issue(self):
        self.site.guest('open')
        r = self.site.worker({'op': 'poll'})
        self.assertEqual(r['action'], 'issue')
        return r['ticket']

    def test_scope(self):
        self.assertIsNone(self.site.role('Bearer '+rnd()))
        self.assertIsNone(self.site.role(''))
        self.assertEqual(self.site.role('Bearer '+self.guest), 'guest')
        self.assertEqual(self.site.role('Bearer '+self.worker), 'worker')
        for action in ['poll','ready','bound','check','confirm']:
            with self.assertRaises(ValueError):
                self.site.guest(action)
        self.assertFalse(self.spent.exists())

    def test_peek(self):
        self.site.guest('peek')
        self.assertEqual(self.site.want, 0)
        self.start.unlink()
        self.assertEqual(self.site.guest('open')['state'],'inactive')
        self.assertEqual(self.site.want, 0)

    def test_screen(self):
        key = self.issue()
        m = dict(op='ready', ticket=key, at=int(time.time()), png=self.img)
        self.assertEqual(self.site.worker(m)['action'], 'ok')
        for _ in range(3):
            self.assertEqual(self.site.guest('open')['png'], self.img)
        self.assertNotIn('png',self.site.guest('peek'))
        self.site.worker(dict(op='confirm',ticket=key))
        self.assertNotIn('png', self.site.guest('open'))
        self.site.worker(dict(op='check',ticket=key))
        self.site.worker(dict(op='bound'))
        for s in [self.site,lobby.Lobby(self.cfg,self.start,self.spent)]:
            self.assertEqual(s.guest('open'), {'state':'used'})
            self.assertEqual(s.worker(m)['action'],'stop')

    def test_expire(self):
        t = self.issue()
        self.start.write_text(str(int(time.time()) - 86400))
        self.assertEqual(self.site.guest('open'), dict(state='expired'))
        self.assertEqual(self.site.worker(dict(op='check', ticket=t)), dict(action='stop'))

    def test_reissue(self):
        first = self.issue()
        self.site.worker(dict(op='end', ticket=first))
        self.site.next=0
        new = self.issue()
        self.assertNotEqual(first,new)
        self.assertEqual(self.site.worker(dict(op='check',ticket=first))['action'],'cancel')
        with self.assertRaises(ValueError):
            self.site.worker(dict(op='ready',ticket=new, png=self.img,at=int(time.time())-130))

    def test_single(self):
        r = []
        def ask():
            r.append(self.site.worker({'op':'poll'})['action'])
        waiters = [threading.Thread(target=ask) for i in range(3)]
        for th in waiters:
            th.start()
        self.site.guest('open')
        for i in range(50):
            if r:
                break
            time.sleep(.01)
        self.site.worker(dict(op='bound'))
        for th in waiters:
            th.join(1)
        self.assertEqual(sorted(r), ['issue','stop','stop'])


@unittest.skipUnless(os.environ.get('JOIN_SCAN_SOURCE'), '可指定本地脱敏版 scan.py')
class Worker(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        root = Path(t.name)
        self.root = root
        self.to = root/'登录'/'测试.json'
        self.to.parent.mkdir()
        self.other = self.to.with_name('参照.json')
        self.other.write_text(json.dumps(dict(user='existing',bot='other')))
        self.people = {k:dict(name=v,can=['assign','Win小黑/示例项目甲']) for k,v in [('A','参照'),('B','测试')]}
        self.brain = root/'config.json'
        self.brain.write_text(json.dumps(dict(people=self.people)))
        def put(p,d):
            p.write_text(json.dumps(d))
        stub = types.SimpleNamespace
        self.events = []
        self.link = stub(send=lambda op, **fields:self.events.append(op))
        self.net = stub(home='https://test.invalid',code=lambda: ('nonce','demo'))
        self.answer = dict(status='confirmed',ilink_user_id='member',ilink_bot_id='bot',bot_token='dummy')
        self.net.scanned = lambda *args: self.answer
        fake = dict(agent_core=stub(write_json=put,__file__=str(root/'a.py')),agent_tasks=stub(),
                    ilink=stub(Refused=ValueError,Offline=ConnectionError),clawbot=stub(HOME=root))
        with patch.dict(sys.modules,fake),patch.object(sys,'path',list(sys.path)):
            spec = importlib.util.spec_from_file_location('scan',os.environ['JOIN_SCAN_SOURCE'])
            scan = importlib.util.module_from_spec(spec)
            sys.modules['scan'] = scan
            spec.loader.exec_module(scan)
            scan.BRAIN = self.brain
            scan.draw = lambda _, n, p: p.write_bytes(b'fake')
            import join_clawbot as w
            w.HERE = root
            self.w = w
        self.cfg = dict(name='测试',reference='参照',limit=time.time()+500,
                        expected=w.fingerprint('测试','参照'))
        self.item = w.Once(self.cfg,self.link,time.time()+400,self.net)

    def test_can_bind(self):
        self.assertTrue(self.item.run())
        self.assertEqual(self.events, ['ready','check'])
        self.assertEqual(json.loads(self.to.read_text())['user'],'member')
        self.assertEqual(self.to.stat().st_mode & 0o777,0o600)
        self.assertFalse(self.w.eligible(self.cfg))

    def test_mac_project(self):
        project = 'Mac小黑/测试'
        self.people['B']['can'] = [project, 'assign']
        self.brain.write_text(json.dumps(dict(people=self.people)))
        self.w.prep('测试', project)
        cfg = json.loads((self.root/'local.json').read_text())
        self.assertTrue(self.w.eligible(cfg))
        self.assertTrue(self.w.Once(cfg, self.link, time.time()+400, self.net).run())
        self.assertFalse(self.w.eligible(cfg))

    def test_mac_scope(self):
        project = 'Mac小黑/测试'
        for can in [['assign', 'Mac小黑/其他'], ['assign', 'Win小黑/测试'],
                    ['assign', project, 'Mac小黑/其他'], [project], ['assign', '*']]:
            self.people['B']['can'] = can
            self.brain.write_text(json.dumps(dict(people=self.people)))
            with self.assertRaises(ValueError):
                self.w.prep('测试', project)
        self.assertFalse((self.root/'local.json').exists())

    def test_worker_route(self):
        (self.root/'worker.key').write_text(rnd())
        with patch.object(self.w.ilink,'Net',create=True) as net, patch.object(self.w.requests,'Session') as session:
            client = self.w.Link()
            post = session.return_value.post
            reply = MagicMock(status_code=200)
            reply.json.return_value = dict(action='wait')
            post.return_value.__enter__.return_value = reply
            proxy = net.return_value.proxy
            proxy.return_value = 'http://proxy.invalid:8080'
            self.assertFalse(client.s.trust_env)
            self.assertEqual(client.post('poll')['action'],'wait')
            self.assertEqual(post.call_args.kwargs['proxies'],{'https':proxy.return_value})
            self.assertFalse(post.call_args.kwargs['allow_redirects'])
            proxy.return_value = 'http://user@proxy.invalid:8080'
            with self.assertRaises(ValueError):
                client.post('poll')
            post.assert_called_once()

    def test_collision(self):
        self.answer.update(ilink_user_id='existing')
        self.assertFalse(self.item.run())
        self.assertFalse(self.to.exists())

    def test_old_bot(self):
        self.answer.update(ilink_bot_id='other')
        self.assertFalse(self.item.run())
        self.assertFalse(self.to.exists())

    def test_revoked(self):
        self.item.until=time.time()-1
        self.assertFalse(self.item._bind(self.answer)[0])
        self.assertFalse(self.to.exists())

    def test_race(self):
        self.link.send=lambda op, **kw: self.to.write_text('original') if op=='check' else None
        self.assertFalse(self.item.run())
        self.assertEqual(self.to.read_text(),'original')

    def test_concurrent_bot(self):
        def concurrent(op, **kw):
            if op=='check':
                self.other.write_text(json.dumps(dict(user='different',bot='bot')))
        self.link.send=concurrent
        self.assertFalse(self.item.run())
        self.assertFalse(self.to.exists())

    def test_grants(self):
        for extra in [dict(who='a'),dict(can=['全部']),dict(can=['assign','Win小黑/项目'])]:
            self.people['B'].update(extra)
            self.brain.write_text(json.dumps(dict(people=self.people)))
            with self.assertRaises(ValueError):
                self.w.eligible(self.cfg)
        self.assertFalse(self.to.exists())


if __name__ == '__main__':
    unittest.main()
