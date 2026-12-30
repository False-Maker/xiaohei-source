# -*- coding: utf-8 -*-
"""微信显示不出来的 Markdown 记号，发之前去掉：成对的 **、行首的 #、表格。字一个不改；代码块里、反引号里的不碰。"""
import re

FENCE = re.compile(r"\s*(`{3,}|~{3,})")
CODE = re.compile(r"(?<!`)(`+)(?!`).+?(?<!`)\1(?!`)")
HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+(?=\S)")
# 成对的才算。**/*.py、src/**、2**3、f(**a, **b) 这些不是加粗
BOLD = re.compile(r"(?<![\\*/])(?<![A-Za-z0-9_](?=\*\*\*?[A-Za-z0-9_]))\*\*(\*?)(?![\s*/])(.+?)(?<![\s*\\])(?<![,(=](?=\*\*\*?[A-Za-z0-9_]))\1\*\*(?![*/])")
RULE = re.compile(r"\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*")


def _cells(line):
    """表格的一行拆成几格，空格子也占着位置。"""
    line = line.strip()
    line = line[1:] if line.startswith("|") else line
    line = line[:-1] if line.endswith("|") and not line.endswith("\\|") else line
    out = [""]
    for bit in re.findall(r"\\.|`[^`]*`|.", line):
        if bit == "|":
            out.append("")
        else:
            out[-1] += "|" if bit == "\\|" else bit
    return [c.strip() for c in out]


def _row(names, cells):
    """“第一格：列名 值，列名 值”，空格子跳过。比表头多出来的格子只写值。"""
    names = names + [""] * (len(cells) - len(names))
    rest = "，".join(f"{n} {c}".strip() for n, c in zip(names[1:], cells[1:]) if c)
    return "：".join(filter(None, (cells[0], rest)))


def _inline(line):
    """一行里的加粗和标题记号，反引号里的先挪开。"""
    kept = []
    line = CODE.sub(lambda m: kept.append(m[0]) or f"\0{len(kept) - 1}\0", HEADING.sub("", line))
    return re.sub(r"\0(\d+)\0", lambda m: kept[int(m[1])], BOLD.sub(r"\2", line))


def plain(text):
    lines, out, i, fence = str(text or "").split("\n"), [], 0, ""
    while i < len(lines):
        line, i = lines[i], i + 1
        mark = FENCE.match(line)
        if fence or mark:
            if not fence:
                fence = mark[1]
            elif mark and mark[1].startswith(fence) and not line.strip().strip(fence[0]):
                fence = ""
            out.append(line)
            continue
        below = lines[i] if i < len(lines) else ""
        if "|" in line and "|" in below and RULE.fullmatch(below) and len(names := _cells(line)) == len(_cells(below)):
            i, had = i + 1, len(out)
            while i < len(lines) and "|" in lines[i] and not FENCE.match(lines[i]):
                if said := _row(names, _cells(lines[i])):
                    out.append(_inline(said))
                i += 1
            if len(names) == 1 or len(out) == had:       # 只有一列、只有表头的，表头自己也得留着
                out.insert(had, _inline("，".join(filter(None, names))))
            continue
        out.append(_inline(line))
    return "\n".join(out)
