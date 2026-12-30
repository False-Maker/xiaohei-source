"""给小黑登记、删除认得的声音。录音由小黑自己录（跟它说“记住我的声音”），存在 server/data/新录音.wav。

    .venv/bin/python 声音.py 列表
    .venv/bin/python 声音.py 登记 主角色 https://录音的公网网址     豆包只收网址；登记完把那个文件删掉
    .venv/bin/python 声音.py 删除 乙号

豆包自己会留一份录音，删除只是标记成删除。没人登记时，听写自动回到不认人的那条线路。
"""
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "server" / "data"
VOICES = DATA / "声音.json"
NAMES = {"主角色": "voice_a", "乙号": "voice_b"}  # 交给豆包的只有代号，不给真名


def call(action, body):
    req = urllib.request.Request(f"https://openspeech.bytedance.com/api/proxy/invoke/?Action={action}",
                                 json.dumps(body).encode(), {"Content-Type": "application/json",
                                                             "X-Api-Key": (DATA / "doubao.key").read_text().strip()})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=30) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as e:
        data = json.loads(e.read() or b"{}")
    if (data.get("Result") or {}).get("Code") != 1000:
        sys.exit("没成：" + str((data.get("ResponseMetadata") or {}).get("Error") or data)[:300])
    return data["Result"]


def load():
    return json.loads(VOICES.read_text(encoding="utf-8")) if VOICES.exists() else []


def save(voices):
    if not voices:
        return VOICES.unlink(missing_ok=True)
    tmp = VOICES.with_suffix(".tmp")
    tmp.write_text(json.dumps(voices, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(VOICES)


def remove(who):
    for v in [v for v in load() if v["who"] == who]:
        call("UpdateVoiceprint", {"Action": 2, "SpeakID": v["id"]})
        save([x for x in load() if x["id"] != v["id"]])


def main(a):
    if a[:1] == ["列表"]:
        print("小黑认得：", "、".join(v["who"] for v in load()) or "还没有人")
        print("豆包账号里有", call("ListVoiceprint", {"Limit": 50, "Offset": 0}).get("TotalCount", 0), "个")
    elif a[:1] == ["登记"] and len(a) == 3 and a[1] in NAMES:
        new = call("UpdateVoiceprint", {"Action": 0, "SpeakerName": NAMES[a[1]], "AudioUrl": a[2]})
        remove(a[1])  # 重新登记：新的成了再删旧的
        save(load() + [{"who": a[1], "name": NAMES[a[1]], "id": new["SpeakID"]}])
        print("登记好了：", a[1])
    elif a[:1] == ["删除"] and len(a) == 2:
        remove(a[1])
        print("删了，小黑认得：", "、".join(v["who"] for v in load()) or "还没有人")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
