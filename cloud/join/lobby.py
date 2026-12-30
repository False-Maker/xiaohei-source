"""只服务一份邀请。Windows 只上传微信绑定码图片和状态，不传登录资料。"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import socketserver
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROUTE = '/xh-join/'
DAY = 86400


class Lobby:
    def __init__(self, config, issued, used):
        self.config, self.issued, self.used = config, issued, used
        self.signal = threading.Condition()
        self.state, self.image, self.ticket = 'waiting', '', ''
        self.want = self.last = self.keep = self.renew = self.next = 0

    def until(self):
        try:
            return int(self.issued.read_text().strip()) + DAY
        except FileNotFoundError:
            return 0

    def role(self, auth):
        if not re.fullmatch(r'Bearer [A-Za-z0-9_-]{43}', auth):
            return None
        digest = hashlib.sha256(auth[7:].encode('ascii')).hexdigest()
        for role in ('guest', 'worker'):
            if hmac.compare_digest(self.config[role], digest):
                return role

    def closed(self, now, until):
        if self.used.exists():
            return 'used'
        if until and now >= until:
            return 'expired'

    def guest(self, op):
        if op not in ('open', 'peek'):
            raise ValueError
        with self.signal:
            now, until = time.time(), self.until()
            closed = self.closed(now, until)
            if closed:
                self.image = ''
                return dict(state=closed)
            if not until:
                return dict(state='inactive', connected=self.last > now - 45)
            res = dict(until=until, life=int(until-now), name=self.config['name'], connected=self.last > now - 45)
            if op == 'open':
                self.want = now + 12
                self.signal.notify_all()
            if self.state == 'ready' and self.renew > now:
                if op == 'open':
                    res.update(png=self.image, seconds=int(self.renew - now))
                return dict(res, state='ready')
            if now >= self.keep:
                self.image = ''
                return dict(res, state='waiting' if res['connected'] else 'offline')
            return dict(res, state='waiting' if self.state == 'ready' else self.state)

    def worker(self, msg):
        op = msg['op']
        with self.signal:
            now, until = time.time(), self.until()
            self.last = now
            if self.closed(now, until):
                return dict(action='stop')
            if op == 'bound':
                self.used.touch(mode=0o600, exist_ok=True)
                self.image, self.ticket = '', ''
                self.signal.notify_all()
                return dict(action='stop')
            if op == 'poll':
                # 只有浏览器停留在前台，才唤醒 Windows。空闲时长轮询。
                end = time.monotonic() + 20
                while True:
                    now, until = time.time(), self.until()
                    if self.closed(now, until):
                        return dict(action='stop')
                    if until and self.want > now and now >= max(self.next, self.keep):
                        self.want, self.next, self.keep = 0, now + 12, now + 30
                        self.state, self.image = 'waiting', ''
                        self.ticket = secrets.token_urlsafe(20)
                        return dict(action='issue', ticket=self.ticket, until=until)
                    left = end - time.monotonic()
                    if left <= 0:
                        return dict(action='wait', until=until)
                    self.signal.wait(min(left, 2))
            if not self.ticket or msg.get('ticket') != self.ticket or not until:
                return dict(action='cancel')
            if op == 'ready':
                data, stamp = msg['png'], int(msg['at'])
                if (not isinstance(data, str) or not now - 90 < stamp < now + 10 or
                        not base64.b64decode(data, validate=True).startswith(b'\x89PNG\r\n\x1a\n')):
                    raise ValueError
                self.image, self.state = data, 'ready'
                self.renew, self.keep = min(stamp + 117, until), stamp + 155
            elif op in ('confirm', 'manual'):
                self.state, self.keep, self.image = op, now + 150, ''
            elif op == 'check':
                # 微信已确认，先撤下图片，拒绝并发发码，再由 Windows 落本机登录。
                self.state, self.keep, self.image = 'confirm', now + 45, ''
            elif op == 'end':
                self.image, self.ticket = '', ''
                self.state = 'retry' if msg.get('error') else 'waiting'
                self.keep = now + (18 if msg.get('error') else 0)
                self.signal.notify_all()
            else:
                raise ValueError
            return dict(action='ok', until=until)


class Handler(BaseHTTPRequestHandler):
    server_version = 'Join'
    sys_version = ''

    def log_message(self, *args):
        pass

    def reply(self, status, data, html=False):
        raw = data if html else json.dumps(data, separators=(',', ':')).encode()
        self.send_response(status)
        self.send_header('Content-Type', ('text/html' if html else 'application/json') + '; charset=utf-8')
        self.send_header('Cache-Control', 'no-store, private, max-age=0')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Robots-Tag', 'noindex, nofollow, noarchive')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Content-Security-Policy', "default-src 'none'; connect-src 'self'; img-src data:; "
                         "style-src 'unsafe-inline'; script-src 'sha256-" + self.server.script_hash +
                         "'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(raw)

    def do_GET(self):
        if self.path.partition('?')[0] != ROUTE:
            return self.reply(404, {})
        self.reply(200, self.server.html, True)
    do_HEAD = do_GET

    def do_POST(self):
        lobby = self.server.lobby
        role = lobby.role(self.headers.get('Authorization', ''))
        if not role or self.path != ROUTE:
            return self.reply(403, {})
        try:
            n = int(self.headers.get('Content-Length', '0'))
            if n < 2 or n > (128 if role == 'guest' else 65536):
                raise ValueError
            msg = json.loads(self.rfile.read(n))
            if not isinstance(msg, dict):
                raise ValueError
            result = lobby.guest(msg['op']) if role == 'guest' else lobby.worker(msg)
        except (KeyError, ValueError, TypeError, OverflowError, RecursionError):
            return self.reply(400, {})
        self.reply(200, result)


def setup(server, lobby):
    server.lobby = lobby
    server.html = (HERE / 'invite.html').read_bytes()
    script = server.html.split(b'<script>')[1].split(b'</script>')[0]
    server.script_hash = base64.b64encode(hashlib.sha256(script).digest()).decode()
    return server


class Local(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    request_queue_size = 32

    def get_request(self):
        sock, _ = super().get_request()
        sock.settimeout(30)
        return sock, ('local', 0)

    def handle_error(self, request, client_address):
        # 请求中可能含一次性邀请，绝不记录正文或请求头。
        pass


if __name__ == '__main__':
    assert int(os.environ['LISTEN_PID']) == os.getpid() and os.environ['LISTEN_FDS'] == '1'
    cfg = json.loads((HERE / 'public.json').read_text())
    state = Path(os.environ['STATE_DIRECTORY'])
    app = Lobby(cfg, HERE / 'issued', state / ('spent-' + cfg['guest']))
    with Local('', Handler, bind_and_activate=False) as httpd:
        httpd.socket.close()
        httpd.socket = socket.socket(fileno=3)
        setup(httpd, app).serve_forever()
