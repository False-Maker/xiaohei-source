"""派出去的活做到上线、删东西、推代码这类事，停下来等人点头，主角色自己开着的窗口也能来请示（xiaohei 请示）。大脑这头记着谁在等、告诉过没有、怎么回的。
先给总控（Mac 上的窗口，duty.py）三分钟，没人回再发给派活的那个人；要删东西的谁派的活问谁，不是窗口派的不过总控。主角色、乙号谁回都算。

助手每三秒把手上在等的整份送来（worker.py 的 asks、side.py 的 begging），他回过的随手带回去，所以断线、哪头重启都不丢。
"""
import json
import re
import time

from names import HER, ON
from notices import choices
from store import write_atomic


def gist(task, most=30):
    """派活的话里挑出是件什么事。开头常写着是谁叫派的，跳过。"""
    t = re.sub(r"^用户[^。：]{0,80}?(派|说|定|要求)的?[。：，\s]+", "", "。".join(" ".join(l.split()) for l in task.splitlines() if l.strip()))
    t = re.sub(r"^(这次)?(要做的(事)?(是|：)|请你?|帮我)\s*", "", t) or task.strip()
    if m := re.match(r"“([^”]{2,40})”", t):
        return m[1]
    t = re.split(r"(?<=.{2})[。；！？;]", t)[0]
    if len(t) > most:   # 长了就停在句子断开的地方
        t = t[:max(4, *(t.rfind(c, 0, most) for c in "，：,"))] if any(t.rfind(c, 0, most) > 3 for c in "，：,") else t[:most] + "…"
    return t


def picked(ask, answers):
    """他选的，每题一条：{"picks": [第几项，从 0 数]}，或者他自己的说法 {"text": …}。没答全就返回一句缺什么。"""
    answers = [str(a or "").strip() for a in answers] if isinstance(answers, list) else []
    if len(answers) != len(ask) or not all(answers):
        return f"没告诉它：一共 {len(ask)} 道题，answers 要每题一条、按顺序写，他没答到的先问他。\n{choices(ask)}"
    out = []
    for q, a in zip(ask, answers):
        labels, left, hit = [o["label"] for o in q["options"]], a, []
        for k in sorted(range(len(labels)), key=lambda k: -len(labels[k])):   # 长的先认，“全部导出”别认成“导出”
            if labels[k] and labels[k] in left:
                left = left.replace(labels[k], "", 1)
                hit.append(k)
        if not hit and re.fullmatch(r"[\d\s、，,和;；。]+", a) and all(0 < int(k) <= len(labels) for k in re.findall(r"\d+", a)):   # 报的是第几个
            hit, left = [int(k) - 1 for k in dict.fromkeys(re.findall(r"\d+", a))], ""
        out.append({"picks": sorted(hit)} if hit and not re.sub(r"[\s、，,和;；。]", "", left) and (q["multi"] or len(hit) == 1) else {"text": a[:500]})
    return out


def told_as(ask, got):
    """他选了什么，念给他听的。"""
    return "；".join(f"“{q['question'][:60]}”，" + ("、".join(f"“{q['options'][k]['label']}”" for k in g["picks"]) if "picks" in g else f"你说的是“{g['text'][:80]}”") for q, g in zip(ask, got))


class Asks:
    def __init__(self, file):
        self.file, self.last, self.used = file, None, {}   # last：(什么时候, 刚回过的那件)，他在另一边又回一遍时好告诉他； used：{编号: 什么时候用完的}，半小时内不再给别的用，免得照着旧话回“准 1”，准的却是刚来的另一件
        try:
            self.items = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.items = []   # {"n": 给他看的编号, "me": 谁在干, "told": 什么时候告诉他的, "answer": 他回的, 其余是助手送来的}

    def save(self):
        write_atomic(self.file, json.dumps(self.items, ensure_ascii=False, indent=1))
        self.file.chmod(0o600)

    def sync(self, me, items):
        """me 送来现在在等的。返回 (新来的, 不用等了的, 他回过的)。"""
        ids, have = {i["id"] for i in items}, {i["id"] for i in self.items}
        gone = [i for i in self.items if i["me"] == me and i["id"] not in ids]
        self.items, new = [i for i in self.items if i not in gone], []
        self.used |= {i["n"]: time.time() for i in gone}
        for i in items:
            if i["id"] not in have:
                busy = {x["n"] for x in self.items} | {n for n, at in self.used.items() if time.time() - at < 1800}
                n = next(n for n in range(1, 1000) if n not in busy)
                new.append({**i, "n": n, "me": me, "told": 0})
                self.items.append(new[-1])
        if new or gone:
            self.save()
        return new, gone, [{"id": i["id"], **i["answer"]} for i in self.items if i["me"] == me and i.get("answer")]

    def waiting(self):
        """还没回的。"""
        return [i for i in self.items if not i.get("answer")]

    def find(self, n=0):
        """n 不填：只有一件在等就是它。返回 (那件, 为什么没有)。"""
        now = self.waiting()
        hit = [i for i in now if i["n"] == n] if n else now
        if len(hit) == 1:
            return hit[0], ""
        at, i = self.last or (0, {})
        if time.time() - at < 1800 and (n == i["n"] or not now and not n):
            return None, ("" if now else "没有在等点头的。") + f"{i['me']}的 {i['n']} 号已经回过了，{'准了' if i['answer']['ok'] else '没准'}，不用再回。"
        return None, "没有在等点头的。" if not now else "不知道说的是哪件，问一句编号。在等的：\n" + self.list(now)

    def told(self, items):
        for i in items:
            i["told"] = i["told"] or time.time()
        self.save()

    def reply(self, i, ok, always=False, say="", answers=None, by=""):
        """always：这件活里这一类都不再问。by：不是他本人回的，写着是谁。"""
        i["answer"] = {"ok": bool(ok), "always": bool(always), "say": str(say or "")[:500]} | ({"answers": answers} if answers else {}) | ({"by": by} if by else {})
        self.last = time.time(), i
        self.save()
        return f"告诉{i['me']}了，" + ("它接着做。" if ok else "这一步它不做了。" if i.get("window") else "它跳过这一步，接着干别的。")

    def list(self, items=None):
        def one(i):
            does = "出了题，等他选" if i.get("ask") else "写好了计划，等他看" if i.get("kind") == "计划" else "要" + i["why"]
            return f"{i['n']} 号，{ON[i['me']]}（{i['project']}）{does}：{choices(i['ask']) if i.get('ask') else i['what'][:600]}"
        return "\n".join(map(one, self.waiting() if items is None else items)) or "没有在等点头的。"

    def wording(self, i):
        """发给他看的。只说大白话那一行，命令他问了才给（list 里有）。"""
        many, you = len(self.waiting()) > 1, "您" if i.get("to") == HER else "你"
        if i.get("window"):
            head, body, tail = {"题": ("停下来问你", choices(i.get("ask") or ()) or "题目不方便往外带，到电脑上看。", "直接回我选哪个，有别的想法也直接说。"),
                                "计划": ("写好了计划，等你看", i["what"][:1200], "回“可以”就照着做，想改哪儿直接说。"),
                                "框": ("弹了个框，等你同意", i["what"].partition("\n")[0][:200], "回“可以”就让它做，回“不行”就不做。" + ("两分钟没回它就先不做，接着干别的。" if i.get("short") else "") + "想看具体命令，跟我说一声。"),
                                }.get(i.get("kind"), ("等你点头", i["what"][:500], "回“可以”就做，回“不行”就不做，别的话我原样转给它。"))
            return (f"{ON[i['me']]}有个窗口{head}（{i['project']}" + (f"，你刚才说的是“{gist(i['task'])}”" if i["task"] else "") + f"）：\n{body[:1500]}\n{tail}在电脑上回也行，哪边先回算哪边。"
                    + (f"\n等你点头的不止一件，这是 {i['n']} 号，回的时候带上编号。" if many else ""))
        head = f"我在 {ON[i['me']]}干“{gist(i['task'])}”（{i['project']}），"
        if i["why"] == "问你一句":
            return f"{head}停下来问{you}：\n{i['what'][:500]}\n直接回我就行。" + (f"（{i['n']} 号）" if many else "")
        return (f"{head}到这一步要{i['why']}，等{you}点头：\n{i['what'].partition(chr(10))[0][:200]}\n回“可以”就做，回“不行”就跳过，回“都可以”就是这件活里{i['why']}都不再问。想看具体命令，跟我说一声。"
                + (f"\n等{you}点头的不止一件，这是 {i['n']} 号，回的时候带上编号。" if many else ""))
