# -*- coding: utf-8 -*-
"""假的微信那头、假的小助手、假模型。都是真的 HTTP，跑在本机。

图和文件那头（CDN）的加解密照官方包 src 的写法另写一遍，用系统的 openssl 算，不用 ilink.py 自己的，免得两边一起错。
"""
import base64
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace as NS
from urllib.parse import parse_qs, unquote, urlparse

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(HERE)]
sys.path.append(str(HERE.parent / "WXBot-onekey" / "SiverWXbot_plus"))

PRIMARY, SECONDARY, MEMBER_C, MEMBER_D, MEMBER_E = (f"fixture_user_{i}" for i in range(5))
PEOPLE = {PRIMARY: {"who": "主角色", "name": "DemoA", "can": ["全部"]}, SECONDARY: {"who": "乙号", "name": "例乙", "can": ["全部"]},
          MEMBER_D: {"name": "Demo", "can": ["assign", "Win小黑/示例项目甲"]}, MEMBER_C: {"name": "示例丙", "can": ["assign", "Win小黑/示例项目甲"]},
          MEMBER_E: {"name": "示例戊", "can": ["assign", "Mac小黑/示例乙"]}}
TOK = {"甲号": "tok-a", "乙号": "tok-l", "示例丙": "tok-g", "Demo": "tok-k", "示例戊": "tok-f"}
NAMES = {"甲号": PRIMARY, "乙号": SECONDARY, "示例丙": MEMBER_C, "Demo": MEMBER_D, "示例戊": MEMBER_E}


def openssl(data, key, *how):
    return subprocess.run(["openssl", "enc", "-aes-128-ecb", "-K", key.hex(), *how], input=data, capture_output=True, check=True).stdout


class World:
    def __init__(self):
        self.lock = threading.RLock()
        self.queue, self.sent, self.tried = defaultdict(list), [], []      # {token: [消息]}，送到的 [(token, 发给谁, 字, context)]
        self.refuse, self.stale, self.down = set(), set(), False            # 不收的 context；过期的 token；整个断了
        self.scan, self.codes, self.numbers = [], 0, []                      # 扫码状态一条条往外给
        self.notices, self.done, self.asked, self.beats = [], [], [], []
        self.waiting, self.answers, self.given, self.jobs = [], [], [], {}
        self.brain, self.carry = lambda who, text: f"脑子答{who}：{text if isinstance(text, str) else text[0]['text']}", []
        self.places = {"Win小黑": ["示例项目甲", "示例乙"], "Mac小黑": ["example"]}
        self.calls, self.uploads, self.files = [], {}, {}                    # uploads：要传的 {filekey: 说好的}；files：CDN 上的 {编号: 密文}
        self.gets, self.puts, self.bad_get, self.bad_put, self.full = [], [], [], [], False      # bad_*：下几回怎么坏：状态码，或者“断”；full：地址给整个的
        self.no_things = False                                                # 图和文件一概不收
        self.drawn, self.pictures, self.no_upload = [], [], None              # 叫画过的；画图还什么；不给上传地址，回这个
        self.parcels, self.done_jobs, self.new_helper = {}, set(), True       # 传到 Mac 的 {名字: 字节}；收了工的活；小助手改过没有
        self.tickets, self.typing, self.progress, self.listened = {}, [], [], []
        self.progress_ret, self.hear = 0, "录音里说的话"
        self.n = 1000
        world = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass

            def _go(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                u = urlparse(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query, keep_blank_values=True).items()}
                got = world.handle(self, u.path, q, raw)
                if got is None:                                # 自己已经断掉了
                    return
                code, body, head = got if isinstance(got, tuple) else (200, got, {})
                body = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
                try:
                    self.send_response(code)
                    for k, v in head.items():
                        self.send_header(k, v)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass
            do_GET = do_POST = _go
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    # ---- 说话 ----
    def say(self, name, text="", context=None, sender=None, id=None, items=None, ago=0, **more):
        with self.lock:
            self.n += 1
            self.queue[TOK[name]].append({"message_id": id or self.n, "from_user_id": sender or f"{name}@im.wechat", "message_type": 1, "create_time_ms": int((time.time() - ago) * 1000),
                                              "context_token": context or f"ctx-{self.n}", "item_list": items or [{"type": 1, "text_item": {"text": text}}], **more})
            return self.n

    def to(self, name):
        with self.lock:
            return [text for token, _, text, _ in self.sent if token == TOK[name]]

    def handle(self, h, path, q, raw):
        body = json.loads(raw) if raw and (h.headers.get("Content-Type") or "").startswith("application/json") else {}
        if path.startswith("/ilink/"):
            if self.down:
                return 503, {}, {}
            return self.ilink(h, path[len("/ilink/bot/"):], q, body)
        if path.startswith("/cdn"):
            return self.cdn(h, path, q, raw)
        assert h.headers.get("Authorization") == "Bearer 钥匙".encode().decode("latin1") or path == "/peer" or h.headers.get("Authorization") == "Bearer key", path
        return self.helper(path, q, body, h.headers)

    # ---- 图和文件 ----
    def put(self, data, key=None):
        """放一份到 CDN 上，返回编号。key 是空的就不加密。"""
        with self.lock:
            id = f"编号+/={len(self.files)}"
            self.files[id] = openssl(data, key) if key else data
            return id

    def media(self, data, hexed=True):
        """→ 消息里的 media。hexed：钥匙的两种写法。"""
        key = os.urandom(16)
        return {"encrypt_query_param": self.put(data, key), "aes_key": base64.b64encode(key.hex().encode() if hexed else key).decode(), "encrypt_type": 1}

    def file(self, name, data, **how):
        return {"type": 4, "file_item": {"media": self.media(data, **how), "file_name": name, "len": str(len(data))}}

    def image(self, data):
        key = os.urandom(16)
        return {"type": 2, "image_item": {"media": {"encrypt_query_param": self.put(data, key)}, "aeskey": key.hex()}}

    def got(self, item):
        """对方手机上打开看到的：(是哪种, 名字, 字节)。照官方包收的那头解。"""
        one = item.get("image_item") or item.get("file_item") or item["video_item"]
        key = base64.b64decode(one["media"]["aes_key"])
        key = key if len(key) == 16 else bytes.fromhex(key.decode())
        data = self.files[one["media"]["encrypt_query_param"]]
        raw = openssl(data, key, "-d")
        assert one.get("mid_size", len(data)) == len(data) and one.get("len", str(len(raw))) == str(len(raw))
        if item["type"] == 5:
            assert one["video_size"] == len(data) and one["media"]["encrypt_type"] == 1
        return item["type"], one.get("file_name", ""), raw

    def cdn(self, h, path, q, raw):
        id, down = q.get("encrypted_query_param"), path.endswith("/download")
        with self.lock:
            (self.gets if down else self.puts).append(id)
            bad = (self.bad_get if down else self.bad_put)
            bad = bad.pop(0) if bad else None
        if isinstance(bad, int):
            return bad, {}, {"x-error-message": "no"}
        if down:
            data = self.files.get(id)
            if data is None:
                return 404, {}, {}
            if bad:                                        # 说好这么长，给一半就断
                h.send_response(200)
                h.send_header("Content-Length", str(len(data)))
                h.end_headers()
                h.wfile.write(data[:len(data) // 2])
                h.close_connection = True
                h.connection.shutdown(2)
                return None
            return 200, data, {}
        if bad:
            h.close_connection = True
            h.connection.shutdown(2)
            return None
        want = self.uploads[q["filekey"]]
        plain = openssl(raw, bytes.fromhex(want["aeskey"]), "-d")
        if (len(raw), len(plain), hashlib.md5(plain).hexdigest()) != (want["filesize"], want["rawsize"], want["rawfilemd5"]) or h.headers["Content-Type"] != "application/octet-stream":
            return 400, {}, {}
        with self.lock:
            id = f"传的+/={len(self.files)}"
            self.files[id] = raw
        return 200, {}, {"x-encrypted-param": self._ascii(id)}

    def _ascii(self, id):
        """响应头里只能放 ASCII。"""
        new = base64.b64encode(id.encode()).decode()
        self.files[new] = self.files.pop(id)
        return new

    def ilink(self, h, what, q, body):
        token = (h.headers.get("Authorization") or "").removeprefix("Bearer ")
        with self.lock:
            self.calls.append((what, token, body, dict(h.headers)))
        if what == "get_bot_qrcode":
            self.codes += 1
            return {"qrcode": f"q{self.codes}", "qrcode_img_content": f"https://liteapp.weixin.qq.com/q/{self.codes}"}
        if what == "get_qrcode_status":
            self.numbers.append(q.get("verify_code"))
            s = self.scan.pop(0) if self.scan else {"status": "wait"}
            return s() if callable(s) else s
        if token in self.stale:
            return {"errcode": -14, "errmsg": "session timeout"}
        if what == "getupdates":
            at, end = int(body["get_updates_buf"] or 0), time.monotonic() + 0.15
            while time.monotonic() < end and len(self.queue[token]) <= at:
                time.sleep(0.01)
            with self.lock:
                return {"ret": 0, "msgs": self.queue[token][at:], "get_updates_buf": str(len(self.queue[token]))}
        if what == "getconfig":
            return {"ret": 0, "typing_ticket": self.tickets.get(token, "")}
        if what == "sendtyping":
            self.typing.append((token, body))
            return {"ret": 0}
        if what == "sendmessage":
            m = body["msg"]
            with self.lock:
                if m["item_list"][0]["type"] in (11, 12):
                    self.progress.append((token, m))
                    return {"ret": self.progress_ret}
                self.tried.append(m)
                if m.get("context_token") in self.refuse or self.no_things and m["item_list"][0]["type"] != 1:
                    return {"ret": -2, "errmsg": "context expired"}
                self.n += 1
                item = m["item_list"][0]
                self.sent.append((token, m["to_user_id"], (item.get("text_item") or {}).get("text") if item["type"] == 1 else item, m.get("context_token")))
                return {"message_id": self.n}
        if what == "getuploadurl":
            return self.upload(body)
        return {"ret": 0}

    def upload(self, body):
        if self.no_upload:
            return self.no_upload
        with self.lock:
            self.uploads[body["filekey"]] = body
        return {"upload_full_url": f"{self.url}/cdn/upload?encrypted_query_param=p&filekey={body['filekey']}"} if self.full else {"upload_param": "要+/编码"}

    def parcel(self, far, what, args, head):
        """小助手的核对：报了哪件活的，得正在干；改过以后，刚收工的带对钥匙也认。"""
        job = head.get("X-Xiaohei-Job")
        if job and not (job not in self.done_jobs or self.new_helper and head.get("Authorization") == "Bearer key"):
            return 400, {"error": "没做：对不上是哪件活在叫"}, {}
        if what == "look":
            data = Path(args["path"]).read_bytes()
            return {"ok": {"path": args["path"], "name": Path(args["path"]).name, "size": len(data), "step": 1000, "sum": hashlib.sha256(data).hexdigest()}}
        if what == "read":
            return {"ok": base64.b64encode(Path(args["path"]).read_bytes()[args["at"]:args["at"] + 1000]).decode()}
        assert far
        if what == "spot":
            return {"ok": f"/Users/x/Downloads/{args['name']}"}
        with self.lock:
            half = self.parcels.setdefault(args["id"], bytearray())
            if what == "write":
                half[args["at"]:] = base64.b64decode(args["data"])
                return {"ok": True}
            assert hashlib.sha256(half).hexdigest() == args["sum"]
            self.parcels[Path(args["to"]).name] = bytes(self.parcels.pop(args["id"]))
        return {"ok": args["to"]}

    def helper(self, path, q, body, head):
        if path == "/peer" and body["do"] == "parcel":
            return self.parcel(head=head, **body["args"])
        with self.lock:
            if path == "/v1/notices":
                self.beats.append(q.get("beat"))
                return {"items": [n for n in self.notices if n.get("to", "主角色") == q.get("to", "主角色")]}
            if path == "/v1/notices/done":
                self.done += body["ids"]
                self.notices = [n for n in self.notices if n["id"] not in body["ids"]]
                return {"ok": True}
            if path == "/v1/asks":
                return {"items": self.waiting}
            if path == "/v1/asks/answer":
                self.answers.append(body)
                self.waiting = [w for w in self.waiting if w["id"] != body["id"]]
                return {"ok": True}
            if path == "/v1/character":
                return {"text": "# 你是小黑\n直。"}
            if path == "/v1/people":
                return {"people": [{"name": "示例丙", "nick": "示例丙", "id": MEMBER_C, "about": "测试成员。"}, {"name": "示例戊", "nick": "AliasE", "id": MEMBER_E, "about": "测试身份，使用敬语。"}]}
            if path in ("/v1/now", "/v1/memory"):
                return {"text": ""}
            if path == "/v1/make":
                self.drawn.append((body["kind"], body["text"], body.get("shape")))
                return {"attachments": self.pictures} if self.pictures else {"why": "画不了这个"}
            if path == "/v1/listen":
                self.listened.append(base64.b64decode(body["data"], validate=True))
                return {"text": self.hear}
            if path == "/peer":
                return self.peer(body["do"], body["args"])
        if path == "/v1/chat/completions":
            who, said = body["from"]["who"], body["messages"][-1]["content"]
            self.asked.append((who, said))
            return {"choices": [{"message": {"content": self.brain(who, said), **({"attachments": self.carry} if self.carry else {})}}]}
        return 404, {}, {}

    def peer(self, do, args):
        if do == "who":
            return {"ok": [{"name": n, "online": True, "projects": p, **({"me": True} if n == "Win小黑" else {})} for n, p in self.places.items()]}
        if do == "give":
            id = f"j{len(self.given) + 1}"
            self.given.append(args)
            self.jobs[id] = {"id": id, "state": "在干"}
            return {"ok": {"id": id, "state": "在干"}}
        if do == "jobs":
            return {"ok": [self.jobs[args["id"]]] if args.get("id") in self.jobs else []}
        return {"ok": True}


class Call(NS):
    def model_dump(self, **_):
        return vars(self)


class Model:
    """假模型：think(他说的那句, 能用的工具) 给出要回的字，或者 (工具, 参数)。工具用完把结果也给它看。"""

    def __init__(self, think):
        self.think, self.responses, self.seen = think, self, []

    def create(self, model, input, tools=(), **_):
        names = [t.get("name") or t["type"] for t in tools or ()]
        self.seen.append(list(input))  # 回话循环还会往原来的列表里加调用结果
        last = input[-1]
        out = last["output"] if last.get("type") == "function_call_output" else None
        said = self.think(next(i["content"] for i in reversed(input) if i.get("role") == "user"), names, out)
        if isinstance(said, tuple):
            c = Call(type="function_call", name=said[0], arguments=json.dumps(said[1], ensure_ascii=False), call_id=f"c{len(self.seen)}")
            return NS(output=[c], output_text="")
        return NS(output=[Call(type="message", role="assistant", content=said)], output_text=said)
