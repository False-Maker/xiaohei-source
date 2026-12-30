"""小黑自己的记录：记忆、记事、提醒。全部是 data/ 下的普通文件，可以直接打开改。"""
import contextlib
import json
import logging
import math
import os
import re
import subprocess
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from names import HERS

log = logging.getLogger("brain")


def write_atomic(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def grams(s):
    """拆成两个字一组，听错一两个字也能对上。"""
    s = re.sub(r"[\W_]+", "", str(s or "")).lower()
    return {s[i:i + 2] for i in range(len(s) - 1)} or ({s} if s else set())


def split(words):
    """要翻的几个词，一个词一组字。"""
    return [grams(w) for w in re.split(r"[\s，。、,;；]+", words) if grams(w)]


def whole(each, here):
    """有一个词整个写着就算沾边。增加近义词不能使原本的结果消失。"""
    return any(w <= here for w in each)


def rare(pool):
    """每个字值多少：到处都有的（“出来”“怎么”）不值钱，少见的才说明沾边。谁都没写过的不在里头。"""
    return {g: math.log((len(pool) + 1) / (sum(g in p for p in pool) + 1)) + 0.1 for g in set().union(*pool)}


def one_line(s, limit=300):
    return " ".join(str(s).split())[:limit]



def person(line):
    """拆成 {"name", "nick", "id", "about"}，没写的是空的。手改得没了冒号的，整行当名字。"""
    m = re.fullmatch(r"([^（：:]+)(?:（(.*?)）)?[：:]\s*(.*)", line)
    name, more, about = m.groups("") if m else (line, "", "")
    nick, id = re.search(r"微信叫 ?(.+?)(?:，编号|$)", more), re.search(r"编号 ?(\S+)$", more)
    return {"name": name.strip(), "nick": nick[1].strip() if nick else "", "id": id[1] if id else "", "about": about.strip()}


def said_of(p, id=False):
    """拼回一行。编号是给程序认人的，不给模型看。"""
    more = "，".join(filter(None, [p["nick"] and f"微信叫 {p['nick']}", id and p["id"] and f"编号 {p['id']}"]))
    return p["name"] + (f"（{more}）" if more else "") + f"：{p['about']}"


def once(rows):
    """一个人只留一行，后写的算数。"""
    return list({person(r)["name"]: r for r in rows}.values())


class Store:
    def __init__(self, root: Path):
        self.memory_file = root / "记忆.md"
        self.people_file = root / "认识的人.md"
        self.notes_dir = root / "记事"
        self.reminders_file = root / "提醒.json"
        self.todo_file = root / "待办.json"
        self.brief_file = root / "播报.json"
        self.chats_dir = root / "聊天"
        self.chats_out = self.chats_dir / "待取"   # 大脑在云上时，等电脑来取的
        self.tasks_file = root / "待派的活.json"
        self.used_file = root / "用了几次.json"
        self.recent_file = root / "刚聊过的.json"
        self.talks_file = root / "这段聊天.json"
        self.sleep_file = root / "睡着.txt"
        self.ear_file = root / "夜里试喊.txt"
        self.volume_file = root / "音量.json"
        root.mkdir(parents=True, exist_ok=True)

    # ---- 工具各用了几次，新功能有没有人用看它（night.py） ----
    def used(self, name=""):
        """记一次，返回 {哪天: {工具: 几次}}，留 30 天。"""
        days = json.loads(self.used_file.read_text(encoding="utf-8")) if self.used_file.exists() else {}
        if name:
            day = days.setdefault(f"{datetime.now():%Y-%m-%d}", {})
            day[name] = day.get(name, 0) + 1
            days = dict(sorted(days.items())[-30:])
            write_atomic(self.used_file, json.dumps(days, ensure_ascii=False))
        return days

    # ---- 刚聊过的，大脑重启了靠它接得上（brain.py 的 RECENT） ----
    def recent(self):
        try:
            return [{"at": float(r["at"])} | {k: str(r[k]) for k in ("id", "who", "text", "reply")} for r in json.loads(self.recent_file.read_text(encoding="utf-8"))]
        except (OSError, ValueError, TypeError, KeyError):
            return []

    def set_recent(self, items):
        """存不进去就连旧的一起删，说了“别记”的不能还留着；不往外报错，别把定时那圈带停。"""
        try:
            write_atomic(self.recent_file, json.dumps(items, ensure_ascii=False))
        except OSError as ex:
            log.error("刚聊过的没存下来：%s", ex)
            with contextlib.suppress(OSError):
                self.recent_file.unlink(missing_ok=True)

    # ---- 正聊着的这段：原话记在哪、说没说别记。大脑重启了还算同一段（brain.py 的 pick_up） ----
    def talks(self):
        """{哪段对话: {"at" 上一句什么时候, "log" 原话记在哪个文件从哪儿起, "off" 说了别记}}，隔了十分钟的不算。"""
        try:
            return {i: {"at": float(t["at"]), "off": bool(t["off"]), "log": (self.chats_dir / Path(t["log"][0]).name, int(t["log"][1])) if t.get("log") else None}
                    for i, t in json.loads(self.talks_file.read_text(encoding="utf-8")).items() if time.time() - float(t["at"]) < 600}
        except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
            return {}

    def set_talk(self, id, at, log_, off):
        all_ = {i: t | {"log": t["log"] and [t["log"][0].name, t["log"][1]]} for i, t in self.talks().items()} | {id: {"at": at, "off": off, "log": log_ and [log_[0].name, log_[1]]}}
        try:
            write_atomic(self.talks_file, json.dumps(all_, ensure_ascii=False))
        except OSError as ex:
            log.error("这段聊天记在哪没存下来：%s", ex)

    # ---- 夜里自己喊自己几遍的结果（night.py），当天早上报 ----
    def ear(self, say=""):
        if say:
            write_atomic(self.ear_file, say)
        return [self.ear_file.read_text(encoding="utf-8")] if self.ear_file.exists() and time.time() - self.ear_file.stat().st_mtime < 43200 else []

    # ---- 睡觉模式：哪个身子睡着了，大脑重启了也还睡着 ----
    def asleep(self, id):
        return self.sleep_file.exists() and self.sleep_file.read_text(encoding="utf-8", errors="replace") == id

    def sleep(self, id):
        write_atomic(self.sleep_file, id)

    def wake(self, id):
        if self.asleep(id):
            self.sleep_file.unlink(missing_ok=True)

    # ---- 夜里自动小声：上回看是不是夜里、白天多大声 ----
    def volume(self):
        return json.loads(self.volume_file.read_text(encoding="utf-8")) if self.volume_file.exists() else {"night": False, "day": 100}

    def set_volume(self, night, day):
        write_atomic(self.volume_file, json.dumps({"night": night, "day": day}))

    # ---- 记忆 ----
    def memories(self):
        return self._rows(self.memory_file)

    def _rows(self, f):
        return [l[2:].strip() for l in f.read_text(encoding="utf-8").splitlines() if l.startswith("- ")] if f.exists() else []

    def set_memories(self, items):
        """电脑那边改过，整份换掉。"""
        self._save_memories([one_line(i) for i in items if one_line(i)][-200:])

    def _save_memories(self, items):
        write_atomic(self.memory_file, "# 小黑记住的事\n\n" + "".join(f"- {i}\n" for i in items))

    def remember(self, fact, old=None):
        fact, items = one_line(fact), self.memories()
        if old is not None:
            if old not in items:
                return "没改，原来那条对不上。把那一整条照抄到 old 里。"
            if not fact:
                return "没改，没说改成什么。"
            if fact != old and fact in items:
                items.remove(old)
            else:
                items[items.index(old)] = fact
            self._save_memories(items)
        elif fact and fact not in items:
            self._save_memories((items + [fact])[-200:])
        return f"记住了：{fact}"

    def forget(self, keyword):
        keyword = one_line(keyword)
        if len(keyword) < 2:
            return "关键词太短，没有删。请给两个字以上。"
        items = self.memories()
        hit = [i for i in items if keyword in i]
        if not hit:
            return f"没有找到包含“{keyword}”的记忆。"
        if len(hit) > 3:
            return f"有 {len(hit)} 条都包含“{keyword}”，没有删，请换个更具体的词。"
        self._save_memories([i for i in items if i not in hit])
        return "已忘掉：" + "；".join(hit)


    def people(self):
        return self._rows(self.people_file)

    def set_people(self, rows):
        write_atomic(self.people_file, "# 小黑认识的人\n\n" + "".join(f"- {r}\n" for r in once(one_line(r) for r in rows if one_line(r))[-300:]))

    def meet(self, name, about="", nick="", id="", drop=False):
        """记一个人，或者改这个人的那行；没给的照旧。拿微信昵称、编号对得上的，也是这个人。"""
        name, nick, id = (re.sub(r"[（）：:，\s]+", " ", one_line(x, 40)).strip() for x in (name, nick, id))
        rows = [person(r) for r in self.people()]
        old = next((p for p in rows if name and name in (p["name"], p["nick"]) or id and id == p["id"]), None)
        if drop:
            self.set_people(said_of(p, True) for p in rows if p is not old)
            return f"划掉了：{old['name']}" if old else f"没记过“{name}”。"
        if not name or not (about or old):
            return "没记：要写清叫什么、是谁。"
        new = old or {"name": name, "nick": "", "id": "", "about": ""}
        rows += [] if old else [new]
        new.update({k: v for k, v in {"name": "" if name == new["nick"] else name, "nick": nick, "id": id, "about": one_line(about, 150)}.items() if v})
        self.set_people(said_of(p, True) for p in rows)
        return f"记住了：{said_of(new)}"

    # ---- 记事 ----
    def note(self, text):
        now = datetime.now()
        self.notes_dir.mkdir(parents=True, exist_ok=True)
        with open(self.notes_dir / f"{now:%Y-%m-%d}.md", "a", encoding="utf-8") as f:
            f.write(f"- {now:%H:%M} {one_line(text, 1000)}\n")
        return "已记下。"

    def list_notes(self, days=7):
        days = max(1, min(int(days), 60))
        out = []
        for d in range(days):
            day = f"{datetime.now() - timedelta(days=d):%Y-%m-%d}"
            f = self.notes_dir / f"{day}.md"
            lines = f.read_text(encoding="utf-8").strip().splitlines() if f.exists() else []
            if lines:
                out.append(day + "\n" + "\n".join(lines))
        return "\n".join(out)[:6000] or f"最近 {days} 天没有记事。"

    # ---- 聊天原话：给电脑里那个小黑翻的 ----
    def chat_open(self, now, where=""):
        """新的一段聊天从哪个文件的哪个位置开始记。where：不是当面说的写在哪儿说的，另放一个文件，一头抹掉时不碰另一头。"""
        f = self.chats_dir / f"{now:%Y-%m-%d}{where and '_' + where}.md"
        return f, f.stat().st_size if f.exists() else 0

    def chat_add(self, f, start, now, said, reply, who=""):
        f.parent.mkdir(parents=True, exist_ok=True)
        head = "" if f.exists() and f.stat().st_size > start else f"\n## {f'{now:%H:%M} ' + f.stem.partition('_')[2]}".rstrip() + "\n"
        with open(f, "a", encoding="utf-8") as h:
            h.write(f"{head}- {now:%H:%M} {who or '对方'}：{one_line(said, 2000)}\n- 小黑：{one_line(reply, 2000) or '（没说话）'}\n")

    def chat_put(self, day, text, where=""):
        """从云上取回来的一段，接到那天的后面。where：不是当面说的，按在哪儿说的分文件放。"""
        f = self.chats_dir / f"{datetime.fromisoformat(day):%Y-%m-%d}{where and '_' + where}.md"
        f.parent.mkdir(parents=True, exist_ok=True)
        with open(f, "a", encoding="utf-8") as h:
            h.write(text)

    def chats_find(self, words, who, limit=3):
        """翻 who 自己跟小黑聊过的原话，一问一答算一段，最沾边的几段连前后各一段一起给。别人说的、没听出是谁说的、乙号微信上的都不翻。"""
        each, all_ = split(words), []
        want = set().union(*each)
        for f in sorted(self.chats_dir.glob("*.md")):
            if HERS not in f.stem:
                all_ += [(f.stem[5:], at, said[:200], reply[:300], want & grams(said + reply)) for at, said, reply in
                         re.findall(rf"^- (\d\d:\d\d) {who}：(.*)\n- 小黑：(.*)$", f.read_text(encoding="utf-8"), re.M)]
        worth = rare([h for *_, h in all_ if h] or [set()])
        good = [n for n, (*_, h) in enumerate(all_) if h and (whole(each, h) or len(h) / len(want) >= 0.4)]
        best = sorted(good, key=lambda n: (round(sum(worth[g] for g in all_[n][4]), 1), n))[-limit:]
        near = sorted({k for n in best for k in (n - 1, n, n + 1) if 0 <= k < len(all_) and all_[k][0] == all_[n][0]})
        return "\n".join("【{} {}】你说：{}\n小黑说：{}".format(*all_[k]) for k in near)

    def chat_drop(self, f, start):
        """把这一段从文件里抹掉。"""
        if f.exists() and f.stat().st_size > start:
            os.truncate(f, start)

    # ---- 大脑在云上时：原话只临时放着，电脑取走就删 ----
    def chats_pack(self, days=7):
        """没人在聊的时候叫：把聊完的装进“待取”。放过 days 天没人取的删掉。"""
        for f in self.chats_dir.glob("*.md"):
            self.chats_out.mkdir(parents=True, exist_ok=True)
            os.replace(f, self.chats_out / f"{f.stem}_{uuid.uuid4().hex[:8]}.md")
        for f in self.chats_out.glob("*.md"):
            if datetime.now() - datetime.fromtimestamp(f.stat().st_mtime) > timedelta(days=days):
                f.unlink()

    def chats_waiting(self):
        return [{"id": f.stem, "text": f.read_text(encoding="utf-8")} for f in sorted(self.chats_out.glob("*.md"))[:10]]

    def chats_taken(self, ids):
        for f in self.chats_out.glob("*.md"):
            if f.stem in ids:
                f.unlink()

    # ---- 电脑不在时要派的活：先记着，回来再问 ----
    def tasks(self):
        old = f"{datetime.now() - timedelta(days=7):%Y-%m-%dT%H:%M}"
        items = json.loads(self.tasks_file.read_text(encoding="utf-8")) if self.tasks_file.exists() else []
        return [i for i in items if i["at"] >= old]

    def task_add(self, project, task, window=""):
        item = {"id": uuid.uuid4().hex[:4], "project": project, "task": task, "window": window, "asked": False,
                "at": datetime.now().isoformat(timespec="minutes")}
        write_atomic(self.tasks_file, json.dumps(self.tasks() + [item], ensure_ascii=False, indent=2))
        return item

    def task_drop(self, tid):
        items = self.tasks()
        write_atomic(self.tasks_file, json.dumps([i for i in items if i["id"] != tid], ensure_ascii=False, indent=2))
        return next((i for i in items if i["id"] == tid), None)

    def tasks_asked(self):
        """返回还没问过的，顺手记成问过了。"""
        items = self.tasks()
        new = [i for i in items if not i["asked"]]
        if new:
            write_atomic(self.tasks_file, json.dumps([{**i, "asked": True} for i in items], ensure_ascii=False, indent=2))
        return new

    # ---- 待办 ----
    def _todo_all(self):
        return json.loads(self.todo_file.read_text(encoding="utf-8")) if self.todo_file.exists() else []

    def todos(self):
        """没做完的。"""
        return [i for i in self._todo_all() if not i.get("closed")]

    def todo_add(self, text):
        text = one_line(text, 200)
        if not text:
            return "没说要做什么，没加。"
        if any(i["text"] == text for i in self.todos()):
            return f"待办里已经有了：{text}"
        items = self._todo_all() + [{"id": uuid.uuid4().hex[:4], "text": text, "at": datetime.now().isoformat(timespec="minutes")}]
        write_atomic(self.todo_file, json.dumps(items[-300:], ensure_ascii=False, indent=2))
        return f"加上了，现在一共 {len(self.todos())} 件没做。"

    def todo_close(self, tid, done=True):
        items = self._todo_all()
        hit = next((i for i in items if i["id"] == tid and not i.get("closed")), None)
        if not hit:
            return "没有这个编号的待办。"
        hit.update(closed=datetime.now().isoformat(timespec="minutes"), done=bool(done))
        write_atomic(self.todo_file, json.dumps(items, ensure_ascii=False, indent=2))
        return f"{'做完了' if done else '不做了'}：{hit['text']}。还剩 {len(self.todos())} 件。"

    def todos_done_on(self, day):
        return [i["text"] for i in self._todo_all() if i.get("done") and i["closed"].startswith(day)]

    # ---- 早晚播报：今天报过没有 ----
    def brief_once(self, key, day):
        """今天还没报过就记下并返回 True。"""
        seen = json.loads(self.brief_file.read_text(encoding="utf-8")) if self.brief_file.exists() else {}
        if seen.get(key) == day:
            return False
        write_atomic(self.brief_file, json.dumps({**seen, key: day}, ensure_ascii=False))
        return True

    # ---- 提醒 ----
    def reminders(self):
        if not self.reminders_file.exists():
            return []
        return json.loads(self.reminders_file.read_text(encoding="utf-8"))

    def _save_reminders(self, items):
        write_atomic(self.reminders_file, json.dumps(items, ensure_ascii=False, indent=2))

    def add_reminder(self, when: datetime, text, device, **more):
        """more：days 是每周几重复（1 到 7）；ring 是还要喊几遍；turn 是喊的时候主人说到第几句，变了就是应过了。"""
        item = {"id": uuid.uuid4().hex[:4], "when": when.isoformat(timespec="seconds"),
                "text": one_line(text), "device": device, **{k: v for k, v in more.items() if v not in (None, [], 0) or k == "turn"}}
        self._save_reminders(self.reminders() + [item])
        return item

    def cancel_reminder(self, rid):
        items = self.reminders()
        left = [i for i in items if i["id"] != rid]
        if len(left) == len(items):
            return "没有这个编号的提醒。"
        self._save_reminders(left)
        return "已取消。"

    def stop_rings(self, device):
        """闹钟按掉了，后面几遍不用喊了。"""
        self._save_reminders([i for i in self.reminders() if "turn" not in i or i.get("device") not in (None, device)])

    def pop_due(self, now=None):
        now = now or datetime.now()
        items = self.reminders()
        due = [i for i in items if datetime.fromisoformat(i["when"]) <= now]
        if due:
            again = [{**i, "when": next_time(datetime.fromisoformat(i["when"]), i["days"], now).isoformat(timespec="seconds")}
                     for i in due if i.get("days")]
            self._save_reminders([i for i in items if i not in due] + again)
        return due


def next_time(when, days, now):
    """每周 days 这几天的这个钟点，now 之后最近的一次。"""
    t = now.replace(hour=when.hour, minute=when.minute, second=when.second, microsecond=0)
    while t <= now or t.isoweekday() not in days:
        t += timedelta(days=1)
    return t


def say_days(days):
    days = sorted(set(days))
    return "每天" if len(days) == 7 else "工作日" if days == [1, 2, 3, 4, 5] else "周末" if days == [6, 7] else "每周" + "、".join("一二三四五六日"[d - 1] for d in days)


def day_report(projects, day):
    """今天各项目提交了什么、还有多少没提交。只读，没动静的不提。"""
    out = []
    for n, paths in projects.items():
        path = os.path.expanduser(paths if isinstance(paths, str) else paths[0])
        log = _git(path, "log", "--branches", f"--since={day} 00:00", "--format=%s")
        if log is None:
            continue
        done = log.splitlines()
        left = sum(len((_git(l[9:], "status", "--porcelain") or "").splitlines())
                   for l in (_git(path, "worktree", "list", "--porcelain") or "").splitlines()
                   if l.startswith("worktree ") and os.path.isdir(l[9:]))
        if done:
            out.append(f"{n}：今天提交了 {len(done)} 次，最近的是：{'；'.join(one_line(x, 60) for x in done[:3])}。还有 {left} 个文件没提交。")
        elif left:
            out.append(f"{n}：今天没提交过，有 {left} 个文件没提交。")
    return "\n".join(out)[:3000]


def _git(path, *args):
    try:  # 不加锁：别的窗口可能正在提交
        r = subprocess.run(["git", "-C", path, *args], capture_output=True, text=True, timeout=10,
                           env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    except subprocess.TimeoutExpired:
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def project_progress(projects: dict, name=""):
    """只读：只看名单里的目录，只给最近提交和改动数量，不读文件内容。"""
    if not projects:
        return "还没有设置允许查看的项目。"
    if name and name not in projects:
        return "可以查看的项目有：" + "、".join(projects)
    out = []
    for n, paths in projects.items():
        if name and n != name:
            continue
        path = os.path.expanduser(paths if isinstance(paths, str) else paths[0])

        # --branches：活多半在别的工作区的分支上干，只看主目录会以为没动
        log = _git(path, "log", "--branches", "-5", "--date=format:%m-%d %H:%M", "--format=%ad %s")
        if log is None:
            out.append(f"{n}：没有提交记录可看。")
            continue
        changed = []
        for line in (_git(path, "worktree", "list", "--porcelain") or "").splitlines():
            if line.startswith("worktree ") and os.path.isdir(line[9:]):
                k = len((_git(line[9:], "status", "--porcelain") or "").splitlines())
                changed += [f"{os.path.basename(line[9:])} 有 {k} 个"] if k else []
        out.append(f"{n}：没提交的文件：{'，'.join(changed) or '没有'}。最近提交：\n{log}")
    return "\n".join(out)[:4000]
