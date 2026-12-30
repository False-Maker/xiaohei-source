"""检查 Git 暂存区内的实际文件，只报告路径和类别。"""
import json
import re
import runpy
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WX = ROOT / 'wechat/tools/check_archive.py'


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)


def allowed(name):
    if name in {'.gitignore', 'README.md', 'xiaohei', 'setup.sh', '停止.sh', '叫醒.sh', '启动.sh', '喊我.sh', '开机.sh',
                'tools/check_source.py', 'server/config.example.yaml', 'server/docker-compose.yml',
                'brain/config.example.json', 'brain/persona.example.md', 'brain/others.example.json',
                'brain/requirements.txt', 'wake/labels.example.json', 'firmware/UPSTREAM.md',
                'firmware/LICENSE.upstream', 'firmware/xiaohei-bot/config.json', 'cloud/Dockerfile',
                'cloud/compose.yml', 'cloud/nginx.conf', 'cloud/join/.gitignore', 'cloud/join/README.md',
                'pc/README.md', 'pc/INSTALL.md'}:
        return True
    if name in {'firmware/xiaohei-bot/ear_model.h', 'firmware/xiaohei-bot/ear_quiet.h'}:
        return False
    return bool(re.fullmatch(
        r'brain/\w+\.py|pc/\w+\.(sh|ps1)|server/xiaohei_\w+/\w+\.py|'
        r'cloud/\w+\.(sh|py)|cloud/join/[\w-]+\.(py|service|socket|conf|html)|'
        r'firmware/(?:preview/(?:stub/(?:\w+/)?)?|xiaohei-bot/)?[\w-]+\.(py|cc|h|sh)|'
        r'(?:wake|夜里)/\w+\.(cc|sh|py)', name))


def main():
    rules = runpy.run_path(str(WX))['PATTERNS']
    subprocess.run([sys.executable, '-IB', str(WX)], check=True)
    records = git('ls-files', '-sz').split(b'\0')[:-1]
    errors = []
    for row in records:
        meta, name = row.decode().split('\t', 1)
        mode, oid, stage = meta.split()
        if name.startswith('wechat/'):
            continue
        if mode not in {'100644', '100755'} or stage != '0' or not allowed(name):
            errors.append((name, '不属于源码或接入文件'))
            continue
        data = git('cat-file', 'blob', oid)
        if b'\0' in data or len(data) > 1024 * 1024:
            errors.append((name, '非预期的二进制或大小'))
            continue
        text = data.decode()
        if name.endswith('.json'):
            obj = json.loads(text)
            if name == 'brain/config.example.json' and (obj.get('projects') != {} or obj.get('sites') != {} or 'brain_url' in obj):
                errors.append((name, '连接或项目配置应留空'))
            if name == 'brain/others.example.json' and obj != {'Mac小黑': {}, 'Win小黑': {}}:
                errors.append((name, '成员授权应留空'))
        for title, rule in rules.items():
            for match in re.finditer(rule, text, re.M):
                errors.append((name, title, text.count('\n', 0, match.start()) + 1))
    for e in errors:
        print(*e)
    if errors or not records:
        return 1
    print('已检查全部', len(records), '个文件。提交前还需人工复核自然语言内容。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
