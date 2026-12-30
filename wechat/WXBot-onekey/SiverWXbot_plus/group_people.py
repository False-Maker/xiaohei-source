# -*- coding: utf-8 -*-
"""群里谁是谁、消息里 @ 的是谁。都按微信编号当场认，改了昵称、群昵称、备注也认得。纯函数，不碰微信界面、不联网。

昵称和备注在微信库的 contact 表，群主在 chat_room.owner，群昵称和谁是管理员在 chat_room.ext_buffer 里（protobuf：每个成员一段，1 是编号，2 是群昵称，3 是标记）。
被 @ 的人，微信记在消息的 source 里（atuserlist），正文里只有“@昵称”和一个特殊空格。
"""
import re

LIST = re.compile(r"<atuserlist>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</atuserlist>", re.S)
SPOT = re.compile(r"@[^@\u2005\n]+(?=\u2005|\s*$)")
END = r"(?=[\u2005\s]|$)"
ADMIN = 2048                 # 标记里的这一位是管理员


def _fields(data):
    """protobuf 拆一层：一段一段给出 (第几栏, 数字或者字节)。认不得的就停。"""
    at = 0

    def number():
        nonlocal at
        n = shift = 0
        while True:
            one = data[at]
            at += 1
            n |= (one & 127) << shift
            shift += 7
            if one < 128:
                return n
    while at < len(data):
        key = number()
        if key & 7 == 0:
            yield key >> 3, number()
        elif key & 7 == 2:
            size = number()
            yield key >> 3, data[at:at + size]
            at += size
        else:
            return


def cards(data):
    """{编号: (群昵称, 是不是管理员)}，没设群昵称的是空的。"""
    out = {}
    try:
        for n, one in _fields(bytes(data or b"")):
            if n == 1 and isinstance(one, bytes):
                got = dict(_fields(one))
                flags = got.get(3)
                out[got[1].decode("utf-8")] = (got.get(2) or b"").decode("utf-8"), isinstance(flags, int) and bool(flags & ADMIN)
    except (IndexError, KeyError, UnicodeDecodeError, AttributeError):
        pass
    return out


def members(conn, room, me=""):
    """这个群现在都有谁：[{wxid, me, names, role}]。names 头一个是聊天记录里显示的那个，后面是别的叫法；role 是群主、管理员，别人是空的。conn 是打开的 contact.db。"""
    found = conn.execute("SELECT id, ext_buffer, owner FROM chat_room WHERE username = ?", (room,)).fetchone()
    if not found:
        return []
    card = cards(found[1])
    rows = conn.execute("SELECT c.username, c.remark, c.nick_name FROM chatroom_member m JOIN contact c ON c.id = m.member_id WHERE m.room_id = ? ORDER BY m.rowid", (found[0],)).fetchall()
    of = lambda w: card.get(w, ("", False))
    return [{"wxid": w, "me": w == me, "names": list(dict.fromkeys(filter(None, (remark, name, of(w)[0])))) or [w], "role": "群主" if w == found[2] else "管理员" if of(w)[1] else ""} for w, remark, name in rows]


def at_ids(source):
    """消息的 source → 被 @ 的编号。"""
    got = LIST.search(source or "")
    return tuple(filter(None, re.split(r"[,;\s]+", got[1]))) if got else ()


def at_who(text, ids, names):
    """正文里每个 @ 的是哪个编号：{"@某人": 编号}。names(编号) 给出这人现在的几个叫法；都对不上、又只剩这一个的，是刚改了名的。两个人撞了名的不认。"""
    out, left = {}, []
    for one in ids:
        spot = next((f"@{n}" for n in names(one) if re.search(re.escape(f"@{n}") + END, text)), "")
        if spot:
            out[spot] = "" if spot in out else one
        else:
            left.append(one)
    spots = [s for s in SPOT.findall(text) if s not in out]
    if len(left) == len(spots) == 1:
        out[spots[0]] = left[0]
    return {spot: one for spot, one in out.items() if one}
