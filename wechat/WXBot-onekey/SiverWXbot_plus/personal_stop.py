"""个人微信启动闸。面板运行在 Windows，跟 WSL 的上线脚本看同一份文件。"""
from pathlib import Path


# 仅用于还原原有安装层级下的检测逻辑。
FLAG = Path(__file__).resolve().parents[3] / 'xiaohei/data/个人微信停用'
STOPPED = '个人微信已停用，没动。私聊和通知走官方入口。'


def disabled():
    try:
        FLAG.lstat()
    except FileNotFoundError:
        try:
            return not FLAG.parent.is_dir()
        except OSError:
            return True
    except OSError:
        pass  # 目录不可读、断开的链接等都不能当作恢复授权
    return True
