# -*- coding: utf-8 -*-
"""官方私聊 Mac 交件。临时目录、假任务、假绑定；收件测试用纯内存发送器，不起线程。"""
import json
import os
import tempfile
import time
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from base import Case, until
from fake import MEMBER_E, MEMBER_C, PEOPLE, TOK
from test_media import docx

import agent_core
import agent_tasks
import hub
import ilink
import job_files
import mac_delivery as mac
import media

JOB = "a041ef"
REPORT = "验收 报告.docx"
WORD = docx("测试用内容")


def mark(code):
    return f"Mac交件：{code}"


class Memory:
    """不接网络：同时代替小助手的派活/查询接口和微信的上传/发送接口。"""
    def __init__(self):
        self.jobs, self.sent, self.uploads = {}, [], []
        self.job, self.failures = JOB, 0

    def peer(self, do, timeout=20, **args):
        if do == "give":
            self.jobs[self.job] = dict(args, id=self.job, state="在干")
            return dict(self.jobs[self.job])
        if do == "jobs":
            return [dict(self.jobs[args["id"]])]
        raise AssertionError(do)

    def upload(self, login, path, kind):
        self.uploads.append((login["user"], Path(path).read_bytes()))
        if self.failures:
            self.failures -= 1
            raise ilink.NotSent("模拟断线")
        return {"encrypt_query_param": str(len(self.uploads))}, len(self.uploads[-1][1]), 0

    def send(self, login, context, item, id):
        self.sent.append((login["user"], context, item))
        return id


class MacDelivery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.net = Path(tmp.name), Memory()
        self.box = self.root / "中转" / "微信交件"
        self.box.mkdir(parents=True, mode=0o700)
        self.enterContext(patch.object(mac, "BOX", self.box))
        self.enterContext(patch.object(agent_tasks.Tasks, "_call", self.net.peer))
        self.conf = self.root / "设置.json"
        self.conf.write_text(json.dumps({"people": PEOPLE, "brain": {"enabled": False}}))
        self.restart()
        for wxid in (MEMBER_E, MEMBER_C):
            chat = self.h.chats[wxid]
            self.bind(chat, wxid, wxid + "-bot")

    def restart(self):
        self.h = hub.Hub(self.root / "家", self.net, self.conf, box=self.root / "收", running=lambda: False)
        self.c = self.h.chats[MEMBER_E]

    def bind(self, chat, user, bot):
        agent_core.write_json(self.h.home / "登录" / f"{chat.name}.json", {"bot": bot, "user": user, "token": "假"})
        chat.login()
        chat.d["context"] = user + "-ctx"
        chat.save()

    def give(self, job=JOB, wxid=MEMBER_E):
        c = self.h.chats[wxid]
        self.net.job = job
        at = datetime.now()
        w = dict(group=c.group, by=c.wxid, by_name=c.name, project="示例乙" if wxid == MEMBER_E else "示例项目甲",
                 to=mac.MAC if wxid == MEMBER_E else "Win小黑", task="制作测试报告", at=at, talk="", after="", look=False,
                 said=[dict(text="做份报告", own="做份报告", kind="text")], reply="我去做。")
        self.assertEqual(self.h.tasks.give(w)[0], agent_tasks.NEW)

    def finish(self, result, job=JOB, **extra):
        self.net.jobs[job].update({"state": "干完", "result": result, **extra})
        self.h.tasks._next = 0
        self.h.check_tasks()

    def file(self, n=1, name=REPORT, data=WORD, job=JOB):
        path = self.box / f"{job}-{n:032x}" / name
        path.parent.mkdir(mode=0o700)
        if data is not None:
            path.write_bytes(data)
        return path

    def texts(self):
        return [item["text_item"]["text"] for _, _, item in self.net.sent if item["type"] == ilink.TEXT]

    def test_word_to_one_private_queue_and_retry(self):
        self.give()
        p = self.file()
        first = mark(p.parent.name)
        self.c.d["closed"] = True
        self.finish(f"{first}\r\n{first}\r\n报告好了。\n发文件：{self.conf}\n细账：\n内部细节")
        out, = self.c.d["out"]
        text, part = out["parts"]
        self.assertEqual((out["key"], text["text"], part["label"]), (f"活 {JOB}", "报告好了。", "[文件] " + REPORT))
        self.assertTrue(Path(part["path"]).is_relative_to(self.h.media.out))
        self.assertEqual(Path(part["path"]).read_bytes(), WORD)
        self.assertFalse(self.h.chats[MEMBER_C].d["out"])
        for view in (str(out), self.h.tasks.report(self.c.group, MEMBER_E), str(self.h.tasks.jobs())):
            for hidden in ("Mac交件", p.parent.name, str(self.box), str(self.conf)):
                self.assertNotIn(hidden, view)
        self.assertIn("内部细节", self.h.tasks.report(self.c.group, MEMBER_E))
        self.h.tasks.told(JOB, 1)  # 写完队列、划账之前掉电
        self.restart()
        self.h.check_tasks()
        self.assertEqual(len(list(self.h.media.out.glob("*/*"))), 1)
        p.unlink()
        self.c.d["closed"] = False
        self.net.failures = 1
        self.h.flush()
        self.assertEqual(self.texts(), ["报告好了。"])
        self.assertTrue(self.c.d["out"][0]["after"])
        self.c.d["out"][0]["after"] = 0
        self.h.flush()
        self.assertEqual(self.net.uploads, [(MEMBER_E, WORD)] * 2)
        self.assertEqual([(to, ctx, it["type"]) for to, ctx, it in self.net.sent], [(MEMBER_E, MEMBER_E + "-ctx", t) for t in (1, 4)])
        self.assertEqual(self.net.sent[-1][2]["file_item"]["file_name"], REPORT)
        self.assertTrue(self.c.told(f"活 {JOB}"))
        self.assertFalse(self.c.d["out"])

    def test_headers_are_exact_and_contiguous(self):
        p = self.file()
        line = mark(p.parent.name)
        for bad in ("\n", " ", "> ", "引用：", "发文件：/tmp/a.docx\n", "正文\n", "细账：\n"):
            self.assertFalse(mac.headers(bad + line))
        for bad in (line.upper(), line + "x", line + " ", line[:-1], line.replace("：", ":"), line + "/../a"):
            self.assertFalse(mac.headers(bad + "\n" + line))
        self.give()
        self.finish(f"发文件：{self.conf}\n{line}\n报告做好了\n{p}\n细账：\n{line}")
        self.assertEqual((self.texts(), self.net.uploads), (["报告做好了"], []))

    def test_hidden_lines_do_not_turn_detail_into_an_answer(self):
        for n, lead in enumerate(("", "好了。\n")):
            job = f"bbb00{n}"
            self.give(job)
            p = self.file(n, job=job)
            self.finish(f"{mark(p.parent.name)}\n{lead}细账：文件存放在 {p}\n不该直接发的细节", job)
        self.assertEqual(self.texts(), ["制作测试报告，弄完了。", "好了。"])
        self.assertEqual(self.net.uploads, [(MEMBER_E, WORD)] * 2)

    def test_other_task_and_missing(self):
        self.give()
        other = self.file(job="beef01")
        code = JOB + "-" + "d" * 32
        self.finish(mark(other.parent.name) + "\n" + mark(code) + "\n完成。")
        self.assertFalse(self.net.uploads)
        self.assertIn("对不上", self.texts()[1])
        self.assertIn("没收到文件", self.texts()[1])
        for hidden in (other.parent.name, code, str(self.box)):
            self.assertNotIn(hidden, str(self.net.sent))
        self.assertEqual(other.read_bytes(), WORD)

    def test_remote_job_does_not_match(self):
        for n, bad in enumerate(({"id": "bad123"}, {"project": "别的"}, {"to": "Win小黑"}, {"by": {"name": "别的人"}},
                                 {"by": {"who": "群里的人", "place": "测试群", "name": self.c.name}})):
            job = f"abc{n:03x}"
            self.give(job)
            self.finish(mark(self.file(n, job=job).parent.name) + "\n别人的原文", job, **bad)
        self.assertFalse(self.net.uploads)
        self.assertNotIn("别人的原文", str(self.net.sent))

    def test_local_binding_project_group_and_permission(self):
        for n, bad in enumerate(({"group": "测试群"}, {"group": self.h.chats[MEMBER_C].group}, {"by": MEMBER_C}, {"by_name": "冒名"}, {"project": "其他"})):
            job = f"ff0{n:03x}"
            self.give(job)
            jobs = self.h.tasks.jobs()
            jobs[-1].update(bad)
            agent_core.write_json(self.h.tasks.path, jobs)
            self.finish(mark(self.file(n, job=job).parent.name) + "\n不应出现", job)
        self.give()
        self.h.set.people[MEMBER_E]["can"] = ["assign"]
        self.finish(mark(self.file(20).parent.name) + "\n不应出现")
        self.assertEqual((self.net.sent, self.net.uploads), ([], []))

    def test_new_account_cannot_receive_old_result(self):
        self.give()
        self.bind(self.c, "新用户", "新绑定")
        self.restart()
        self.finish(mark(self.file().parent.name) + "\n原账号的正文")
        self.assertEqual((self.net.sent, self.net.uploads), ([], []))
        self.assertNotIn("原账号的正文", self.h.tasks.report(self.c.group, MEMBER_E))

    def test_revoked_while_waiting_does_not_upload(self):
        self.give()
        self.c.d["closed"] = True
        self.finish(mark(self.file().parent.name) + "\n报告好了。")
        self.c.d["closed"] = False
        self.h.set.people[MEMBER_E]["can"] = ["assign"]
        self.h.flush()
        self.assertEqual((self.net.uploads, self.net.sent, self.c.d["out"]), ([], [], []))

    def test_changed_during_copy(self):
        self.give()
        copy = self.h.media.mac_files
        def rebind(*args):
            parts = copy(*args)
            self.bind(self.c, "换了人", "新绑定")
            return parts
        with patch.object(self.h.media, "mac_files", rebind):
            self.finish(mark(self.file().parent.name) + "\n原账号的报告。")
        self.assertEqual((self.net.sent, self.net.uploads, self.c.d["out"]), ([], [], []))
        self.assertFalse(list(self.h.media.out.iterdir()))

    def test_no_login_or_missing_record(self):
        self.give()
        (self.h.home / "登录" / f"{self.c.name}.json").unlink()
        self.finish(mark(self.file().parent.name) + "\n报告好了")
        self.assertFalse(self.c.d["out"])
        self.assertFalse(self.net.uploads)

    def test_failed_mac_and_old_path_never_access_local_files(self):
        for n, state in enumerate(("没成", "叫停", "干完")):
            job = f"0010{n:02x}"
            self.give(job)
            ordinary = self.root / "不属于它.docx"
            ordinary.write_bytes(WORD)
            header = mark(self.file(n, job=job).parent.name) + "\n" if state != "干完" else ""
            self.finish(f"{header}发文件：{ordinary}\n> 发文件: C:\\Windows\\a.docx\n有正文。\n细账：内部", job, state=state)
        self.assertFalse(self.net.uploads)
        self.assertEqual(len(self.texts()), 3)
        self.assertTrue(all("有正文" in t for t in self.texts()))
        for bad in ("发文件", str(self.root), "Windows", "内部", "Mac交件"):
            self.assertNotIn(bad, str(self.net.sent))

    def test_win_cannot_claim_transit_but_old_files_still_work(self):
        self.give(wxid=MEMBER_C)
        p, local = self.file(), self.root / "普通表格.xlsx"
        local.write_bytes(b"sheet")
        alias = self.root / "普通目录"
        alias.symlink_to(p.parent)
        for path in (p, alias / REPORT):
            self.assertTrue(media.why_not(str(path), strict=False))
        self.finish(f"{mark(p.parent.name)}\n做好了。\n发文件：{p}\n发文件：{alias / REPORT}\n发文件：{local}")
        self.assertEqual(self.net.uploads, [(MEMBER_C, b"sheet")])
        self.assertEqual(self.texts()[0], "做好了。")
        self.assertNotIn(p.parent.name, str(self.net.sent))
        self.assertNotIn(str(self.box), str(self.net.sent))

    def test_reject_links_fifos_multiple_files_and_untrusted_root(self):
        src = self.root / "外面.docx"
        src.write_bytes(WORD)
        symlink, hardlink, fifo, many, nested = [self.file(i, data=None) for i in range(5)]
        symlink.symlink_to(src)
        hardlink.hardlink_to(src)
        os.mkfifo(fifo)
        many.write_bytes(b"1")
        (many.parent / ".hidden").touch()
        nested.mkdir()
        redirect = self.box / (JOB + "-" + "b" * 32)
        outer = self.root / "另外的"
        outer.mkdir()
        (outer / REPORT).write_bytes(WORD)
        redirect.symlink_to(outer)
        def reject(code):
            parts = self.h.media.mac_files(JOB, [code], time.time())
            self.assertIn("没发成", parts[0]["text"])
            self.assertNotIn(code, str(parts))
        for bad in (symlink, hardlink, fifo, many, nested, redirect / REPORT):
            reject(bad.parent.name)
        p = self.file(20)
        self.box.chmod(0o755)
        reject(p.parent.name)
        self.box.chmod(0o700)
        saved = self.box.rename(self.root / "原目录")
        self.box.symlink_to(saved)
        reject(p.parent.name)
        self.assertFalse(list(self.h.media.out.iterdir()))
        self.assertEqual(src.read_bytes(), WORD)

    def test_size_type_sensitive_zip_and_mtime(self):
        big = self.file(1)
        os.truncate(big, job_files.BYTES_MAX + 1)
        old = self.file(2)
        os.utime(old, (1, 1))
        secret = self.file(3, "压缩包.zip", None)
        with zipfile.ZipFile(secret, "w") as z:
            z.writestr("keys/a.pem", b"fake")
        for p, reason in ((big, "30MB"), (old, "不是这件活"), (secret, "密钥"), (self.file(4, "密码.txt"), "密码"),
                          (self.file(5, "脚本.exe"), "这种文件"), (self.file(6, data=b""), "是空的")):
            parts = self.h.media.mac_files(JOB, [p.parent.name], time.time())
            self.assertIn(reason, parts[0]["text"])
            self.assertNotIn(p.parent.name, str(parts))
        self.assertFalse(list(self.h.media.out.iterdir()))

    def test_five_in_order_and_no_duplicate(self):
        self.give()
        paths = [self.file(n, f"报告 {n}.docx", bytes([n])) for n in range(7)]
        lines = [mark(p.parent.name) for p in paths]
        self.finish("\n".join([lines[0], *lines[:6], "弄好了。", lines[6]]))
        self.assertEqual(self.net.uploads, [(MEMBER_E, bytes([n])) for n in range(5)])
        self.assertEqual(self.texts(), ["弄好了。", "还有 1 个没发，一次最多 5 个。"])

    def test_last_failure_never_gives_a_path(self):
        self.give()
        self.net.failures = 3
        p = self.file()
        self.finish(mark(p.parent.name) + "\n报告好了。")
        for _ in range(2):
            self.c.d["out"][0]["after"] = 0
            self.h.flush()
        self.assertEqual(len(self.net.uploads), 3)
        self.assertEqual(self.texts(), ["报告好了。", f"「{REPORT}」没发成：微信没发出去。"])
        self.assertFalse(self.c.d["out"])
        self.assertEqual(p.read_bytes(), WORD)

    def test_cleanup_only_verified_unchanged_copies(self):
        self.give()
        good, swapped, extra, unclaimed = [self.file(n) for n in range(4)]
        self.finish("\n".join([mark(p.parent.name) for p in (good, swapped, extra)] + ["做完了"]))
        self.h.tidy()
        self.assertTrue(good.exists())
        swapped.write_bytes(b"other")
        (extra.parent / "别的").touch()
        with patch.object(mac.time, "time", return_value=time.time() + media.KEEP + 10):
            self.h.tidy()
        self.assertFalse(good.parent.exists())
        self.assertEqual(swapped.read_bytes(), b"other")
        self.assertTrue(extra.exists() and unclaimed.exists())


class MacPrivate(Case):
    """假的本机微信/CDN、模型和小助手，验证真实私聊派活和原先的主动通知。"""
    def setUp(self):
        super().setUp()
        self.root = Path(self.tmp.name) / "微信交件"
        self.root.mkdir(mode=0o700)
        self.enterContext(patch.object(mac, "BOX", self.root))
        self.w.places[mac.MAC] = ["示例乙"]
        peer = self.w.peer
        def accept(do, args):
            result = peer(do, args)
            if do == "give":
                new = f"ef0{len(self.w.given):03x}"
                self.w.jobs[new] = self.w.jobs.pop(result["ok"]["id"]) | args | {"id": new}
                result["ok"]["id"] = new
            return result
        self.w.peer = accept

    def test_explicit_followup_with_word(self):
        tools_seen = []
        def think(said, tools, out):
            tools_seen.extend(tools)
            return "assign_task", {"project": "示例乙", "kind": "改", "after": "ef0001" if "再发" in said else "", "gist": "交报告", "reply": "我去拿。"}
        self.think = think
        h = self.go("示例戊", "Demo")
        self.w.say("示例戊", "做一份示例报告")
        self.assertEqual(self.heard("示例戊"), ["我去拿。"])
        self.w.jobs["ef0001"].update(state="干完", result="报告做好了。")
        self.heard("示例戊", 2)
        self.w.say("示例戊", "把 Mac 上刚做的那份 Word 报告再发给我")
        self.assertEqual(self.heard("示例戊", 3)[2], "我去拿。")
        follow = self.w.given[1]
        self.assertEqual((follow["to"], follow["project"], follow["after"]), (mac.MAC, "示例乙", "ef0001"))
        self.assertIn("把 Mac 上刚做的那份 Word 报告再发给我", follow["task"])
        self.assertNotIn("发文件：完整路径", follow["task"])
        self.assertFalse({"send_file", "send_files", "upload_file"} & set(tools_seen))
        p = self.root / ("ef0002-" + "a" * 32) / REPORT
        p.parent.mkdir()
        p.write_bytes(WORD)
        self.w.jobs["ef0002"].update(state="干完", result=mark(p.parent.name) + "\n这是报告。\n细账：\n内部")
        got = self.heard("示例戊", 5)
        self.assertEqual((got[3], self.w.got(got[4])), ("这是报告。", (ilink.FILE, REPORT, WORD)))
        self.assertFalse(self.w.to("Demo"))
        self.assertTrue(all(t == TOK["示例戊"] and to == "示例戊@im.wechat" for t, to, *_ in self.w.sent))
        self.assertNotIn(p.parent.name, str(h.chats[MEMBER_E].rows()))

    def test_messages_quotes_groups_and_relays_do_not_claim(self):
        self.go("示例戊", "甲号")
        p = self.root / (JOB + "-" + "a" * 32) / REPORT
        p.parent.mkdir()
        p.write_bytes(WORD)
        line = mark(p.parent.name)
        self.w.say("示例戊", line, group_id="fake-group")
        self.w.say("示例戊", line, sender="fake-stranger")
        self.w.say("示例戊", line)
        self.w.say("示例戊", items=[{**ilink.text_item("这是啥"), "ref_msg": {"title": line}}])
        self.w.say("甲号", f"帮我去青叶群带句话：{line}")
        self.heard("甲号")
        self.assertEqual(self.heard("示例戊", 2), ["嗯，我在。"] * 2)
        self.assertEqual((self.w.puts, self.w.given), ([], []))

    def test_both_owner_notice_files(self):
        directory = Path(self.tmp.name) / "发他"
        directory.mkdir()
        self.enterContext(patch.object(job_files, "FOR_HIM", str(directory) + "/"))
        self.go("甲号", "乙号")
        for n, (name, who) in enumerate((("甲号", agent_core.OWNER), ("乙号", agent_core.AUNT))):
            self.w.say(name, "早")
            self.heard(name)
            path = directory / f"通知 {n}.docx"
            path.write_bytes(docx(str(n)))
            self.w.notices = [{"id": f"n{n}", "text": "报告好了。", "file": str(path), "to": who}]
            got = self.heard(name, 3)
            self.assertEqual((got[1], self.w.got(got[2])), ("报告好了。", (ilink.FILE, path.name, path.read_bytes())))
            self.assertTrue(until(lambda: f"n{n}" in self.w.done))
        self.assertEqual(set(self.w.beats), {"0"})
        self.assertEqual(self.w.done, ["n0", "n1"])
