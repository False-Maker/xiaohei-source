# -*- coding: utf-8 -*-
"""主角色、乙号以外的人派的活，干到一半停下来要点头时，在群里问派活的那个人。他俩派的一路不拦，用不着这个。

停下来的是小助手那头的 guard.py：上线、删东西、推代码、连别的机器这些。它把要问的留在小助手里，这儿取来在群里问，答复送回去。
认人只看微信编号，编号是派活时自己记下的，不看小助手给的称呼。一个人一回只问一件，答完再问下一件，免得“可以”不知道答的是哪件。
正问着的存着盘：重启了接着等，停着的工夫回的那句补送一次（agent_glue 的 _catch_up）。
"""
import json
import threading
from datetime import datetime, timedelta

import agent_tasks
import pass_on

EVERY = 5            # 秒。有这种活在干的时候，多久去看一眼
SKEW = timedelta(seconds=2)      # 微信记的钟点和这台电脑的钟最多差这么多
JUST = 300           # 秒。刚问完这么久以内，只回“可以”就算；再晚要喊小黑或者引用，免得跟别人说的“可以”被当成点头
TRIES = 3            # 群里没发出去，最多来几次
COMMAND = 300        # 命令最多带多长给他看
YES = {"可以", "可以的", "可以做", "行", "好", "好的", "准", "准了", "同意", "没问题", "做吧", "ok"}
ALWAYS = {"都可以", "这类都可以", "以后都可以", "都准", "都行"}
NO = {"不行", "不可以", "不准", "不同意", "不要", "不要做", "别做", "别", "跳过", "先别", "先别做", "先不做"}
MORE = "这句我没敢当成同意。同意就只回“可以”，不同意就回“不行”。"
GONE = "那一步已经不等了，不用回了。"
LOST = "没送到，再回一遍。"
DONE = {"yes": "好，我接着做。", "always": "好，这件活里这一类都不再问了。", "no": "行，这一步跳过。"}


def question(q, job):
    """在群里怎么问，说给谁听由发的时候艾特。第一行是干活的那个写的大白话，后面是真要跑的命令，两样都给看。"""
    first, _, more = str(q.get("what") or "").partition("\n")
    more = " ".join(more.split())
    more = more[:COMMAND] + ("…" if len(more) > COMMAND else "")
    return pass_on.clean("\n".join(filter(None, (
        f"「{job['project']}」那件我停下来了，要你点头（{q.get('why') or '要做一步'}）：", first.strip(), more and f"要跑的是：{more}",
        "回“可以”就做，“不行”就跳过，“都可以”是这件活里这类都不再问。"))))[0]


class Asks:
    def __init__(self, path=""):
        self.path, self.done, self._lock, self._tries = path, set(), threading.Lock(), {}
        self.now = self._read()                  # {(群, 编号): 正问着的那件}
        self.back = set(self.now)                # 重启前问的，还没去找停着的工夫回没回

    def _read(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                return {(r["group"], r["by"]): {"id": r["id"], "job": r.get("job"), **{k: datetime.fromisoformat(r[k]) for k in ("time", "seen")}} for r in json.load(f)}
        except (OSError, ValueError, KeyError, TypeError):
            return {}

    def _keep(self):
        """存盘。存不了就算了，内存里还有，只是重启会忘。"""
        try:
            if self.path:
                agent_tasks.write_json(self.path, [{"group": g, "by": w, "id": q["id"], "job": q.get("job"), "time": q["time"].isoformat(), "seen": q["seen"].isoformat()} for (g, w), q in self.now.items()])
        except OSError:
            pass

    def fresh(self, items, jobs):
        """小助手那头现在等着的 → 该去群里问的 [(群, 编号, 那件, 哪件活)]，一个人最多一件。已经不等了的顺手忘掉。"""
        jobs, live, out = {j["id"]: j for j in jobs}, {q["id"] for q in items}, []
        with self._lock:
            # 官方回执可能只带问题号；群账另核原任务，不能因问题号复用保留旧等待。
            bindings = {(q["id"], q.get("job"), j["group"], j["by"]) for q in items if (j := jobs.get(q.get("job")))}
            kept = {k: q for k, q in self.now.items() if q["id"] in live and
                    (not q.get("job") or (q["id"], q["job"], *k) in bindings)}
            if len(kept) != len(self.now):
                self.now = kept
                self._keep()
            self.done &= live
            for q in sorted(items, key=lambda q: q.get("at") or 0):
                j = jobs.get(q.get("job"))
                if j and q["id"] not in self.done and (j["group"], j["by"]) not in self.now and all(o[:2] != (j["group"], j["by"]) for o in out):
                    out.append((j["group"], j["by"], q, j))
        return out

    def again(self, q):
        """这回没发出去，过会儿还来不来。"""
        self._tries[q["id"]] = self._tries.get(q["id"], 0) + 1
        return self._tries[q["id"]] < TRIES

    def abandon(self, q):
        """没问成，不等回答，也不再刷同一个问题。"""
        with self._lock:
            self.done.add(q["id"])

    def asked(self, group, wxid, q):
        """真发到群里了才开始等他回。"""
        with self._lock:
            self.now[(group, wxid)] = {"id": q["id"], "job": q.get("job"), "time": datetime.now(), "seen": datetime.now()}      # seen：到哪句为止已经回过他“分不清”了
            self._keep()

    def heard(self, group, wxid, said, named=False, at=None):
        """他这句是不是在答：yes、always、no、more（同意里夹着别的话）、None 不相干。named：喊了小黑或引用了他。"""
        with self._lock:
            q = self.now.get((group, wxid))
        when = at or datetime.now()
        if not q or not named and when - q["time"] > timedelta(seconds=JUST) or when < q["time"] - SKEW:      # 问之前说的不算
            return None
        word = agent_tasks.bare(said).lower()
        got = "always" if word in ALWAYS else "yes" if word in YES else "no" if word in NO else None
        if got:
            return got
        if not named:
            return None
        return "no" if word.startswith(("不行", "不可以", "不准", "不同意")) else "more" if word.startswith(("可以", "同意", "准")) else None

    def answer(self, group, wxid, how, said, send, *, expected=None):
        """照他答的办，返回要在群里说的话。send(编号, 让不让, 这类都让, 带的话)：送回小助手，返回那头还在不在等。"""
        with self._lock:
            if expected is not None and self.now.get((group, wxid)) is not expected:
                return GONE
            if how == "more":
                if q := self.now.get((group, wxid)):
                    q["seen"] = datetime.now() + SKEW
                    self._keep()
                return MORE
            q = self.now.pop((group, wxid), None)            # 先拿走：两条线程同时来答的，只送一次
            if not q:
                return GONE
            self.done.add(q["id"])
        try:
            there = send(q["id"], how != "no", how == "always", said.strip()[:300] if how == "no" and agent_tasks.bare(said).lower() not in NO else "")
        except Exception:
            with self._lock:
                self.done.discard(q["id"])
                self.now.setdefault((group, wxid), q)
            return LOST
        with self._lock:
            self._keep()
        return DONE[how] if there else GONE
