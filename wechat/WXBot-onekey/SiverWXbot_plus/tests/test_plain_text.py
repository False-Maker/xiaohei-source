# -*- coding: utf-8 -*-
"""发到微信之前去掉显示不出来的记号：字一个不改，一行不少。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from plain_text import plain


class Plain(unittest.TestCase):
    def test_成对的加粗和行首的井号(self):
        for text, want in {"**结论：**可以": "结论：可以", "共**3**件，**两件**好了": "共3件，两件好了", "- **甲**：看 `a.py`": "- 甲：看 `a.py`", "**看 `a**b.py` 那行**，改了": "看 `a**b.py` 那行，改了",
                           "***很重要***": "很重要", "用Claude**不行**": "用Claude不行", "**Claude**GPT": "ClaudeGPT", "## 结论": "结论", "  ### 1. 改了**什么**": "1. 改了什么"}.items():
            self.assertEqual(plain(text), want)

    def test_不成对的_不是加粗的别碰(self):
        for text in ("改了 **/*.py", "**/*.py 和 **/*.js", "**/*.py、**/*.js", "src/**、docs/**", "2**3 和 4**5", "f(*a, **b)", "f(**a, **b)", "f(**a,**b)", "** 说明 **", "一个 ** 没下文", "**", "****",
                     "#123 号工单", "C# 写的", "#!/bin/sh", "a | b", "a | b\n---\nc", "- 一\n- 二", "", "`**x**`", "``a ` **b** ``", "1 * 2 * 3", "\\**x**"):
            self.assertEqual(plain(text), text)

    def test_代码块里一个字不动(self):
        code = "```md\n# 标题\n**粗**\n| a | b |\n|---|---|\n| 1 | 2 |\n```"
        self.assertEqual(plain("# 看\n" + code + "\n**好**"), "看\n" + code + "\n好")
        for text in ("~~~\n**a**\n```\n**b**\n~~~", "  ````\n```\n# x\n```\n  ````", "```\n**没收尾**"):
            self.assertEqual(plain(text), text)

    def test_表格一行一条_空格子跳过(self):
        table = "示例记录 3 条：\n\n| 姓名 | 示例 ID | 测试列 | 备注 |\n|---|:---:|---|---|\n| **示例甲** | FAKE001 | `XX|TEST` | |\n| 示例乙 | | EXAMPLE | 看 a\\|b |\n| | FAKE002 | | |\n| | | | |\n\n就这些。"
        self.assertEqual(plain(table), "示例记录 3 条：\n\n示例甲：示例 ID FAKE001，测试列 `XX|TEST`\n示例乙：测试列 EXAMPLE，备注 看 a|b\n示例 ID FAKE002\n\n就这些。")
        self.assertEqual(plain("a|b\n-|-\n1|2|多的\n3"), "1：b 2，多的\n3")

    def test_表头不会丢了没人说(self):
        self.assertEqual(plain("| 名单 |\n|---|\n| 甲 |\n| 乙 |"), "名单\n甲\n乙")
        self.assertEqual(plain("| 甲 | 乙 |\n|---|---|\n\n没有数据"), "甲，乙\n\n没有数据")

    def test_再跑一遍还是一样(self):
        text = "# 一\n| a | **b** |\n|---|---|\n| 1 | **2** |\n改了 **/*.py，**好了**"
        self.assertEqual(plain(plain(text)), plain(text))


if __name__ == "__main__":
    unittest.main()
