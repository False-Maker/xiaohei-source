"""把模型回答里的 [开心] [前进] 这类标签拆成事件，剩下的才是要念的话。"""

EMOTIONS = {
    "平静": "neutral", "开心": "happy", "大笑": "laughing", "难过": "sad", "哭": "crying",
    "生气": "angry", "惊讶": "surprised", "喜欢": "loving", "害羞": "embarrassed",
    "思考": "thinking", "眨眼": "winking", "得意": "cool", "困": "sleepy", "疑惑": "confused",
}

# 标签 -> (动作名, 前后位移)。位移用来防止一路开下桌子。
MOVES = {
    "前进": ("forward", 1), "后退": ("back", -1), "左转": ("left", 0), "右转": ("right", 0),
    "摇摆": ("wiggle", 0), "转圈": ("spin", 0), "发抖": ("shake", 0),
}

BYE = "再见"
FACES = {"得意", "惊讶", "难过", "害羞", "困", "再见", "发抖", "转圈"}   # 微信自带的小表情也有这几个名字，打字时原样留着
PASS = "不接"        # 这句不是跟它说的，不吭声
MAX_MOVES = 12      # 一次回答最多几个动作
MAX_DRIFT = 2       # 一次回答里，离起点最多前后几步
MAX_TAG_LEN = 8     # 左括号后超过这么长还没闭合，就当普通文字


class TagParser:
    def __init__(self, keep=False):
        """keep：是打字不是念，不认识的方括号原样留着。"""
        self.keep = keep
        self.buf = ""
        self.moves = 0
        self.drift = 0

    def feed(self, chunk):
        """喂一段流式文字，返回事件列表。"""
        self.buf += chunk if self.keep else chunk.replace("【", "[").replace("】", "]")
        return self._drain(final=False)

    def flush(self):
        return self._drain(final=True)

    def _drain(self, final):
        out = []
        while self.buf:
            i = self.buf.find("[")
            if i < 0:
                self._text(out, self.buf)
                self.buf = ""
                break
            if i > 0:
                self._text(out, self.buf[:i])
                self.buf = self.buf[i:]
            j = self.buf.find("]")
            if j < 0:
                if not final and len(self.buf) <= MAX_TAG_LEN:
                    break  # 标签可能还没收完，等下一段
                self._text(out, self.buf if self.keep else self.buf[1:])
                self.buf = ""
                break
            self._tag(out, self.buf[1:j])
            self.buf = self.buf[j + 1:]
        return out

    @staticmethod
    def _text(out, s):
        if not s:
            return
        if out and out[-1]["t"] == "text":
            out[-1]["v"] += s
        else:
            out.append({"t": "text", "v": s})

    def _tag(self, out, raw):
        name = raw.strip()
        if self.keep and name in FACES:
            self._text(out, f"[{name}]")
        elif name in EMOTIONS:
            out.append({"t": "emotion", "v": EMOTIONS[name]})
        elif name in MOVES:
            action, step = MOVES[name]
            if self.moves >= MAX_MOVES or abs(self.drift + step) > MAX_DRIFT:
                return
            self.moves += 1
            self.drift += step
            out.append({"t": "tool", "name": "self.chassis.move", "args": {"action": action}})
        elif name == BYE:
            out.append({"t": "bye"})
        elif name == PASS and not self.keep:  # 微信上每句都是跟它说的，用不着
            out.append({"t": "pass"})
        elif self.keep:
            self._text(out, f"[{raw}]")
        # 其他方括号内容一律丢掉，不念出来
