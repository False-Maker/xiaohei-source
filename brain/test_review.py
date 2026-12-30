"""真实命令、回顾服务和助手连线，假资料、无模型、无外网。"""
import asyncio
import io
import json
import logging
import os
import re
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import aiohttp
from aiohttp import web

for k in list(os.environ):
    if k.startswith(('CLAUDE_CODE_', 'XIAOHEI_')):
        del os.environ[k]
TEMP = tempfile.TemporaryDirectory()
ROOT = Path(TEMP.name).resolve()
os.environ['HOME'] = str(ROOT)
(ROOT / "review.json").write_text(json.dumps({"review": True}))
os.environ["XIAOHEI_CONFIG"] = str(ROOT / "review.json")
os.environ['XIAOHEI_DATA'] = str(ROOT/'云')
(ROOT/'云').mkdir()
import brain
import helper
import review_feed as feed
from link import Link
from names import HIM, HER, WIN, CROWD
from review import Entry, Review, render
from store import Store
from wire import Gone

LOG = io.StringIO()
logging.basicConfig(stream=LOG, level=logging.INFO)
TODAY = date.today().isoformat()
YESTERDAY = (date.today()-timedelta(days=1)).isoformat()


def examples():
    prior = Entry(YESTERDAY+'T07:10','待办','旧单','未完成','昨天待办')
    assert '昨天待办' not in render([prior], [], '时间线', days=1)
    assert '昨天待办' in render([prior], [], '出处', prior.ref, days=1)
    mentions = [Entry(TODAY+'T09:01','微信','1','你','张甲在开会。'), Entry(TODAY+'T09:02','微信','2','你','小甲提到了文档。')]
    people = [{'name':n,'nick':'小甲','about':'测试用','id':'private-id'} for n in ('张甲','王甲')]
    assert '同名' in render(mentions, people, '人物','小甲')
    r = render(mentions, people, '人物','张甲')
    assert '张甲在开会' in r and '小甲提到了' not in r and 'private-id' not in r
    print('待办出处、重名和隐藏编号通过')


async def integration():
    cloud=ROOT/'云'; mac=ROOT/'本机'; mac.mkdir();(mac/'连线口令.txt').write_text('本地回顾测试')
    old = Store(mac); old.meet('小青','负责演示','青叶','secret-id')
    def turn(label, ask, reply, who=HIM):
        now=datetime.fromisoformat(TODAY+'T10:01:00')
        old.chat_add(*old.chat_open(now,label), now, ask,reply,who)
    turn('', '只有本人看得见的松果', '第一句回复')
    turn('', '陌生人不该搜到的松果', '也不能带回', '')
    turn('', '别人的松果原话', '不能带回', HER)
    turn('乙号微信','另外文件的松果', '不能看', HIM)
    # 同步到 Mac 时来源在小标题，文件名合并。
    old.chat_put(TODAY,'\n## 10:06 微信\n- 10:06 主角色：我明天把报价单发给你。\n- 小黑：行\n## 10:08 群里\n- 10:08 主角色：（在群「演示」里）群里的松果\n- 小黑：知道了\n')
    brain.CFG.update(review=True,notebook_skip=['不登记'])
    def job(k, text, result='做完了。', project='演示', day=TODAY):
        brain.NOTEBOOK.add([{'id': k, 'project':project, 'at':day+'T13:00:01','ask':text,'result':result}],WIN)
    job('a','青叶核对样表','样表做完了。密码是 abc12345。')
    job('b','青叶昨天交了另一份','无关',day=YESTERDAY)
    job('past','核对签收单','已盖章',day=(date.today()-timedelta(days=29)).isoformat())
    job('hide','不允许出现的样表','不允许出现的样表','不登记')
    job('old','旧版有敏感样表')
    job('old2','后来不登记的样表')
    job('c','<pasted_content id="3">原始粘贴文字</pasted_content> 青叶。','<pasted_content>完整密钥内容</pasted_content>')
    with (cloud/'记事本'/f'{TODAY}.jsonl').open('a') as fp:
        for key, project in [('old','演示'),('old2','不登记')]:
            fp.write(json.dumps(dict(id=key,at=TODAY+'T13:01:00',project=project,ask='替代内容',result='已更正'))+'\n')
    brain.STORE.note('请确认截止日。');brain.STORE.todo_add('明天核对松塔清单')
    mid=date.today().strftime('%Y%m%d')+'-093000';md=cloud/'会议';md.mkdir()
    (md/f'{mid}.json').write_text(json.dumps({'id':mid,'at':datetime.now().timestamp(),'title':'例会','end':True}))
    (md/f'{mid}.txt').write_text('过期初稿')
    (md/f'{mid}.md').write_text('# 会议纪要\n## 二、待办\n| 事项 | 负责人 | 截止 |\n|---|---|---|\n| 青叶核对目录 | 小青 | 周四 |\n## 其他\n| 项目名称 | 密码 |\n|---|---|\n| 橙子环境 | 样例值不可见 |\n# 附：完整逐字稿\n不该出现的逐字内容')
    before={f:f.read_bytes() for f in (brain.STORE.todo_file,md/f'{mid}.md',mac/'聊天'/f'{TODAY}.md')}
    brain.LINK=Link('本地回顾测试'); brain.LINK.does={'review_page':brain.review_page,'lend':brain.got_lend}
    routes = web.Application(); routes.add_routes([web.get('/helper',brain.h_helper),web.post('/mcp/{device}',brain.h_mcp)])
    server=web.AppRunner(routes);await server.setup();site=web.TCPSite(server,'127.0.0.1',0);await site.start();port=site._server.sockets[0].getsockname()[1]
    h=helper.Helper({'brain_url':f'ws://127.0.0.1:{port}/helper','helper_port':0,'internal_port':0,'projects':{},'review':True},mac,ROOT/'家/.claude/projects')
    local=web.Application();local.add_routes([web.post('/peer',h.h_peer)]); app=web.AppRunner(local);await app.setup();site2=web.TCPSite(app,'127.0.0.1',0);await site2.start()
    (mac/'brain').mkdir();(mac/'brain/config.json').write_text(json.dumps({'helper_port':site2._server.sockets[0].getsockname()[1]}))
    (mac/'xiaohei').write_text((Path(__file__).resolve().parents[1]/'xiaohei').read_text())
    async def command(*args,**env):
        job=await asyncio.create_subprocess_exec(sys.executable,str(mac/'xiaohei'),'回顾',*args,stdout=-1,stderr=-1,env=os.environ|env)
        out,err=await job.communicate(); return (out+err).decode()
    async def ask(did,mode,words='',**extra):
        body={'id':1,'method':'tools/call','params':{'name':'review','arguments':dict(mode=mode,words=words,**extra)}}
        async with aiohttp.ClientSession(trust_env=False) as client,client.post(f'http://127.0.0.1:{port}/mcp/{did}',json=body) as res:
            r=(await res.json())['result'];assert not r['isError'],r;return r['content'][0]['text']
    link=asyncio.create_task(h.link())
    try:
        for _ in range(100):
            if brain.LINK.online:break
            await asyncio.sleep(.02)
        assert brain.LINK.online
        who=brain.device(brain.WECHAT);who.typed='对'; desk=brain.device('desk');desk.who=HIM
        r=await ask(who.id,'搜','松果'); assert '只有本人' in r and '群·演示' in r and '陌生人' not in r and '别人的松果' not in r and '另外文件' not in r and not who.typed, r
        ref=re.search('只有本人.*?〔([a-f0-9]+)〕',r)[1]
        # 走真 chat 和工具链，不用旧的 d.who 冒充当前识别结果。
        async def ready(): pass
        async def one(*_): desk.events.put_nowait({'t':'text','v':await ask('desk','出处',ref,personal=True)})
        desk._ready, desk._turn = ready, one
        async def say(voice):
            desk.hear(voice)
            return ''.join([x['v'] async for x in desk.chat('帮我看看', save=False, voice=voice)])
        assert '第一句回复' in await say({'who':HIM, 'ms':2400})
        assert '第一句回复' not in await say({'who':'', 'ms':1400}) and desk.who==HIM
        assert '第一句回复' not in await say(None)
        assert '第一句回复' not in await ask('desk','出处',ref,personal=True)
        assert '只有本人' not in await ask('desk','出处',ref,personal=True)
        assert '只有本人' not in await ask(brain.WECHAT_HER,'搜','松果',personal=True)
        assert '只有本人' not in await command('松果')
        assert '只有本人' not in await brain.got_lend('review',mode='出处',words=ref,personal=True)
        assert '报价单' in await ask(who.id,'搜','报价单') and '报价单' not in await command('报价单')
        assert (await ask(who.id,'决定')).endswith('可查：搜、时间线、人物、出处。')
        assert '近7天 · 搜' in await command('决定')
        r=await command('样表')
        assert '近7天 · 搜' in r and '青叶核对样表' in r and '样表做完了' in r and 'abc12345' not in r
        assert all(s not in r for s in ('不允许出现','旧版有敏感','后来不登记的'))
        assert all(s not in repr(h._review.cache) for s in ('abc12345','松果','不允许出现'))
        assert '粘贴文字' not in await command('原始粘贴文字')
        assert '逐字内容' not in await command('逐字内容') and '过期初稿' not in await command('过期初稿')
        r=await command('核对目录');assert '纪要' in r and '青叶核对目录' in r
        for r in (await command('橙子环境'), await ask(brain.WECHAT_HER, '搜', '橙子环境')):
            assert '橙子环境' in r and '样例值不可见' not in r
        assert '确认截止日' in await command('截止日')
        assert '核对松塔清单' in await command('松塔') and '明天核对' not in await command('松塔','--项目','演示')
        assert '签收单' not in await command('签收单')
        past=re.search('核对签收单.*?〔([a-f0-9]+)〕',await command('签收单','--天','30'))[1]
        assert '已盖章' in await command('出处',past) and '已盖章' in await ask(who.id,'出处',past)
        r=await command('人物','青叶');assert '负责演示' in r and 'Windows' in r and '核对目录' in r and 'secret-id' not in r,r
        r=await command('时间线','青叶','--天','2');assert 0<=r.index(YESTERDAY)<r.index(TODAY),r
        assert '昨天交了' not in await command('时间线','青叶','--天','1')
        assert '天数' in await command('--天','0') and '天数' in await command('--天','abc')
        h.worker.jobs['f']={'by':{'who':CROWD,'name':'丙','place':'演示'},'project':'演示'};h.worker.running['f']=None
        assert '群里的人' in await command('时间线',XIAOHEI_WORKER='1',XIAOHEI_JOB='f');h.worker.running.clear()
        r=await command();assert '近7天 · 时间线' in r and '青叶' in r and '报价单' not in r,r
        assert all(f.read_bytes()==content for f,content in before.items())
        assert '只有本人' not in LOG.getvalue() and '报价单' not in LOG.getvalue()
        # 同一编号改内容、删除、损坏、修复均不能继续显示旧内容。
        job('a','新说明','只要新版');assert '青叶核对样表' not in await command('样表')
        old.chat_drop(mac/'聊天'/f'{TODAY}.md',0);assert '第一句回复' not in await ask(who.id,'出处',ref)
        path=cloud/'记事本'/f'{TODAY}.jsonl';path.write_text('{');assert '部分资料' in await command('新说明')
        path.unlink();assert '只要新版' not in await command('新版')
        brain.CFG['review']=False;assert '已关闭' in await command('时间线')
        brain.CFG['review']=True
        with patch.object(helper.config, 'load', return_value={'review':False}):
            assert '已关闭' in await command() and h._review is None
        print('私聊、语音、真实命令、认证连线、过期记录、脱敏及禁用通过')
    finally:
        link.cancel();await asyncio.gather(link,return_exceptions=True);await app.cleanup();await server.cleanup()
    assert '没连上' in await brain.review_query(None,{'mode':'时间线'})


async def pages():
    p=ROOT/'分页';s=Store(p);s.note('合同甲');s.note('发票乙');s.note('附件丙'); before=feed.PAGE;feed.PAGE=1
    got=[]
    async def ask(name,timeout,**a):
        result=feed.page(p,(),**a);got.append(result);return result
    r=Review(p,ask,set())
    try:
        data=await r.query('时间线');assert all(data.count(k)==1 for k in ['合同甲','发票乙','附件丙']) and len(got)==3,(got,data)
        assert '发票乙' in await r.query('时间线') and not got[-1]['changed']
        file=next((p/'记事').glob('*.md'));file.unlink();assert '合同甲' not in await r.query('时间线')
        file.symlink_to(ROOT/'本机'/'认识的人.md');assert '负责演示' not in await r.query('搜','演示')
    finally:feed.PAGE=before
    older = p/'记事'/f'{YESTERDAY}.md';older.write_text('- 12:30 蓝车开走')
    assert '蓝车' in await r.query('时间线', days=30)
    assert '蓝车' not in await r.query('时间线', days=1)
    assert '蓝车' in await r.query('时间线', days=30) and not got[-1]['changed'], '天数切换不应把没变过的资料再取一次'
    with patch.object(r, 'ask', side_effect=Gone):
        data=await r.query('时间线', days=30)
        assert '没取全' in data and '蓝车' not in data and not r.cache and not r.window
    assert '蓝车' in await r.query('时间线', days=30) and got[-1]['changed']
    older.unlink();await r.query('时间线', days=1)
    assert '蓝车' not in await r.query('时间线', days=30) and not r.cache
    print('分页、去重、切换天数、断线重连、缓存失效和符号链接测试通过')


examples()
asyncio.run(integration())
asyncio.run(pages())
TEMP.cleanup()
