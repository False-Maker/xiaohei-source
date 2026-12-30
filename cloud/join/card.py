"""在 Mac 本机画邀请卡。只从受限文件读邀请，不向终端打印链接。"""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import sys
from PIL import Image, ImageDraw, ImageFont
import qrcode

BASE = os.environ.get('XIAOHEI_JOIN_URL', 'https://join.example.invalid/xh-join/').rstrip('/') + '/#'
FONT='/System/Library/Fonts/Hiragino Sans GB.ttc'


def card(name, key, until):
    if not re.fullmatch('[a-zA-Z0-9_-]{43}',key):
        raise ValueError('邀请格式有误')
    side,height=1080,1512
    image=Image.new('RGB',(side,height),'#0e1923')
    draw=ImageDraw.Draw(image)
    for y in range(height):
        a=max(0,1-y/850)**2
        draw.line((0,y,side,y),(int(12+7*a),int(22+35*a),int(33+29*a)))
    def text(y,words,size,color,bold=0,x=540):
        font=ImageFont.truetype(FONT,size,index=bold)
        draw.text((x,y),words,anchor='mm',fill=color,font=font)
    for r in (420,456,492):
        draw.ellipse((777-r,-207-r,777+r,-207+r),outline='#214346',width=2)
    draw.rounded_rectangle((303,100,400,170),radius=34,fill='#0a1a22',outline='#7fa9a6',width=3)
    for x in (333,363):
        draw.rounded_rectangle((x,124,x+9,146),radius=5,fill='#82efca')
    text(132,'小黑',45,'#eff9f8',1,477)
    draw.line((566,111,566,157),fill='#68928f',width=2)
    text(133,'微信私聊邀请',30,'#d2e5e3',0,690)
    draw.rounded_rectangle((66,238,1014,1322),radius=70,fill='#f8faf9')
    text(362,name+'，你好',71,'#14262d',1)
    text(466,'用微信扫码或长按识别，打开专属邀请',37,'#48606b')
    qr=qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_Q,border=4)
    qr.add_data(BASE+key,optimize=0)
    qr.make(fit=True)
    qr.box_size=650//(qr.modules_count+8)
    code=qr.make_image(fill_color='#08171d',back_color='white').convert('RGB')
    draw.rounded_rectangle((198,531,882,1215),radius=42,fill='white',outline='#dae6e1',width=3)
    image.paste(code,((side-code.width)//2,873-code.height//2))
    text(1260,'进入后识别微信绑定码并确认',33,'#127259',1)
    time=datetime.fromtimestamp(int(until),timezone(timedelta(hours=8)))
    text(1402,time.strftime('有效至 %Y 年 %m 月 %d 日 %H:%M（北京时间）'),29,'#c4d6d7')
    text(1460,'限本人使用  ·  绑定后失效',26,'#92b1b1')
    return image


if __name__=='__main__':
    os.umask(0o077)
    _,name,path,until,out=sys.argv
    img=card(name,Path(path).read_text().strip(),int(until))
    with open(out,'xb') as f:
        img.save(f,format='PNG',optimize=True)
