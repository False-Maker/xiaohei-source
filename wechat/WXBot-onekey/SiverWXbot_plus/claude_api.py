# -*- coding: utf-8 -*-
"""让 agent_core 能用 Claude：把它发的 Responses 格式翻成 Claude 自己的 Messages 格式，再翻回来。

通过本机助手的 /v1/messages 接口请求模型。两端使用相同的 XIAOHEI_CHAT_MODEL。
``ClaudeFirst`` 管退回：Claude 没成，当场换成 GPT 接着答同一句，已经用过的工具不会再用一遍。
"""
import os
import json
import re
import threading
import time
from types import SimpleNamespace as NS

import requests

MODEL = os.environ.get("XIAOHEI_CHAT_MODEL", "configure-your-model")
ANSWER_MAX = 4000            # 一次最多写多少 token
SEARCHES = 5
RESUME = 3                   # 联网搜索时间长了它会先停一下，最多接着要几次（小助手那头用不上）
TRIES, REST = 3, 300         # 连着几句没成，就歇多少秒再试
SEARCHED = re.compile(r"(?m)^[ \t*_#]*Sources[ \t*_]*[:：]")      # 小助手不说搜没搜，搜过的末尾有这么一行
DONE = "已经办好、发出去了，不用再说什么，回一个“好”就行。"


class Claude:
    """样子跟 OpenAI 客户端一样，只有 ``responses.create`` 这一样。"""

    def __init__(self, url, key):
        self.url, self.key, self.responses = url.rstrip("/") + "/messages", key, self

    def create(self, model, input, timeout=90, tools=(), tool_choice="auto", reasoning=None, **_):
        system, messages = [], []

        def add(role, blocks):
            if messages and messages[-1]["role"] == role:
                messages[-1]["content"] += blocks
            else:
                messages.append({"role": role, "content": list(blocks)})
        for i in input:
            if i.get("role") == "system":
                system.append(i["content"])
            elif i.get("role") == "user":
                add("user", self._blocks(i["content"]))
            elif i.get("type") == "claude":
                add("assistant", i["content"])
            elif i.get("type") == "function_call_output":
                add("user", [{"type": "tool_result", "tool_use_id": i["call_id"], "content": i["output"]}])
        body = {"model": model, "max_tokens": ANSWER_MAX, "system": "\n\n".join(system), "messages": messages}
        if reasoning:
            body["output_config"] = {"effort": reasoning["effort"]}
        if tools:
            body |= {"tools": [self._tool(t) for t in tools], "tool_choice": {"type": tool_choice}}
        blocks = []
        for _ in range(RESUME):
            got = self._post(body, timeout)
            blocks += got["content"]
            if got.get("stop_reason") != "pause_turn":
                break
            body["messages"] = messages + [{"role": "assistant", "content": blocks}]
        if got.get("stop_reason") == "refusal":
            raise RuntimeError("Claude 没肯答")
        return NS(output=self._output(blocks), output_text="".join(b["text"] for b in blocks if b.get("type") == "text"))

    def _post(self, body, timeout):
        with requests.Session() as s:
            s.trust_env = "//127.0.0.1" not in self.url          # 电脑开着系统代理，本机地址不能走代理
            r = s.post(self.url, json=body, timeout=(5, timeout), headers={"x-api-key": self.key, "anthropic-version": "2023-06-01"})
        if not r.ok:
            raise RuntimeError(f"Claude 接口 {r.status_code}：{r.text[:200]}")
        return r.json()

    @staticmethod
    def _blocks(content):
        """他说的：光是字，或者字和图掺着的。"""
        if isinstance(content, str):
            return [{"type": "text", "text": content}]
        out = []
        for part in content:
            if part["type"] == "input_image":
                kind, data = re.fullmatch(r"data:(image/[a-z]+);base64,(.+)", part["image_url"], re.S).groups()
                out.append({"type": "image", "source": {"type": "base64", "media_type": kind, "data": data}})
            else:
                out.append({"type": "text", "text": part["text"]})
        return out

    @staticmethod
    def _tool(t):
        if t["type"] == "web_search":
            return {"type": "web_search_20250305", "name": "web_search", "max_uses": SEARCHES}
        return {"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}

    @staticmethod
    def _output(blocks):
        """这一轮原样装进一个 message 里，下一轮要一字不差地带回去；工具调用另列出来给 agent_core 看。"""
        whole = {"type": "claude", "content": blocks}
        out = [NS(type="message", model_dump=lambda **_: whole)]
        for b in blocks:
            if b.get("type") == "tool_use":
                out.append(NS(type="function_call", name=b["name"], arguments=json.dumps(b["input"], ensure_ascii=False), call_id=b["id"],
                              model_dump=lambda **_: {"type": "seen"}))
            elif b.get("type") == "server_tool_use" or SEARCHED.search(b.get("text") or ""):
                out.append(NS(type="web_search_call"))
        return out


def as_gpt(input):
    """Claude 答到一半换 GPT：它说过的话、用过的工具翻成 GPT 认得的，GPT 就知道哪些已经办了，不会再办一遍。"""
    out = []
    for i in input:
        if i.get("type") == "claude":
            for b in i["content"]:
                if b.get("type") == "text" and b["text"].strip():
                    out.append({"role": "assistant", "content": b["text"]})
                elif b.get("type") == "tool_use":
                    out.append({"type": "function_call", "call_id": b["id"], "name": b["name"], "arguments": json.dumps(b["input"], ensure_ascii=False)})
        elif i.get("type") != "seen":
            out.append(i)
    return out


class Rest:
    """连着几句没成就歇一阵再试，免得每句都白等。所有群共用一个。"""

    def __init__(self, log=print):
        self.log, self.n, self.until, self._lock = log, 0, 0.0, threading.Lock()

    def resting(self):
        return time.monotonic() < self.until

    def ok(self):
        with self._lock:
            self.n = 0

    def failed(self):
        with self._lock:
            self.n += 1
            if self.n < TRIES or self.resting():
                return
            self.until = time.monotonic() + REST
        self.log(f"Claude 连着 {self.n} 句没成，歇 {REST // 60} 分钟，这会儿都用 GPT 答")


class ClaudeFirst:
    """一句话用一个：先问 Claude，没成就当场换 GPT，换了就一直用到这句答完。

    claude()：给出 Claude 客户端；backup()：给出 (OpenAI 客户端, 模型名, 思考强度)。by：这句现在是谁在答，写日志用。
    timeout 两边各算各的：Claude 等这么久没成，GPT 再等这么久。reasoning 带了的，换过去也照那个深浅想。
    """

    def __init__(self, claude, backup, rest, log=print):
        self.claude, self.backup, self.rest, self.log, self.responses = claude, backup, rest, log, self
        self.by, self._on, self._why = "Claude", None, "Claude 歇着" if rest.resting() else ""

    def create(self, input, timeout=90, **k):
        if not self._why:
            try:
                self._on = self._on or self.claude()
                got = self._on.create(input=input, timeout=timeout, **k)
                if not any(o.type == "function_call" for o in got.output):       # 一句答完才算成了，中途用工具的不算
                    self.rest.ok()
                return got
            except Exception as ex:
                self._why = "Claude 没成"
                self.log(f"Claude 没成，这句换 GPT 答：[{type(ex).__name__}] {str(ex)[:200]}")
                self.rest.failed()
        (client, model, effort), asked = self.backup(), k.pop("reasoning", None)
        self.by = f"{model}（{self._why}）"
        if effort:
            k["reasoning"] = asked or {"effort": effort}
        return client.responses.create(**{**k, "model": model, "input": as_gpt(input), "timeout": timeout})

    def leave(self, input):
        """要发的话已经定了，不用它再往下说：告诉它收尾，免得白占着一个名额等一分钟。不等它，成不成都行。"""
        if self._why or not self._on:
            return None

        def go():
            try:
                self._on.create(MODEL, input, timeout=60)
                self.rest.ok()
            except Exception as ex:
                self.log(f"没跟 Claude 说成收尾，它自己过一分钟会停：[{type(ex).__name__}] {str(ex)[:100]}")
        t = threading.Thread(target=go, daemon=True, name="leave")
        t.start()
        return t
