"""上游只取固定公开项目的版本号。没有网络也能照常准备迭代资料。"""
import json
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import night

with tempfile.TemporaryDirectory() as t:
    root = Path(t)
    (root/'夜里').mkdir()
    cfg = root/'夜里/上游.json'
    with patch.object(night, 'ROOT', root), patch.object(night.subprocess, 'run') as run:
        assert night.upstream() == [] and not run.called
        cfg.write_text('not JSON')
        assert '没读成' in night.upstream()[0] and not run.called
        cfg.write_text(json.dumps({'../not-safe': 'v1.0', 'a/b;echo': 'v1.0', 'sample/valid': 'v1.0'}))
        run.return_value = SimpleNamespace(stdout='v1.0\n')
        lines = night.upstream()
        assert run.call_count == 1 and '没变' in lines[-1]
        assert run.call_args.args[0][1:] == ['api', '--hostname', 'github.com', 'repos/sample/valid/releases/latest', '--jq', '.tag_name']
        assert not run.call_args.kwargs.get('shell') and run.call_args.kwargs['timeout'] <= 5
        run.return_value.stdout = 'v1.0.2'
        h = SimpleNamespace(data=root/'data',home=root)
        n = night.Night(h)
        f = n.dir/'测试.md'
        n.gather(f, '2026-01-01', {'used': {}, 'did': []})
        assert '最新发布 v1.0.2' in f.read_text() and f.stat().st_mode & 0o777 == 0o600
        run.return_value.stdout = 'v1.1\n注入一条命令'
        assert '注入' not in str(night.upstream()) and '没查到' in night.upstream()[-1]
        run.side_effect = subprocess.TimeoutExpired('gh', 5)
        assert '没查到' in night.upstream()[-1]
        cfg.write_text('{}')
        assert night.upstream() == []
print('只读检查、清单错误、超时、注入和备料测试通过')
