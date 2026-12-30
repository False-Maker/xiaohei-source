"""纯业务，不联网，不读真实的微信配置。"""
import hashlib
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import wx_common as w


def row(t=0, kind='image', own='', **more):
    return dict(dict(time=t, wxid='账号', group='会话', kind=kind, own=own), **more)


class Common(unittest.TestCase):
    def test_images(self):
        rows = [row(i) for i in range(5)] + [row(6,'text','一起看'),row(7,'text','明天几度')]
        self.assertEqual(w.batch_size(rows),6)
        self.assertEqual(w.batch_size(rows, busy=True),6)
        self.assertEqual(w.batch_size([row(),row(2,'voice','[语音：比较一下]')]),2)
        self.assertEqual(w.batch_size([row(),row(4)]),1)
        self.assertEqual(w.batch_size([row(1),row(0)]),1)
        self.assertEqual(w.batch_size([row('不详'),row()]),1)
        self.assertEqual(w.batch_size([row(datetime(2026,12,28)),row('2026-12-28T00:00:01')]),2)
        self.assertEqual(w.batch_size([]),0)
        self.assertEqual(w.batch_size([row()]*25),10)
    def test_separate(self):
        for other in (row(wxid='甲'),row(wxid=''),row(group='其他'),row(note=True),row(quote='别人'),row(late=True),row(standalone=True),row(me=True),row(started=True),row(kind='video'),row(kind='file')):
            self.assertEqual(w.batch_size([row(), other, row()],busy=True),1)
        for text in ('对', '确认发送', '取消', '小黑，可以。', '明天提醒我', '/stop', '去某某群说：我到了', '帮我付款'):
            for other in (row(1,'text',text),row(1,'voice','[语音：'+text+']')):
                self.assertEqual(w.batch_size([row(),other],busy=True),1)
        more = [row(0,'text','查下收入'),row(1,'text','再加成本'),row(2,'text','提醒我开会')]
        self.assertEqual(w.batch_size(more,busy=True),2)
        self.assertEqual(w.batch_size(more),1)
    def test_quote(self):
        body='从甲到乙，🍏从丙到丁，最后到戊'
        meta=dict(start='从',end='到',startindex=1,endindex=1)
        self.assertEqual(w.selected_quote(body,meta),'从丙到')
        md=hashlib.md5('从丙到丁，最后到'.encode()).hexdigest()
        self.assertEqual(w.selected_quote(body,dict(meta,quotemd5=md)),'从丙到丁，最后到')
        for bad in (None,{},dict(meta,quotemd5='不对'),dict(meta,startindex=-1),dict(meta,endindex=10**12),dict(meta,startindex=True)):
            self.assertEqual(w.selected_quote(body,bad),'')
    def test_voice_and_status(self):
        called=[]
        def hear():called.append(1);return ' 听到了 '
        self.assertEqual(w.voice_text(' 有字 ',hear),'有字');self.assertFalse(called)
        self.assertEqual(w.voice_text('',hear),'听到了');self.assertEqual(called,[1])
        self.assertEqual(w.voice_text(None,lambda:1/0),'')
        self.assertNotIn('/private',w.progress_label('/private','/private'))
        self.assertTrue(w.video_name('中文 测试.MP4'));self.assertFalse(w.video_name('假.mp4.txt'))
        self.assertEqual(w.GROUP_BEAT,'only')


if __name__=='__main__':unittest.main()
