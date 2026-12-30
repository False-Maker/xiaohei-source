"""Mac 私聊交件。干活的只报文件名；助手验文件、送到固定目录，微信按原任务领走。给他用的那个文件夹里的，做的、原来就有的都能发；出了文件夹的一样不发。"""
import asyncio
import base64
import functools
import hashlib
import os
import re
import stat
import uuid
import zipfile
from pathlib import Path

from names import two
from parcel import PIECE, far
from wire import Gone, Refused

BOX = "~/xiaohei-misc/微信交件"
MOST, LIMIT = 5, 30 * 1024 * 1024
KINDS = {".xlsx", ".xls", ".csv", ".docx", ".doc", ".pptx", ".ppt", ".pdf", ".txt", ".md", ".png", ".jpg", ".jpeg", ".zip", ".mp4"}
SECRET = re.compile(r"密码|密钥|口令|私钥|钥匙|聊天记录|会话记录|secret|passw|credential|token|id_rsa|\.(?:key|p12|pfx|pem|jks|ppk|kdbx|env)$", re.I)
FILE = re.compile(r'^[ \t*\-]*发文件[：:][ \t]*([^\r\n]*)$', re.M)
RECEIPT = re.compile(r'^[ \t>*\-]*Mac交件[：:].*$', re.M | re.I)


class Invalid(ValueError):
    """可以直接告诉收件人的原因，不带真实路径和内部报错。"""


def _open(root, relative):
    """逐层打开，不沿着链接走。读和传用的是同一份字节，不按文件名反复打开。"""
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for name in relative.parts[:-1]:
            child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        return os.fdopen(os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), 'rb')
    finally:
        os.close(fd)


def load(parcels, root, path):
    """(项目里的相对路径, 内容, 摘要)。不能发的抛 Invalid，写着为什么。"""
    root = Path(root)
    p = root / path
    try:
        rel = p.relative_to(root)
    except ValueError:
        raise Invalid('文件不在这个项目里') from None
    if (not rel.parts or any(x.startswith('.') for x in rel.parts) or SECRET.search(str(rel))
            or re.search(r'[\x00-\x1f\\<>:"|?*]', str(rel)) or rel.suffix.lower() not in KINDS):
        raise Invalid('位置、名称或文件类型不适合发到微信')
    try:
        real = parcels._real(str(p), near=False)
    except ValueError:
        raise Invalid('文件不在可交付范围内') from None
    if Path(real) != p or not Path(real).is_relative_to(root):
        raise Invalid('文件不能经过链接')
    with _open(root, rel) as f:
        st = os.fstat(f.fileno())
        if st.st_nlink != 1 or not stat.S_ISREG(st.st_mode):
            raise Invalid('不是独立的普通文件')
        if not 0 < st.st_size <= LIMIT:
            raise Invalid('文件超过 30MB' if st.st_size else '文件是空的')
        if rel.suffix.lower() == '.zip':
            with zipfile.ZipFile(f) as z:
                if any(SECRET.search(n) or any(part.startswith('.') for part in re.split(r'[/\\]', n)) for n in z.namelist()):
                    raise Invalid('压缩包有隐藏文件或敏感资料')
            f.seek(0)
        raw = f.read(LIMIT + 1)
        if len(raw) != st.st_size or os.fstat(f.fileno()).st_mtime_ns != st.st_mtime_ns:
            raise Invalid('文件还在改，请稍后再试')
    if rel.suffix.lower() == '.mp4':
        # 发视频前也要看容器头，不能只改个后缀就放行。这里只检文件类型，不解码。
        size = int.from_bytes(raw[:4], 'big')
        if raw[4:8] != b'ftyp' or not 16 <= size <= len(raw) or raw[8:12] in (b'heic', b'avif', b'mif1', b'qt  '):
            raise Invalid('不是可识别的 MP4 视频')
    return rel, raw, hashlib.sha256(raw).hexdigest()


async def send(call, job_id, name, raw, digest):
    """沿用两台助手的分块传输。先传完才报任务结果，云上不存文件。"""
    token = uuid.uuid4().hex
    receipt = f'{job_id}-{token}'
    step = functools.partial(far, call)
    to = await step('spot', name=name, to=f'{BOX}/{receipt}/')
    if not to.endswith(f'/xiaohei-misc/微信交件/{receipt}/{name}'):
        raise Invalid('中转目录不对')
    for at in range(0, len(raw), PIECE):
        await step('write', id=token, at=at, data=base64.b64encode(raw[at:at + PIECE]).decode())
    try:
        # end 会消耗临时文件，不能盲目重跑。回执掉了只核对实际落盘的那一份。
        done = await call('parcel', 55, what='end', args={'id': token, 'sum': digest, 'to': to})
    except Gone:
        done = None
    if done is None:
        if (await step('look', path=to))['sum'] != digest:
            raise Invalid('文件校验没通过')
    elif done['ok'] != to:
        raise Invalid('交件目录已有同名文件')
    return receipt


async def prepare(helper, job_id, job, text):
    """只从本次最终回答拿标记，不解析任务、聊天或转述。收件人和交件编号都不由模型指定。"""
    text = RECEIPT.sub('', '\n'.join(text.splitlines())).strip()
    head, _ = two(text)
    paths = list(dict.fromkeys(m[1].strip().strip('`"“”') for m in FILE.finditer(head)))
    clean = FILE.sub('', text).strip()
    job['papers'] = {}   # 有了这个就是正在交文件，后来补充的话另起一件（worker._before）
    if not paths:
        return clean
    if not re.fullmatch(r'[0-9a-f]{6}', job_id) or helper.private(job['cwd']):
        return '附件没发成：这个任务不能交件。\n' + clean
    errors = []
    if len(paths) > MOST:
        errors.append('一次最多 5 个文件，后面的没发')
    for i, path in enumerate(paths[:MOST], 1):
        try:
            rel, raw, digest = await asyncio.to_thread(load, helper.parcels, job['cwd'], path)
            if str(rel) in job['papers']:
                continue
            job['papers'][str(rel)] = digest
            receipt = await send(helper.ask_brain, job_id, rel.name, raw, digest)
            job.setdefault('receipts', []).append(receipt)
        except (OSError, Gone, Refused, ValueError, zipfile.BadZipFile) as ex:
            why = str(ex) if isinstance(ex, Invalid) else '文件无法读取或传输中断'
            errors.append(f'第 {i} 个附件没发成：{why}')
    return '\n'.join([*errors, clean or '成品已整理。'])
