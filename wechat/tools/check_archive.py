"""在仓库内运行：检查整个 Git 暂存区而不是当前工作树。不输出匹配到的内容。"""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
WX = 'WXBot-onekey/'
GROUP = WX + 'SiverWXbot_plus/'
PRIVATE = 'xiaohei-clawbot/'
STATIC = GROUP + 'templates/static/'
ALLOWED = {'.gitignore', '接入.md', 'README.md', 'docs/flow.md', 'docs/operations.md', 'docs/privacy.md',
           'tools/check_archive.py', 'examples/agent.example.json', 'examples/config.example.json'}
ALLOWED.update(WX + f for f in ('上线.py', 'test_golive.py', 'start_panel.ps1'))
ALLOWED.update(GROUP + f for f in ('LICENSE', 'requirements.txt', 'tools/preview_memory_migration.py',
               'tools/rollback_memory_migration.py', 'templates/login.html', 'templates/dashboard.html',
               'templates/error.html', 'templates/群总结海报.html', 'templates/static/dashboard.css',
               'templates/static/bot_restart.js', 'templates/static/dashboard.js'))
ALLOWED.update(PRIVATE + f for f in ('clawbot', 'tests/run.sh', 'requirements.txt', 'xiaohei-clawbot.service',
               'prompt/场合-私聊.md'))
ALLOWED.update(PRIVATE + name + '.py' for name in
               'clawbot chat hub ilink mac_delivery media reply_progress scan turns'.split())
ALLOWED.update(GROUP + name + '.py' for name in '''agent_core agent_glue agent_tasks bot_lifecycle bundle chat_files
    claude_api config_apply config_defaults config_store day_poster email_send group_adapter group_window
    group_make group_memory group_people
    group_persona group_route group_talk job_asks job_files kick known_people logger manage memory_store mention
    new_rooms owner_media owner_send pass_on personal_stop plain_text read_file record_media relay resend send_turn
    siver_panel sticker sticker_box voice_bar voices web_server webhook_send wx_common wx_content wxauto_compat wxbot_core'''.split())
ALLOWED.update(PRIVATE + 'tests/' + name + '.py' for name in '''base fake test_clawbot test_mac_delivery
    test_media test_official test_relay test_sticker test_turns'''.split())
ALLOWED.update(GROUP + 'tests/' + name + '.py' for name in '''table town test_ca test_day_poster test_group_route
    test_group_adapter test_group_window
    test_job_asks test_job_files test_lifecycle test_live_words test_mention test_plain_text test_record_media
    test_relay test_results test_same_chat test_turns test_wx_common'''.split())

ALLOWED.update({PRIVATE + 'official_private.py', PRIVATE + 'private_updates.py',
                PRIVATE + 'tests/test_private_updates.py', GROUP + 'friend_relay.py', GROUP + 'smalltalk.py'})

# 唯一允许的二进制是核过内容的图标字体；第三方前端发行件按来源清单固定。
ASSETS = {
    'bootstrap-icons.css': '4a6efe14c83af7496a95866e34c53e07be2386c95082ebcb39b6587ea156ff1f',
    'fonts/bootstrap-icons.woff': 'd46de794b5eed876ff845af91350c33127f7519e10c3011e73ff65dce92ca979',
    'fonts/bootstrap-icons.woff2': 'eba8243051339456fed8f7767ae87a2b37199b83c21a6ea76c18254fa4959f66',
    'vendor/README.txt': '2353f9e635d689c6756c6e4c22a75a22dcce5865d016811f318c0fe5b3c8d620',
    'vendor/bootstrap.bundle.min.js': 'aa53d582f97eb594c2a5cc5824574707f9ba9837bce3046bfa5f3556860f4e04',
    'vendor/bootstrap.min.css': '7f1d37f0d90b6385354c2ac10e2bb91563c46bd7a266ed351222ebcac8496c2a',
    'vendor/font/summernote.eot': 'e0e54acda6f6686e8bcae9d1c35be16aec516d38aac6c369b15d0ca81b9f067e',
    'vendor/font/summernote.ttf': 'bc06998a0259b2a4be40fd043e21324ff9092011bae8ca0d963bb633edcd30e1',
    'vendor/font/summernote.woff': 'ad20bd13f091371ecf28930028092ace4b62ec5a259b8c959b6d8f9d7d405d25',
    'vendor/font/summernote.woff2': '6ae62bbeee0313336393d901d055b0749978abde25234397942609fef4521c1f',
    'vendor/jquery.min.js': 'ff1523fb7389539c84c65aba19260648793bb4f5e29329d2ee8804bc37a3fe6e',
    'vendor/summernote-lite.min.css': 'a00e83ff2222d08f19c00c29e8799d8cdecea08389ffa93ed522129dcac40500',
    'vendor/summernote-lite.min.js': 'e4de051e54bb6d6c9bd8bc88ccef9343778736f6ffbdf1048dc7400dd22f5536',
    'vendor/summernote-zh-CN.min.js': 'c1ea237b775f9967df8069f5d40732f2d97f64fcddf5641050af80d3ad433ee6',
}
PATTERNS = {
    '凭据格式': r'(?i)-----BEGIN (?:[A-Z ]*PRIVATE KEY|CERTIFICATE)-----|(?:(?<![a-zA-Z0-9_])sk-|glpat-|gh[pousr]_|github_pat_|xox[baprs]-|AKIA|LTAI|AIza)[A-Za-z0-9_-]{12,}|\beyJ[\w-]{12,}\.[\w-]{8,}\.[\w-]+|\bBearer\s+[\w.~-]{12,}',
    '带认证的地址': r'(?i)\w+://[^/\s@]+:[^/\s@]+@|[?&](?:token|auth|key|signature|access_token)=[\w.%-]{8,}',
    '可疑配置值': r'''(?i)(?:\b(?:password|passwd|secret|secret_key|api[_-]?key|access_token|bot_token|context_token|device_secret|password_hash)\b["']?\s*[:=]\s*["'](?!Bearer ["'])[^"'\n]{6,}["']|["'](?:token|key)["']\s*:\s*["'][A-Za-z0-9_+/-]{12,}["']|(?:密码|口令|密钥|授权码|提取码)\s*[:：=]\s*[a-zA-Z0-9]{6,})''',
    '个人或群编号': r'(?i)wxid_[a-z0-9_-]{4,}|\d{5,}@chatroom|[a-z0-9_-]{7,}@im\.wechat|(?<![a-z0-9])1[3-9]\d{9}(?![a-z0-9])',
    '疑似运行日志': r'^\[?\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d.*(?:INFO|DEBUG|WARNING|ERROR|接收消息|发送消息)',
}


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)


def check_example(name, text):
    cfg = json.loads(text)
    if name == 'examples/agent.example.json':
        return cfg == {'enabled': False, 'people': {}, 'rooms': {}, 'answer': {'api': 0, 'format': 'claude'},
                       'brain': {'enabled': False, 'url': 'http://127.0.0.1:18010/v1', 'key_file': '',
                                 'notify': False, 'quiet': [23, 8], 'voice_bar': False}}
    return cfg == {'api_index': 0, 'group_switch': False, 'group': [], 'siver_panel_enabled': False,
                   'api_configs': [{'sdk': '', 'url': '', 'key': '', 'model': '', 'fallback_api_index': -1}]}


def main():
    records = git('ls-files', '--stage', '-z').split(b'\0')[:-1]
    errors = []
    for entry in records:
        meta, path = entry.split(b'\t', 1)
        mode, oid, stage = meta.decode('ascii').split()
        name = path.decode('utf-8', errors='replace')
        asset = ASSETS.get(name.removeprefix(STATIC)) if name.startswith(STATIC) else None
        if not asset and name not in ALLOWED:
            errors.append('未获准路径（请在本地查看 git ls-files）')
            continue
        expected_mode = '100755' if name in (PRIVATE + 'clawbot', PRIVATE + 'tests/run.sh') else '100644'
        if mode != expected_mode or stage != '0':
            errors.append(f'{name}: 非预期的类型、权限或合并状态')
            continue
        raw = git('cat-file', 'blob', oid)
        if asset:
            if hashlib.sha256(raw).hexdigest() != asset:
                errors.append(f'{name}: 第三方资源发生变化')
            continue
        if name == GROUP + 'templates/群总结海报.html' and b'data:image/' in raw.lower():
            errors.append(f'{name}: 模板不允许内嵌照片')
            continue
        try:
            text = raw.decode('utf-8')
            if b'\0' in raw or len(raw) > 1024 ** 2:
                raise ValueError
            if name.startswith('examples/') and not check_example(name, text):
                raise ValueError
        except ValueError:
            errors.append(f'{name}: 非预期的文件内容或示例配置')
            continue
        for title, rule in PATTERNS.items():
            for m in re.finditer(rule, text, re.M):
                line = text.count('\n', 0, m.start()) + 1
                errors.append(f'{name}:{line}: {title}')
    if not records or errors:
        print('归档检查未通过', *errors, sep='\n', file=sys.stderr)
        return 1
    print(f'已核对暂存区的 {len(records)} 个文件；仍需人工检查对话、记忆和业务信息。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
