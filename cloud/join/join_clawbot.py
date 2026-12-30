"""WSL 临时邀请。只给本机预先指定的单项目成员出码，使用微信原来的扫码程序。"""
import base64
import fcntl
import hashlib
import json
import logging
import os
import re
import secrets
import signal
import sys
import time
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
INSTALL = Path.home() / 'projects' / 'xiaohei-clawbot'
sys.path.insert(0, str(INSTALL))
import clawbot
import scan
import ilink

URL = os.environ.get('XIAOHEI_JOIN_URL', 'https://join.example.invalid/xh-join/').rstrip('/') + '/'
LIMIT = 86400
HOME = clawbot.HOME


def fingerprint(name, reference):
    people = json.loads(scan.BRAIN.read_text())['people']
    def only(who):
        match = [(w, p) for w, p in people.items()
                 if p.get('name', '').casefold() == who.casefold()]
        if len(match) != 1:
            raise ValueError('称呼不唯一')
        w, p = match[0]
        if not w or p.get('who') or p['name'] != who:
            raise ValueError('身份不符')
        return w, p.get('can', [])
    member, rights = only(name)
    if reference == 'Mac小黑/' + name:
        # 新开的个人项目没有权限参照者，按本机预先指定的同名项目逐项核对。
        other, same = reference, ['assign', reference]
    else:
        other, same = only(reference)
        if sorted(same) != sorted(['assign', os.environ.get('XIAOHEI_JOIN_PROJECT', 'Win小黑/示例项目甲')]):
            raise ValueError('参照权限不符')
    if member == other or sorted(rights) != sorted(same):
        raise ValueError('只支持指定的单项目成员')
    return hashlib.sha256(json.dumps([member, other, sorted(rights)]).encode()).hexdigest()


def login(name):
    return HOME / '登录' / (name + '.json')


def eligible(cfg):
    return (not os.path.lexists(login(cfg['name'])) and
            fingerprint(cfg['name'], cfg['reference']) == cfg['expected'] and
            time.time() < cfg['limit'])


def prep(name, reference):
    if not re.fullmatch(r'[\w·-]{1,20}', name):
        raise ValueError('称呼不合适')
    config = dict(name=name, reference=reference, expected=fingerprint(name, reference),
                  limit=int(time.time()) + LIMIT + 7200)
    if not eligible(config):
        raise ValueError('已有绑定')
    with (HERE / 'local.json').open('x') as f:
        json.dump(config, f)
    print('已固定名额和项目权限，未出码。')


class Link:
    def __init__(self):
        key = (HERE / 'worker.key').read_text().strip()
        if not re.fullmatch(r'[a-zA-Z0-9_-]{43}', key):
            raise ValueError('邀请配置不完整')
        self.s = requests.Session()
        self.s.trust_env = False
        # 沿用官方客户端读取的 Windows 线路，不加载环境里的账号或凭据。
        self.route = ilink.Net()
        self.s.headers['Authorization'] = 'Bearer ' + key
        self.ticket = ''

    def post(self, op, **fields):
        proxy = self.route.proxy()
        if '@' in proxy:
            raise ValueError('邀请线路不使用代理凭据')
        with self.s.post(URL, json=dict(op=op, ticket=self.ticket, **fields),
                         proxies={'https': proxy} if proxy else {},
                         allow_redirects=False, timeout=(5, 28 if op == 'poll' else 7)) as r:
            if r.status_code != 200:
                raise OSError('入口暂时未就绪')
            return r.json()

    def send(self, op, **fields):
        if self.post(op, **fields).get('action') != 'ok':
            raise OSError('邀请已停用')


class Once(scan.Scan):
    """复用 Scan 的微信确认流程。即使有人另开了出码命令，也不覆盖已有登录。"""
    def __init__(self, cfg, link, until, net):
        self.cfg, self.link, self.until = cfg, link, until
        super().__init__(HOME, net, cfg['name'], send=self.publish, folder=HERE / 'tmp')

    def publish(self, png):
        self.link.send('ready', png=base64.b64encode(png.read_bytes()).decode(), at=self.started)
        return '只在本人邀请页展示'

    def _show(self, n):
        if n != 1 or time.time() >= self.until or not eligible(self.cfg):
            raise ValueError('已停止')
        self.started = int(time.time())
        return super()._show(n)

    def note(self, say, **fields):
        super().note(say, **fields)
        if not fields.get('done'):
            if '等 TA 在手机上点确认' in say:
                self.link.send('confirm')
            elif '手机上显示了一串数字' in say:
                self.link.send('manual')

    def _in_use(self, r):
        for f in self.file.parent.glob('*.json'):
            other = json.loads(f.read_text())
            if other['bot'] == r.get('ilink_bot_id') or other['user'] == r.get('ilink_user_id'):
                return True
        return False

    def _bind(self, r):
        if time.time() >= self.until or not eligible(self.cfg):
            return False, '该邀请已结束'
        if self._in_use(r):
            return False, '这个微信已绑定'
        self.link.send('check')
        # 原程序仍在真实登录目录逐个核对微信身份。通过后才原子安装，绝不覆盖。
        target = self.file
        self.file = target.with_name('.join-' + secrets.token_hex(12) + '.tmp')
        try:
            ok, say = super()._bind(r)
            if not ok:
                return False, say
            if time.time() >= self.until or not eligible(self.cfg):
                return False, '该邀请已结束'
            # 等云端确认期间，别的名额可能已经完成绑定。
            if self._in_use(r):
                return False, '这个微信已绑定'
            os.link(self.file, target)
            (HERE / 'used').touch(mode=0o600)
            return True, say
        finally:
            self.file.unlink(missing_ok=True)
            self.file = target


def busy(name):
    sheet = HOME / '出码' / (name + '.json')
    old = json.loads(sheet.read_text()) if sheet.exists() else {}
    return (not old.get('done', True) and clawbot.alive(old.get('pid'))
            or sheet.with_suffix('.数字').exists())


def serve(cfg, link):
    scan.CODES = 1  # 一次只出一张，网页仍然打开时才继续
    wait_reported = False
    while time.time() < cfg['limit']:
        try:
            if (HERE / 'used').exists() or login(cfg['name']).exists():
                (HERE / 'used').touch(mode=0o600)
                link.post('bound')
                return
            if not eligible(cfg):
                return
            msg = link.post('poll')
            if msg['action'] == 'stop':
                return
            if msg['action'] == 'wait' and not wait_reported:
                print('邀请入口已返回 wait', flush=True)
                wait_reported = True
            if msg['action'] != 'issue':
                continue
            link.ticket = msg['ticket']
            until = min(int(msg['until']), cfg['limit'])
            left = until - time.time()
            if not 0 < left <= LIMIT + 15 or busy(cfg['name']) or not eligible(cfg):
                link.send('end', error=True)
                continue
            scan.WHOLE = min(360, left)
            item = Once(cfg, link, until, ilink.Net())
            if not item.run():
                link.send('end', error='过期' not in item.now.get('say', ''))
        except (OSError, ValueError, KeyError, requests.RequestException):
            time.sleep(5)


def main():
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    if sys.argv[1:2] == ['prepare'] and len(sys.argv) == 4:
        prep(*sys.argv[2:])
        return
    if sys.argv[1:] != ['run']:
        raise ValueError
    with (HERE / 'lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        serve(json.loads((HERE / 'local.json').read_text()), Link())


if __name__ == '__main__':
    try:
        main()
    except Exception as err:
        sys.exit('邀请程序未启动或已暂停 ' + type(err).__name__)
