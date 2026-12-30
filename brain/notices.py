"""微信上要主动告诉主角色的话。大脑记一份，Win小黑的小助手存一份等微信机器人来取；两份都在盘上，重启、断线都不丢，超过一天的作废。

派活只给他报结果和等点头的事。个人微信的恢复合成一条，不影响其他通知和附件。
"""
import json
import re
import time
import uuid

from names import MAC, ON, WIN
from store import write_atomic
from workspace import scrub

KEEP = 86400
STABLE = 20 * 60   # 个人微信稳定这么久再报恢复，间隔一刻钟的反复也只报一次
OWNER = "主角色"      # 没写给谁的都是给他的
ROOM = 1_500_000   # 一趟最多带这么多图，跟 made.py 的 LOAD 一样


class Notices:
    def __init__(self, file):
        self.file = file
        try:
            saved = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        self.items, self.done = saved.get("items", []), saved.get("done", {})   # done：{说过的编号: 什么时候}

    def _save(self):
        old = time.time() - KEEP
        self.items = [i for i in self.items if i["at"] > old][-50:]
        self.done = {k: t for k, t in self.done.items() if t > old}
        write_atomic(self.file, json.dumps({"items": self.items, "done": self.done}, ensure_ascii=False, indent=1))
        self.file.chmod(0o600)

    def waiting(self, to=None):
        """还没说的，旧的在前。to：只要给这个人的。"""
        return sorted((i for i in self.items if i["at"] > time.time() - KEEP and to in (None, i.get("to", OWNER))), key=lambda i: i["at"])

    # ---- 大脑那份 ----
    def add(self, text, at=None, **more):
        """more：是哪个会话的、是不是提问，撤的时候认得出。"""
        new = {"id": uuid.uuid4().hex[:12], "text": text, "at": at or time.time(), **more}
        self.items.append(new)
        self._save()
        return new["id"]

    def drop(self, which):
        """划掉 which(一条) 为真的，返回划掉的。"""
        gone = [i for i in self.items if which(i)]
        if gone:
            self.items = [i for i in self.items if i not in gone]
            self._save()
        return gone

    def recovered(self, say):
        """个人微信反复恢复，或私聊暂时发不出去：始终只留一条、同一个回执编号。"""
        prev = next((i for i in self.waiting(OWNER) if i.get("recoveries")), None)
        if not prev:
            self.add(say, recoveries=1, last=say, hold=True)
        elif prev["last"] != say:   # 断线重报同一回，不多算一次
            count = prev["recoveries"] + 1
            prev.update(at=time.time(), recoveries=count, last=say, hold=True,
                        text=f"这阵子断续停过 {count} 次。最近一次：{say}")
            self._save()

    def release_recovery(self, now):
        """稳定后只触发一趟交接；没交到的，重连时跟其余通知一起交。"""
        for i in self.waiting(OWNER):
            if i.get("hold") and now - i["at"] >= STABLE:
                del i["hold"]
                self._save()
                return True
        return False

    def parcel(self):
        """整份交给小助手。报的是多少秒以前的事：WSL 睡醒了钟会慢。"""
        out, room = [], ROOM
        waiting = self.waiting()
        down = any(i.get("down") for i in waiting)
        for i in waiting:
            if i.get("down") or i.get("recoveries") and (down or i.get("hold")):
                continue
            size = sum(len(a["data"]) for a in i.get("attachments", ()))
            if size <= room:   # 这趟装不下的先留着，前面的发掉了再给
                room -= size
                out.append({**self.plain(i), "ago": time.time() - i["at"]})
        return out

    @staticmethod
    def plain(i):
        """给微信机器人看的那几样。to：不是给主角色的，写着给谁。now：夜里也马上发，不攒到早上，上线的事、到点的提醒这样。file：字后面跟着发的一个文件，在Win小黑那台的哪儿；几个的写在 files 里，按顺序发。"""
        return {k: i[k] for k in ("id", "text", "attachments", "to", "now", "files", "file") if k in i}

    # ---- 小助手那份 ----
    def take(self, items):
        """大脑送来现在该说的，不在里面的就是撤掉了。返回其中已经说过的，大脑好划掉。"""
        self.items = [{**self.plain(i), "at": time.time() - i["ago"]} for i in items if i["id"] not in self.done]
        self._save()
        return [i["id"] for i in items if i["id"] in self.done]

    def said(self, ids):
        """微信上发出去了。"""
        self.items = [i for i in self.items if i["id"] not in ids]
        self.done |= {i: time.time() for i in ids}
        self._save()


def squash(s):
    return re.sub(r"\W", "", s)


def choices(ask):
    """题目和选项，一行一项。"""
    lines = []
    for n, q in enumerate(ask, 1):
        lines.append((f"第 {n} 题，" if len(ask) > 1 else "") + q["question"][:300] + ("（可以选好几个）" if q["multi"] else ""))
        lines += [f"{k}. {o['label'][:80]}" + (f"：{o['detail'][:80]}" if o["detail"] else "") for k, o in enumerate(q["options"], 1)]
    return "\n".join(lines)


def wording(i):
    """一个会话干完了、或者停下来等他，发微信怎么说。i 是 screen.py 里记的那条。没登记的项目不报名字，也不带内容。"""
    who, name = i.get("who") or MAC, i.get("spoken")
    at = ON[who]
    call = f"{at}的{name}" if name and who == WIN else name or at   # 对外只有一个小黑，只说是哪台电脑
    if i.get("cut"):
        return f"{call}停在半路了：{i['cut']}。" + ("回一句“接着干”，我打进那个窗口。" if i.get("term") else f"要去 {at}看。") if name else f"{call}有个活停在半路了，去看一眼。"
    if i["state"] == "done" and name and (i.get("question") or i.get("far") and i.get("reply")):
        q, r = i.get("question") or "", i.get("reply") or "" if i.get("far") else ""   # 他不在电脑前派的，说了什么也告诉他
        r = "" if q and squash(r)[:40] in squash(q) else r
        return "\n".join(filter(None, (f"{call}干完了" + ("：" if r else "，最后问你：" if q else "。"), r, "它最后问你：" if r and q else "", q,
                                       ("直接回我，我打进那个窗口。" if i.get("term") else f"要去 {at}回。") if q else "")))
    if i["state"] == "done":
        return f"{call}干完了，等你看。" if name else f"{call}有件活干完了，等你看。"
    if not i.get("ask"):
        return f"{call}停下来了，有件事等你定，去 {at}看。"
    return scrub(f"{call}停下来问你，去 {at}选：\n{choices(i['ask'])}")[:1500]
