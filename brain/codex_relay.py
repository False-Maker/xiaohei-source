"""小黑只读本机 Codex 中转。凭据仅由 Codex 的 auth.command 通过私有管道读取。"""
import hashlib
import json
import os
import select
import shlex
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

PROVIDER = 'xh_relay'
WORD = 'XH_DOOR'   # 圈起来跑的，小门的临时口令放在这个环境变量里
# 开到最大权限，它自己还有一道：命令里带 rm -f 的，整条不给跑。官方的放行办法是规则文件，放在它自己目录的 rules/ 里。
# 规则放行的命令会跳出它自带的沙箱，所以只查的另外在外面套一层，见 codex_home.only_look
RULES = '''prefix_rule(pattern=[["rm", "/bin/rm", "/usr/bin/rm", "sudo"]], decision="allow")
prefix_rule(pattern=[["bash", "sh", "zsh", "/bin/bash", "/bin/sh", "/bin/zsh", "/usr/bin/bash", "/usr/bin/sh", "/usr/bin/zsh"], ["-lc", "-c"]], decision="allow")
'''
UNAVAILABLE = '指定的 Codex 中转不匹配或凭据不可用。未连接官方，未转用 CC。'


def source():
    import tomllib
    path = Path.home() / '.codex/config.toml'
    try:
        # 所有机器分别固定获准的中转地址。缺少本地确认文件时停止。
        pin = Path.home() / ".config/xiaohei/relay.sha256"
        info = pin.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError
        expected = pin.read_text(encoding="ascii").strip()
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError
        with path.open('rb') as f:
            cfg = tomllib.load(f)
        provider = cfg['model_provider']
        block = cfg['model_providers'][provider]
        url = block['base_url'].strip().rstrip('/')
        address = urlsplit(url)
        if (provider in ('openai', 'ollama', 'lmstudio') or address.scheme != 'https' or not address.hostname
                or address.query or address.fragment or address.username or address.password
                or hashlib.sha256(url.encode()).hexdigest() != expected or block.get('requires_openai_auth') is not False
                or block.get('wire_api', 'responses') != 'responses'):
            raise ValueError
        secret = block['experimental_bearer_token']
        if not isinstance(secret, str) or not secret or any(not 33 <= ord(c) <= 126 for c in secret):
            raise ValueError
        return url, secret
    except (OSError, KeyError, TypeError, AttributeError, ValueError):
        raise ValueError(UNAVAILABLE) from None


def endpoint():
    return source()[0]


def catalog(exe, env, model):
    """中转用完整 Responses 工具协议。仅从本机二进制读取模型定义，不带其他项目或原配置。"""
    root = Path(env['CODEX_HOME'])
    identity = Path(exe).resolve().stat()
    path = root / ('relay-model-' + str(identity.st_mtime_ns) + '.json')
    if path.is_symlink():
        raise ValueError(UNAVAILABLE)
    if not path.exists():
        # debug models --bundled 只导出发行版自带清单，不访问账号和在线模型目录。
        r = subprocess.run([exe, 'debug', 'models', '--bundled'], stdin=subprocess.DEVNULL, env=env,
                           cwd=root, capture_output=True, timeout=20)
        if r.returncode:
            raise ValueError('未能读取 Codex 内置模型清单，未发请求。')
        data = json.loads(r.stdout)
        models = data if isinstance(data, list) else data['models']
        row = next((m for m in models if m.get('slug') == model), None)
        if not row or not any(l['effort'] == 'max' for l in row['supported_reasoning_levels']):
            raise ValueError('本机 Codex 不支持指定型号的 Max，未切到别的模型。')
        row['use_responses_lite'] = False
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=root, delete=False) as tmp:
            json.dump({'models': [row]}, tmp, ensure_ascii=False)
        os.replace(tmp.name, path)
    return str(path)


def options(exe, env, model, effort, door=None):
    """door：圈起来跑的（pen.py），(小门的地址, 圈子里看得见的那份模型清单)。真地址、真 Key 都不带进去，只认环境里的临时口令。"""
    encode = lambda text: json.dumps(text, ensure_ascii=False)
    if door:
        url, models = door
        auth = 'env_key=' + encode(WORD)
    else:
        url, models = endpoint(), catalog(exe, env, model)
        auth = ('auth={command=' + encode(sys.executable) + ',args=' + encode(['-I', '-B', str(Path(__file__).resolve()), 'credential'])
                + ',timeout_ms=5000,refresh_interval_ms=300000}')
    provider = '{name="Relay",base_url=' + encode(url) + ',wire_api="responses",' + auth + '}'
    settings = ['model_provider=' + encode(PROVIDER), 'model_providers.' + PROVIDER + '=' + provider,
                'model=' + encode(model), 'model_reasoning_effort=' + encode(effort),
                'model_catalog_json=' + encode(models), 'check_for_update_on_startup=false',
                'project_doc_fallback_filenames=["CLAUDE.md"]',   # 项目的规矩写在 CLAUDE.md 里，它自己只认 AGENTS.md
                'analytics.enabled=false', 'feedback.enabled=false', 'approvals_reviewer="user"',
                'features.hooks=' + ('false' if door else 'true'), 'features.apps=false', 'features.plugins=false', 'features.remote_plugin=false',
                'features.external_agent_memory_import=false', 'web_search="live"']
    if door:
        settings.append('shell_environment_policy.exclude=' + encode([WORD]))
    else:
        settings.append('shell_environment_policy.exclude=["XH_DELETE_*"]')
    return [arg for value in settings for arg in ('-c', value)]


EVENTS = {'preToolUse': 'PreToolUse', 'postToolUse': 'PostToolUse', 'userPromptSubmit': 'UserPromptSubmit'}
UNGUARDED = '删除钩子未就绪，未开始干活。请检查小黑的 hooks.json 和 Codex 版本。'


def hooks(exe, env, options, cwd):
    """在发任务前，用本机 Codex 自己的解析器列出合并后的钩子。这里没有启动模型会话。"""
    with subprocess.Popen([exe, *options, 'app-server', '--stdio'], cwd=env['CODEX_HOME'], env=env,
                          stdin=-1, stdout=-1, stderr=subprocess.DEVNULL, bufsize=0, start_new_session=True) as p:
        try:
            end = time.monotonic() + 10
            buf = b''
            for i, method, params in [
                (1, 'initialize', {'clientInfo':{'name':'hook_check','title':'hook_check','version':'1'},'capabilities':{'experimentalApi':True}}),
                (0, 'initialized', {}),
                (2, 'hooks/list', {'cwds':[str(cwd)]})]:
                msg = {'method':method, 'params':params}
                if i:
                    msg['id'] = i
                p.stdin.write((json.dumps(msg)+'\n').encode())
                while i:
                    if b'\n' not in buf:
                        if not select.select([p.stdout], [], [], max(0, end - time.monotonic()))[0] or not (part := p.stdout.read(65536)):
                            raise ValueError(UNGUARDED)
                        buf += part
                        continue
                    line, _, buf = buf.partition(b'\n')
                    reply = json.loads(line)
                    if reply.get('id') == i and 'method' not in reply:
                        if 'error' in reply:
                            raise ValueError(UNGUARDED)
                        break
            entry, = reply['result']['data']
            if entry['errors']:
                raise ValueError(UNGUARDED)
            return entry['hooks']
        finally:
            p.stdin.close()
            try:
                p.wait(timeout=1)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)


def hook_command(home):
    script = Path(__file__).resolve().with_name('delete_hook.py')
    # WSL 的命令行可能用系统 Python，助手用 venv。两个入口必须写出同一条命令。
    py = script.parent / ('venv' if (script.parent/'setup.json').is_file() else '.venv') / 'bin/python'
    interpreter = str(py if py.is_file() else Path(sys.executable).resolve())
    return script, shlex.join([interpreter, '-I', '-B', str(script)]) + ' || exit 2', Path(home) / 'hooks.json'


def mine(h, home):
    _, cmd, file = hook_command(home)
    return (h['source']=='user' and h['sourcePath']==str(file) and h.get('command')==cmd
            and not h.get('async') and not h.get('matcher') and h['eventName'] in EVENTS)


def check_hooks(entry, home):
    live = [h for h in entry['hooks'] if h['enabled']]
    if (entry.get('errors') or sorted(h['eventName'] for h in live) != sorted(EVENTS)
            or any(not mine(h, home) or h['trustStatus']!='trusted' for h in live)):
        raise ValueError(UNGUARDED)


def our_config(config):
    """只接管小黑原来的钩子。允许换解释器、安装路径、超时和事件，不能吞掉用户的命令。"""
    try:
        if set(config) - {'hooks'} or not set(config.get('hooks',{})) <= set(EVENTS.values()):
            return False
        for groups in config.get('hooks',{}).values():
            for group in groups:
                for item in group['hooks']:
                    words = shlex.split(item['command'].removesuffix(' || exit 2'))
                    if (item['type'] != 'command' or len(words)<2 or Path(words[-1]).name != 'delete_hook.py'
                            or not Path(words[0]).name.startswith(('python','pypy')) or set(words[1:-1]) - {'-B','-I','-IB'}):
                        return False
        return True
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


def install_hooks(home):
    """Codex 按命令记住点过的信任，助手和派活要写同一串。"""
    script, cmd, file = hook_command(home)
    config = {'hooks': {k:[{'hooks':[{'type':'command','command':cmd,'timeout':30}]}] for k in EVENTS.values()}}
    if file.is_symlink() or not script.is_file():
        raise ValueError(UNGUARDED)
    old = json.loads(file.read_text()) if file.exists() else {'hooks': {}}
    if old != config:
        if not our_config(old):
            raise ValueError('小黑目录的 hooks.json 有其他内容，未覆盖、未开工。')
        with tempfile.NamedTemporaryFile(mode='w', dir=file.parent, delete=False) as tmp:
            json.dump(config, tmp, ensure_ascii=False)
        os.replace(tmp.name, file)
    return cmd, file


def protected(exe, env, model, effort, cwd):
    """不能用 --dangerously-bypass-hook-trust，信任过的项目也能借它跑自己的钩子。"""
    opts = options(exe, env, model, effort)
    cmd, file = install_hooks(env['CODEX_HOME'])
    try:
        state = []
        for h in hooks(exe, env, opts, cwd):
            # 交互版即使 enabled=false 也会弹审核框。仅本次固定被禁用版本的哈希，不写入用户设置。
            rule = 'trusted_hash=' + json.dumps(h['currentHash'])
            if not mine(h, file.parent):
                rule += ',enabled=false'
            state.append(json.dumps(h['key'],ensure_ascii=False) + '={' + rule + '}')
        opts += ['-c', 'hooks.state={' + ','.join(state) + '}']
        check_hooks({'hooks':hooks(exe, env, opts, cwd)}, file.parent)
        # 不只看配置。解释器丢了、模块导入失败、退错码都不能开工。
        probe = subprocess.run([*shlex.split(cmd.removesuffix(' || exit 2')), '--probe'], cwd=file.parent, env=env,
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        if probe.returncode != 2 or '没看清要删什么'.encode() not in probe.stderr:
            raise ValueError(UNGUARDED)
    except (KeyError, TypeError, OSError, ValueError, subprocess.SubprocessError) as error:
        raise ValueError(UNGUARDED) from error
    return opts


def verify(config, door=None):
    block = (config.get('model_providers') or {}).get(PROVIDER) or {}
    auth = block.get('auth') or {}
    if door:
        if config.get('model_provider') != PROVIDER or block.get('base_url') != door[0] or block.get('env_key') != WORD:
            raise ValueError(UNAVAILABLE)
    elif (config.get('model_provider') != PROVIDER or block.get('base_url') != endpoint()
            or block.get('wire_api') != 'responses' or block.get('requires_openai_auth') is not False
            or auth.get('command') != sys.executable or auth.get('args') != ['-I', '-B', str(Path(__file__).resolve()), 'credential']
            or any(block.get(k) for k in ('env_key', 'experimental_bearer_token', 'http_headers', 'env_http_headers', 'gateway_oauth'))):
        raise ValueError(UNAVAILABLE)


if __name__ == '__main__':
    if sys.argv[1:] != ['credential'] or sys.stdout.isatty() or not stat.S_ISFIFO(os.fstat(1).st_mode):
        sys.exit(1)
    try:
        token = source()[1]
    except (ValueError, ImportError):
        sys.exit(1)
    sys.stdout.write(token)
