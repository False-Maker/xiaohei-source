"""记事本：电脑那边干过的事，一件一条，按天存。桌上的小黑被问到“前几天怎么定的”就来翻。"""
import json
import re
from datetime import datetime, timedelta

from names import MAC
from store import grams, one_line, split, whole, write_atomic
from workspace import HER

KEEP_DAYS = 30

PASTED = re.compile(r"<pasted_content[^>]*>.*?(</pasted_content[^>]*>|$)", re.S)   # 贴进来的常带着账号，一眼能看到的地方不放


class Notebook:
    def __init__(self, root):
        self.dir = root / "记事本"

    def _load(self, f):
        return {e["id"]: e for e in map(json.loads, f.read_text(encoding="utf-8").splitlines())} if f.exists() else {}

    def add(self, items, where=""):
        """同一件事再来一次就换成新的结论。where：是谁干的，不写就是 Mac小黑。"""
        days, oldest = {}, f"{datetime.now() - timedelta(days=KEEP_DAYS):%Y-%m-%d}"
        for e in items:
            day = str(e["at"])[:10]
            if re.fullmatch(r"\d{4}-\d\d-\d\d", day) and day >= oldest:
                days.setdefault(day, []).append({"id": one_line(e["id"], 80), "at": one_line(e["at"], 19), "project": one_line(e["project"], 40),
                                                 "ask": one_line(e["ask"], 300), "result": one_line(e["result"], 1200),
                                                 **({"where": where} if where else {}), **({"hers": True} if e.get("hers") else {})})
        for day, new in days.items():
            f = self.dir / f"{day}.jsonl"
            all_ = self._load(f)
            for e in new:
                if all_.get(e["id"], {}).get("hers"):   # 后来补的结论不能抹掉原来的记号
                    e["hers"] = True
                all_[e["id"]] = e
            write_atomic(f, "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in sorted(all_.values(), key=lambda e: e["at"])))
        for f in self.dir.glob("*.jsonl") if self.dir.exists() else ():
            if f.stem < oldest:
                f.unlink()
        return sum(map(len, days.values()))

    def _tail(self, days, limit):
        """最近几天里最后干的几件，每件前头写好什么时候、谁、哪个项目。"""
        now, all_ = datetime.now(), []
        for k in range(days):
            all_ += self._load(self.dir / f"{now - timedelta(days=k):%Y-%m-%d}.jsonl").values()
        return [(e, f"{e['at'][5:16].replace('T', ' ')} {e.get('where') or MAC}，{e['project']}：") for e in sorted(all_, key=lambda e: e["at"])[-limit:]]

    def lately(self, days=2, limit=20):
        """最近干的，一件一行：[(什么时候, 一句话)]。几个小黑一开口就该知道的。"""
        return [(e["at"], f"{who}{PASTED.sub('（贴了一段）', e['ask'])[:80]} → {e['result'][:160]}") for e, who in self._tail(days, limit)]

    def heads(self, days=2, limit=12):
        """同上，一件只写个头，给电脑上干活的带着：派来的只写结论，他亲口说的带上原话。"""
        first = lambda s, n: re.split(r"(?<=[。！？])", " ".join(re.sub(r"[*#`]", "", PASTED.sub("（贴了一段）", s)).split()))[0][:n]
        return [(e["at"], who + ("" if re.match(r"（[^）]{1,12}派来的）", e["ask"]) else first(e["ask"], 30) + " → ") + first(e["result"], 60)) for e, who in self._tail(days, limit)]

    def since(self, at, limit=300):
        """at 以后干过的，一件一行，夜里自己迭代时翻。"""
        return [f"{e['at'][5:16].replace('T', ' ')} {e.get('where') or MAC}，{e['project']}：{e['ask'][:120]} → {e['result'][:200]}"
                for f in sorted(self.dir.glob("*.jsonl")) if f.stem >= at[:10] for e in self._load(f).values() if e["at"] >= at][-limit:]

    def last(self, project, days=7):
        """这个项目最近一次是谁干的，没记过就是空。"""
        for k in range(days):
            hits = [e for e in self._load(self.dir / f"{datetime.now() - timedelta(days=k):%Y-%m-%d}.jsonl").values() if e["project"] == project]
            if hits:
                return max(hits, key=lambda e: e["at"]).get("where") or MAC
        return ""

    def find(self, project="", days=7, words="", limit=8, home=True):
        now, all_ = datetime.now(), []
        for k in range(max(1, min(int(days), KEEP_DAYS))):
            all_ += self._load(self.dir / f"{now - timedelta(days=k):%Y-%m-%d}.jsonl").values()
        hits = [e for e in all_ if not project or e["project"] == project]
        if not home:   # 群里翻的，整件先拿掉，连“没找到，给最近几条”也带不进去
            hits = [e for e in hits if not e.get("hers") and not HER.search(e["project"] + e["ask"] + e["result"])]
        each, head = split(words), ""
        want = set().union(*each)
        if want and hits:
            here = {e["id"]: want & grams(e["project"] + e["ask"] + e["result"]) for e in hits}
            near = {k: len(h) / len(want) for k, h in here.items()}
            good = [e for e in hits if near[e["id"]] >= 0.4 or whole(each, here[e["id"]])]
            if good:
                good.sort(key=lambda e: e["at"], reverse=True)
                hits = sorted(good, key=lambda e: -round(near[e["id"]], 1))[:limit]  # 一样沾边的，近的在前
            else:
                head = "没找到沾边的，下面是最近的几条，对不上就照实说没记。\n"
        hits = sorted(hits, key=lambda e: e["at"], reverse=True)[:limit]
        if not hits:
            return f"{project or '电脑那边'}这 {days} 天没有记下什么。只记登记过的项目，最多留 {KEEP_DAYS} 天。"
        room = max(200, 4000 // len(hits))
        return head + "\n".join(f"【{e['at'][5:16].replace('T', ' ')} {e['project']}，{e.get('where') or MAC}】交代的是：{e['ask'][:150]}\n结果：{e['result'][:room]}" for e in hits)
