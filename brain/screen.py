"""屏幕上的三样东西：待机时钟、Claude Code 的工作状态、说话字幕。

都是在 Mac 上画好 128x64 的小图发过去，主控板不用改。待机画面每次只管几秒，机器人不来取就自动变回脸，
所以被叫醒时不用专门去清。
"""
import json
import math
import time
from datetime import datetime

from names import ON
from PIL import Image, ImageDraw

from picture import H, W, _font
from store import one_line, write_atomic

HOLD = 6             # 一张待机画面显示几秒；机器人每 3 秒来一次，断不了
DONE_FOR = 600       # “干完了”最多挂多久；你在哪个窗口派了新活都会提前撤掉
WAIT_FOR = 600       # “等你定”最多挂多久：点了同意之后没有事件，过了这么久就当你处理过了
PAUSED_FOR = 600     # 等后台等多久没动静，就喊一次
KEEP_FOR = 6 * 3600  # 问“刚才都干了什么”时，往回记多久
STALE_AFTER = 900    # 多久没动静就当那个会话已经被中断
SPEED = 4.3          # 念字的速度，每秒几个字，用来估字幕停多久


class Work:
    """记着每个 Claude Code 会话在干什么。消息来自它的钩子，电脑助手配好项目名（workspace.py 的 tag）再送来。"""

    def __init__(self, min_seconds=60, file=None):
        """file：存状态的地方，重启后还记得。"""
        self.min_seconds = min_seconds
        self.items = {}
        self.file = file
        if file and file.exists():
            try:
                self.items = json.loads(file.read_text(encoding="utf-8"))
            except ValueError:
                pass

    def event(self, e, now=None):
        """处理一个钩子事件，需要开口时返回要说的话。主人每派一次活，干完只喊一次。"""
        now = now or time.time()
        old = dict(self.items.get(e.get("session_id")) or {})
        say = self._event(e, now)
        new = self.items.get(e.get("session_id"))
        if new and new is not old:  # mark 变了，说明事情已经往前走了，之前排队要说的话作废
            same = old.get("state") == new["state"] and new["state"] != "working"
            new["mark"] = old.get("mark", now) if same and not say else now
        if self.file:
            write_atomic(self.file, json.dumps(self.items, ensure_ascii=False, indent=1))
        return say

    def _event(self, e, now):
        sid, kind = e.get("session_id"), e.get("hook_event_name")
        if not sid:
            return ""
        if kind == "SessionEnd":
            self.items.pop(sid, None)
            return ""
        old = self.items.get(sid, {})
        shown, spoken, who = e.get("shown") or "Claude", e.get("spoken") or "", e.get("who") or ""   # who：不是 Mac小黑干的才有
        at = ON.get(who, who)   # 念出来不带哪个小黑，只说是哪台电脑
        call = f"{at}的{spoken}" if who and spoken else spoken   # 念出来的叫法；两边有同名的项目
        item = {"name": shown, "start": old.get("start"), "at": now,
                "spoken": spoken, "who": who, "call": call, "task": old.get("task", ""), "reply": old.get("reply", ""), "ask": [],
                "since": old.get("since"), "told": old.get("told", False), "far": old.get("far", False), "term": bool(e.get("term"))}   # far：这活是他从微信上、桌上派的；term：他回的话打得进那个窗口
        say = ""
        if kind == "UserPromptSubmit":
            if e.get("machine"):  # 后台跑完自己接着开的一轮：接着干同一件活，不算新派的
                item.update(state="working", start=now)
                self.items[sid] = item
                return ""
            item["far"] = bool(e.get("far"))
            for i in self.items.values():  # 主人已经去忙别的了，之前干完的不再占着屏幕；问起来照样有
                if i["state"] == "done":
                    i["seen"] = True
            item.update(state="working", start=now, since=now, told=False, reply="", task=one_line(e.get("prompt") or "", 150) if spoken else "")
        elif kind == "PostToolUse":  # 只挂在“问你问题”上：你答完了，接着干
            item.update(state="working", start=item["start"] or now)
        elif kind in ("Notification", "PreToolUse"):
            if kind == "Notification" and e.get("notification_type") not in ("permission_prompt", "elicitation_dialog"):
                return ""
            item.update(state="waiting")
            if spoken and e.get("tool_name") == "AskUserQuestion":  # 没登记的项目不留题目
                item["ask"] = read_ask(e.get("tool_input"))
            if item["ask"]:
                say = f"{call}问你：" + say_ask(item["ask"])
            elif old.get("ask") and old.get("state") == "waiting":  # 同一道题的第二个通知，别把题目冲掉
                item["ask"] = old["ask"]
            elif old.get("state") != "waiting":
                say = f"{call}那边要你拿个主意。" if spoken else f"{at}有件事要你拿个主意。"
        elif kind == "StopFailure":   # 接口出错，自己试过了也没接上（side.py 的 cut）
            item.update(state="waiting", cut=e.get("cut") or "接口出错了")
            say = f"{call}停在半路了，{item['cut']}。" if spoken else f"{at}有个活停在半路了。"
        elif kind == "Stop":
            if any(not isinstance(t, dict) or t.get("status", "running") in ("running", "pending") for t in e.get("background_tasks") or []):
                item.update(state="working", paused=now)  # 后台还有活没跑完，不算干完
                self.items[sid] = item
                return ""
            took = now - (item["since"] or item["start"] or now)
            item.update(state="done", start=None, took=took,
                        reply=one_line(e.get("last_assistant_message") or "", 300) if spoken else "", question=(e.get("question") or "") if spoken else "")
            if (took >= self.min_seconds or item["far"]) and not item["told"]:
                item["told"] = True
                say = f"{call}好了，它问你：{one_line(item['question'], 100)}" if item["question"] else f"{call}好了，等你看。" if spoken else f"{at}的活干完了，等你看。" if who else "活干完了，等你看。"
        else:
            return ""
        self.items[sid] = item
        return say

    def _alive(self, i, now):
        if i["state"] == "done":
            return not i.get("seen") and now - i["at"] < DONE_FOR
        if i["state"] == "waiting" and now - i["at"] >= WAIT_FOR:
            i["state"] = "working"
        return now - max(i["at"], i.get("beat", 0)) < STALE_AFTER

    def beat(self, quiet, now=None):
        """电脑助手隔一会儿报一次：这些会话的对话文件多少秒没动静了。钩子之间隔得久，靠这个知道它还在干。"""
        for sid, seconds in quiet.items():
            if sid in self.items:
                self.items[sid]["beat"] = (now or time.time()) - seconds

    def current(self, now=None):
        """最该显示的那个会话，和另外还有几个。等你定 > 干完了 > 在干活。"""
        now = now or time.time()
        self.items = {k: i for k, i in self.items.items() if now - i["at"] < KEEP_FOR}
        order = {"waiting": 0, "done": 1, "working": 2}
        items = sorted((i for i in self.items.values() if self._alive(i, now)), key=lambda i: (order[i["state"]], -i["at"]))
        return (items[0], len(items) - 1) if items else (None, 0)


    def overdue(self, now=None):
        """停下来等后台、等了 10 分钟还没动静的：后台多半是一直开着的服务，喊一次，别闷着。返回 [(会话, 话)]。"""
        now, out = now or time.time(), []
        for sid, i in self.items.items():
            if i.get("paused") and not i.get("told") and PAUSED_FOR <= now - i["paused"] < KEEP_FOR:
                i["told"] = True
                out.append((sid, f"{_call(i) or '有个活'}先停下来了，后台还有东西在跑，你看看。"))
        return out

    def busy_in(self, who, project, now=None):
        """who 有没有窗口正在这个项目里干，或者停着等主人选。who 空着是 Mac小黑。"""
        now = now or time.time()
        return [i for i in self.items.values() if i.get("who", "") == who and i.get("spoken") == project and i["state"] != "done" and self._alive(i, now)]

    def mark(self, sid):
        return (self.items.get(sid) or {}).get("mark")

    def waiting(self, now=None):
        """谁停着等主人拿主意，给播报用。"""
        now = now or time.time()
        return [f"{_call(i) or '有个活'}：" + (say_ask(i["ask"]) if i.get("ask") else "停下来等主人同意")
                for i in self.items.values() if i["state"] == "waiting" and now - i["at"] < KEEP_FOR]

    def stuck(self, now=None):
        """在等主人的都是哪些项目，只给名字，不给内容；没登记的是空串。题目没答完的一直算，等同意的过了十分钟就当处理过了。"""
        now = now or time.time()
        return [_call(i) for i in sorted(self.items.values(), key=lambda i: -i["at"])
                if now - i["at"] < (KEEP_FOR if i.get("ask") else WAIT_FOR if i["state"] == "waiting" else 0)]

    def open(self, name="", now=None):
        """停着、等他回话的窗口：干完了最后问他话的、停在半路的，最近的在前。指名道姓又没有这样的，就给那个项目刚干完的。[(会话, 那条)]"""
        now = now or time.time()
        mine = sorted(((s, i) for s, i in self.items.items() if i.get("spoken") and (i["state"] == "done" or i.get("cut")) and now - i["at"] < KEEP_FOR and name in ("", i["spoken"])), key=lambda x: -x[1]["at"])
        return [x for x in mine if x[1].get("question") or x[1].get("cut")] or (mine[:1] if name else [])

    def finished(self, since):
        """这个时间以后干完的活，最近的在前。"""
        done = sorted((i for i in self.items.values() if i["state"] == "done" and i["at"] >= since and i.get("spoken")), key=lambda i: -i["at"])
        return [f"{_call(i)}：{one_line(i.get('reply') or i.get('task') or '干完了', 120)}" for i in done]

    def report(self, name="", now=None):
        """给小黑念的：登记过的项目各在干什么。没登记的只报个数。"""
        now = now or time.time()
        out, hidden = [], 0
        for i in sorted(self.items.values(), key=lambda i: -i["at"]):
            if now - i["at"] > KEEP_FOR or (name and i.get("spoken") != name):
                continue
            busy = i["state"] != "done"
            if not i.get("spoken"):
                hidden += busy and self._alive(i, now)
                continue
            if i.get("ask"):
                s = "在等主人选。" + say_ask(i["ask"])
            elif i.get("cut"):
                s = f"停在半路了，{i['cut']}。"
            elif i["state"] == "waiting":
                s = "停下来等主人同意，要去电脑上看。"
            elif not busy:
                s = f"{_ago(now - i['at'])}前干完了。" + (f"它最后说：{i['reply']}" if i.get("reply") else "") + (f" 它最后问主人：{one_line(i['question'], 500)}" if i.get("question") else "")
            elif self._alive(i, now):
                s = f"在干活，已经{_ago(now - (i['start'] or i['at']))}。"
            else:
                s = f"{_ago(now - i['at'])}没动静了，多半被中断了。"
            out.append(f"{_call(i)}：{s}" + (f" 交代给它的是：{i['task']}" if i.get("task") else ""))
        if hidden and not name:
            out.append(f"另外有 {hidden} 个没登记的项目在忙，名字不能说。")
        return "\n".join(out[:20]) or "这几个小时没有项目在干活。"


def _call(i):
    """念出来叫什么，没登记的是空。"""
    return i.get("call") or i.get("spoken") or ""


def _ago(sec):
    m = int(sec // 60)
    return "不到一分钟" if m < 1 else f"{m} 分钟" if m < 60 else f"{m // 60} 小时 {m % 60} 分钟"


def read_ask(tool_input):
    """把选择题收拾成 [{question, multi, options:[{label, detail}]}]，格式不对就当没有。"""
    out = []
    qs = tool_input.get("questions") if isinstance(tool_input, dict) else None
    for q in qs if isinstance(qs, list) else []:
        ops = [{"label": one_line(o.get("label") or "", 200), "detail": one_line(o.get("description") or "", 400)}
               for o in q.get("options") or [] if isinstance(o, dict)]
        if q.get("question") and ops:
            out.append({"question": " ".join(str(q["question"]).split()), "multi": bool(q.get("multiSelect")), "options": ops})
    return out


def say_ask(ask):
    q = ask[0]
    s = one_line(q["question"], 90) + " " + "；".join(f"{'一二三四五六七八九'[k]}，{one_line(o['label'], 40)}" for k, o in enumerate(q["options"][:9])) + "。"
    return s if len(ask) == 1 else f"一共 {len(ask)} 道题。第一道是：{s}"


def _fit(d, text, font, width):
    if d.textlength(text, font=font) <= width:
        return text
    while text and d.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return text + "…"


def _shift(now):
    """每分钟挪几个点，免得一直亮同一处留下残影。"""
    m = int(now // 60)
    return (m * 3) % 9 - 4, (m * 2) % 5 - 2


def clock_image(now, reminder=None):
    t = datetime.fromtimestamp(now)
    img = Image.new("1", (W, H))
    d = ImageDraw.Draw(img)
    dx, dy = _shift(now)
    d.text((W / 2 + dx, 25 + dy), f"{t:%H:%M}", font=_font(40), fill=1, anchor="mm")
    line = f"{t.month}月{t.day}日 周{'一二三四五六日'[t.weekday()]}"
    if reminder:
        when = datetime.fromisoformat(reminder["when"])
        if 0 <= when.timestamp() - now < 12 * 3600:
            line = f"{when:%H:%M} {reminder['text']}"
    font = _font(13)
    d.text((W / 2 + dx, 55 + dy), _fit(d, line, font, W - 10), font=font, fill=1, anchor="mm")
    return img


def work_image(item, others, now):
    img = Image.new("1", (W, H))
    d = ImageDraw.Draw(img)
    dx, dy = _shift(now)
    cx, cy = 22 + dx, 24 + dy
    if item["state"] == "done":
        d.ellipse([cx - 14, cy - 14, cx + 14, cy + 14], fill=1)
        d.line([cx - 7, cy, cx - 2, cy + 6, cx + 7, cy - 6], fill=0, width=3)
        title = "干完了"
    elif item["state"] == "waiting":
        d.ellipse([cx - 14, cy - 14, cx + 14, cy + 14], outline=1, width=2)
        d.text((cx, cy), "?", font=_font(22), fill=1, anchor="mm")
        title = "等你定"
    else:
        for k in range(3):  # 三个点轮着变大
            r = 5 if int(now // 3) % 3 == k else 2
            d.ellipse([cx - 11 + k * 11 - r, cy - r, cx - 11 + k * 11 + r, cy + r], fill=1)
        title = "在干活"
    d.text((44 + dx, cy), title, font=_font(24), fill=1, anchor="lm")
    line = item["name"]
    if item["state"] == "working" and item["start"]:
        line += f" {max(1, int((now - item['start']) // 60))}分钟"
    if others:
        line += f" +{others}"
    font = _font(13)
    d.text((W / 2 + dx, 54 + dy), _fit(d, line, font, W - 10), font=font, fill=1, anchor="mm")
    return img


def idle_image(now, work=None, reminder=None, clock=True):
    """这会儿待机该显示什么；返回 None 就是显示脸。每分钟里最后 10 秒总是脸。"""
    item, others = work.current(now) if work else (None, 0)
    second = now % 60
    if second >= 50:
        return None
    if item and (item["state"] == "waiting" or second < 20 or not clock):
        return work_image(item, others, now)
    return clock_image(now, reminder) if clock else None


def _wrap(d, text, font):
    lines, cur = [], ""
    for ch in text:
        if cur and d.textlength(cur + ch, font=font) > W:
            if ch in "，。！？、；：,.!?…”）" and len(cur) > 1:  # 标点不放行首
                lines.append(cur[:-1])
                cur = cur[-1] + ch
            else:
                lines.append(cur)
                cur = ch
        else:
            cur += ch
    return lines + [cur] if cur else lines


def subtitle_pages(text, one_page=False):
    """一句话变成几页字幕，返回 [(图, 停几秒)]。字少就用大字。"""
    text = " ".join(text.split())
    if not text:
        return []
    d = ImageDraw.Draw(Image.new("1", (W, H)))
    for size, rows in ((20, 3), (16, 4), (12, 5)):
        lines = _wrap(d, text, _font(size))
        if len(lines) <= rows or (size == 16 and not one_page) or size == 12:
            break
    if one_page and len(lines) > rows:
        lines = lines[:rows]
        lines[-1] = lines[-1][:-1] + "…"
    pages = []
    for i in range(0, len(lines), rows):
        part = lines[i:i + rows]
        img = Image.new("1", (W, H))
        p = ImageDraw.Draw(img)
        step = size + (1 if size == 20 else 0)
        top = (H - len(part) * step) / 2
        for k, line in enumerate(part):
            p.text((W / 2, top + (k + 0.5) * step), line, font=_font(size), fill=1, anchor="mm")
        pages.append((img, max(1.0, sum(map(len, part)) / SPEED)))
    return pages


def hold(seconds):
    return max(1, min(math.ceil(seconds) + 1, 60))
