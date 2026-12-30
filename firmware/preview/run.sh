#!/bin/bash
# 在电脑上渲染小黑的表情，改了 face_art.h、face_display.cc 先跑这个看效果。结果：firmware/preview/faces.png
set -e; cd "$(dirname "$0")"; mkdir -p out in; rm -f out/*.pgm
[ -s in/bitmap.txt ] || (cd ../../brain && .venv/bin/python -c "from picture import *; print(pack(text_image('你好小黑')))" > ../firmware/preview/in/bitmap.txt)
docker run --rm -v xiaohei-source-build:/work:ro -v "$PWD:/p:ro" -v "$PWD/../xiaohei-bot:/bot:ro" -v "$PWD/in:/in:ro" -v "$PWD/out:/out" -v xiaohei-source-preview:/cache --entrypoint bash espressif/idf:release-v6.1 -c '
  set -e; L=/work/managed_components/lvgl__lvgl; cd /cache
  if [ ! -f liblvgl.a ]; then mkdir -p o; find $L/src -name "*.c" | xargs -P 6 -I{} sh -c "gcc -O1 -w -DLV_CONF_INCLUDE_SIMPLE -I/p -I$L -c {} -o o/\$(echo {} | tr / _).o"; ar rcs liblvgl.a o/*.o; fi
  g++ -std=c++20 -O1 -DLV_CONF_INCLUDE_SIMPLE -I/p -I/p/stub -I/bot -I$L /p/main.cc /bot/face_display.cc liblvgl.a -lm -o preview
  ./preview'
../../brain/.venv/bin/python - <<'P'
from pathlib import Path
from PIL import Image, ImageDraw
fs=sorted(Path("out").glob("*.pgm")); W=4
im=Image.new("L",(W*266+10,((len(fs)+W-1)//W)*158+10),90); d=ImageDraw.Draw(im)
for i,f in enumerate(fs):
    x,y=10+i%W*266,10+i//W*158; im.paste(Image.open(f).resize((256,128),0),(x,y)); d.text((x,y+130),f.stem,fill=255)
im.save("faces.png")
P
