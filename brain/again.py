"""接口断了、一时用不了，隔一会儿自己接着干，不等人来敲一句。开着的窗口（side.py 的 cut）、派来的活（worker.py、codex_bridge.py）、`xiaohei 干` 都用它。"""
import re

WAITS = (20, 60, 180, 600)   # 秒。隔这么久再试一次，都没接上才去叫他
GO_ON = "刚才接口断了，现在再试一次：从断的地方接着干，做过的先看一眼，别重做。这句是程序自动发的，不是用户说的，他没点过头的事还是没点头。"
SHORT_LIMIT = re.compile(r"(?:per minute|每分钟).*(?:retry|重试)", re.I)
THROTTLED = re.compile(r"(?:API Error:|unexpected status) 429(?!\d)|(?:Request rejected \(429\)\s*·?\s*|^\s*(?:429\s*)?)(?:(?:upstream )?rate limit exceeded|too many requests|请求过(?:于)?频)", re.I)
PASSING = re.compile(r"connection|econn|etimedout|timed? ?out|stopped (arriving|responding)|went to sleep|fetch failed|socket|overloaded|temporar|unavailable|high demand|at capacity|retry limit|stream disconnected|sending request|(?:API Error:|unexpected status) 5\d\d(?!\d)", re.I)   # 后头几样是 Codex 的说法；中转整站打不开回的是 404 Site unavailable
WHY = {"rate_limit": "用量到头了", "authentication_failed": "登录或者 Key 不管用了", "oauth_org_not_allowed": "登录或者 Key 不管用了", "account_on_hold": "账号被停了",
       "billing_error": "余额不够了", "model_not_found": "模型用不了", "invalid_request": "接口不收这段对话"}


def permanent(text):
    """有些接口用同一个 429 表示临时限流和余额不足，先看明确的拒绝原因。"""
    if re.search(r"(?:prompt|context|input|request|conversation|message) (?:is )?too long|context_length_exceeded", text, re.I):
        return "这段对话太长，接口不收了"
    if re.search(r"使用政策|内容违规|safeguard|usage polic|content[_ ]policy", text, re.I):
        return "接口说内容违规，不肯接着答"
    if re.search(r"insufficient[_ ](?:quota|balance|credits?)|credit balance is too low|余额不足|额度不足|billing_hard_limit_reached", text, re.I):
        return "余额或额度不够了"
    if SHORT_LIMIT.search(text):
        return None
    if re.search(r"hit your (?:usage )?limit|exceeded your current quota|额度用完", text, re.I):
        return WHY["rate_limit"]


def passing(error, text):
    """是不是等一会儿自己就好的。error 是 Claude Code 给的类别，text 是它报的那句。"""
    if error in ("server_error", "max_output_tokens"):
        return True
    if error not in ("", "unknown", "rate_limit") or permanent(text):
        return False
    return bool(THROTTLED.search(text) or PASSING.search(text) or error == "rate_limit" and SHORT_LIMIT.search(text))


def why(error, text):
    """跟他说为什么停了，大白话。"""
    if error in ("server_error", "max_output_tokens"):
        return "接口一直连不上"
    if reason := permanent(text):
        return reason
    if re.search(r"too long", text, re.I):
        return "这段对话太长，接口不收了"
    if error in ("", "unknown", "rate_limit") and (THROTTLED.search(text) or error == "rate_limit" and SHORT_LIMIT.search(text)):
        return "上游接口限流"
    return WHY.get(error) or "接口一直连不上"
