"""让 Claude Code 开工、干完、停下来问的时候，往小助手这儿报一声，桌面小黑才知道。

两台电脑的小助手都用它。弹框、选择题另走一条：叫 `xiaohei 弹框` 去问他，替他回；接口断了叫 `xiaohei 断了`，隔一会儿让它接着干。只往 Claude Code 的设置里加，别的一个字不动，头一回加之前原样存一份。
"""
import json
import os
import shlex
import shutil
from pathlib import Path

ASKS = "AskUserQuestion|ExitPlanMode"
WHEN = {"UserPromptSubmit": "", "Stop": "", "SessionEnd": "", "Notification": "permission_prompt|elicitation_dialog", "PreToolUse": ASKS, "PostToolUse": ASKS}
DUTY = {"Stop": ("守着", 75000)}   # 只有 Mac 上加：说完一轮就替总控守着，别处有事把窗口叫醒（duty.py）
OWN = {"PermissionRequest": ("弹框", 75000), "StopFailure": ("断了", 3600)}   # 叫小黑命令的：要弹框让人点、让人选的时候；接口出错停在半路的时候。后面是最多等多少秒


def command(url):
    # 带上是 Orca 的哪个终端，他从微信上回的话才打得进去；窗口里用命令跑的 claude 也带着同一个终端，靠后一个分开
    return f"curl -s -m 2 --noproxy '*' -X POST -H 'Content-Type: application/json' -H \"X-Orca: $ORCA_TERMINAL_HANDLE $CLAUDE_CODE_ENTRYPOINT\" --data-binary @- {url} >/dev/null 2>&1 || true"


def add(f, url, cmd, more={}):
    """缺哪个补哪个，返回补了哪些。cmd 是小黑命令的位置，more 是这台电脑上另外要加的。设置读不懂就报错，不碰它。"""
    f = Path(os.path.realpath(f))
    text = f.read_text(encoding="utf-8") if f.exists() else ""
    data = json.loads(text) if text.strip() else {}
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict) or not all(isinstance(v, list) for v in hooks.values()):
        raise ValueError("Claude Code 设置里的 hooks 不是认得的样子")
    have = {k: [h for g in v for h in (g.get("hooks") if isinstance(g, dict) else None) or []] for k, v in hooks.items()}
    lack = [k for k in WHEN if url not in json.dumps(have.get(k) or [])]
    old = [h for k in WHEN for h in have.get(k) or [] if url in str(h.get("command")) and str(h["command"]).startswith("curl ") and h["command"] != command(url)]
    own = OWN | more
    ask = {k: f"python3 {shlex.quote(str(cmd))} {do}" for k, (do, _) in own.items()}
    mine = [k for k in own if ask[k] not in [h.get("command") for h in have.get(k) or []]]
    if not (lack or old or mine):
        return []
    for h in old:
        h["command"] = command(url)
    for k in mine:   # asyncRewake：不占着窗口，等完了把它叫醒
        hooks.setdefault(k, []).append({"hooks": [{"type": "command", "command": ask[k], "timeout": own[k][1]} | ({"asyncRewake": True} if k != "PermissionRequest" else {})]})
    for k in lack:
        hooks.setdefault(k, []).append(({"matcher": WHEN[k]} if WHEN[k] else {}) | {"hooks": [{"type": "command", "command": command(url), "timeout": 3}]})
    kept, new = f.with_name(f.name + ".小黑加钩子前"), f.with_name(f".{f.name}.小黑")
    if text and not kept.exists():
        shutil.copy2(f, kept)
        kept.chmod(0o600)
    f.parent.mkdir(parents=True, exist_ok=True)
    new.touch(0o600)
    new.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if f.exists():
        shutil.copymode(f, new)
    if (f.read_text(encoding="utf-8") if f.exists() else "") != text:   # 刚好别人也在改，下回再来
        new.unlink()
        return []
    os.replace(new, f)
    return lack + mine + ["写法换新"] * bool(old)
