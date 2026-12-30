"""盯网站：每分钟看一次，连着几次打不开才喊，恢复了也说一声。Mac 自己断网时不算网站出事。"""
import asyncio
import json
import time

import aiohttp

from store import write_atomic

EVERY = 60          # 几秒看一次
NEED = 3            # 连着几次打不开才算出事
AGAIN = 600         # 没恢复的话，隔多久再喊
TIMES = 3           # 一次出事最多喊几遍
KEEP = 7 * 86400    # 出过的事记多久
ALIVE = ("https://www.baidu.com", "https://www.taobao.com")  # 用来判断是不是 Mac 自己没网


def minutes(sec):
    m = max(1, round(sec / 60))
    return f"{m} 分钟" if m < 60 else f"{m // 60} 小时 {m % 60} 分钟"


class Site:
    def __init__(self, name, urls):
        self.name, self.urls = name, [urls] if isinstance(urls, str) else list(urls)
        self.fails, self.since, self.why = 0, None, ""
        self.told, self.told_at, self.seen = 0, 0.0, None

    @property
    def down(self):
        return self.fails >= NEED

    def result(self, why, now):
        """记一次结果，返回 (要说的话, 刚结束的那次事故)。why 空着是正常，None 是这次看不了、不算数。"""
        if why is None:
            return "", None
        self.seen = now
        if not why:
            say, past = "", None
            if self.down:
                past = {"name": self.name, "start": self.since, "end": now, "why": self.why}
                say = f"{self.name} 恢复了，前后大概 {minutes(now - self.since)}。" if self.told else ""
            self.fails, self.since, self.why, self.told, self.told_at = 0, None, "", 0, 0.0
            return say, past
        self.fails, self.since, self.why = self.fails + 1, self.since or now, why
        if self.down and self.told < TIMES and now - self.told_at >= AGAIN:
            self.told, self.told_at = self.told + 1, now
            return f"出事了，{self.name} 打不开，{why}，已经 {minutes(now - self.since)}了。", None
        return "", None


class Watch:
    def __init__(self, sites, proxy=None, file=None):
        self.sites = [Site(n, u) for n, u in (sites or {}).items()]
        self.proxy, self.file, self.past = proxy, file, []
        if file and file.exists():
            try:
                self.past = json.loads(file.read_text(encoding="utf-8"))
            except ValueError:
                pass

    async def _get(self, url, proxy=None):
        """能打开返回空，打不开返回原因。"""
        try:
            async with aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=15)) as s:
                async with s.get(url, proxy=proxy) as r:
                    await r.read()
                    return f"报 {r.status} 错误" if r.status >= 400 else ""
        except asyncio.TimeoutError:
            return "一直没反应"
        except (aiohttp.ClientError, OSError):
            return "连不上"

    async def _online(self):
        return any(w not in ("一直没反应", "连不上") for w in await asyncio.gather(*(self._get(u) for u in ALIVE)))

    async def look(self, site):
        for url in site.urls:
            why = await self._get(url)
            if not why:
                continue
            if not await self._online():
                return None
            if self.proxy and why in ("一直没反应", "连不上") and not await self._get(url, self.proxy):
                return "国内直接连不上，走代理能开"
            return why
        return ""

    async def check(self, now=None):
        """把每个网站看一遍，返回要说的 [(网站, 话)]。"""
        found, out = await asyncio.gather(*(self.look(s) for s in self.sites)) if self.sites else [], []
        now = now or time.time()
        for s, why in zip(self.sites, found):
            say, past = s.result(why, now)
            if past:
                self.past = [p for p in self.past if now - p["end"] < KEEP] + [past]
                if self.file:
                    write_atomic(self.file, json.dumps(self.past, ensure_ascii=False, indent=1))
            if say:
                out.append((s, say))
        return out

    def report(self, since=None, now=None):
        """现在好不好，最近出过什么事。"""
        now = now or time.time()
        out = []
        for s in self.sites:
            if s.fails:
                state = f"打不开，{s.why}，已经 {minutes(now - s.since)}" if s.down else f"刚才有 {s.fails} 次没打开，{s.why}，还在看"
            else:
                state = "正常" if s.seen and now - s.seen < 5 * EVERY else "这会儿看不了，可能是电脑没网" if s.seen else "刚开始盯，还没看到结果"
            out.append(f"{s.name}：{state}。")
        for p in self.past:
            if p["end"] >= (since if since is not None else now - 86400):
                out.append(f"{p['name']} 在 {time.strftime('%m-%d %H:%M', time.localtime(p['start']))} 打不开过，{p['why']}，持续 {minutes(p['end'] - p['start'])}，已经恢复。")
        return "\n".join(out) or "没有在盯的网站。"
