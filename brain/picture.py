"""把字和图形画成 128x64 的单色小图，机器人只负责显示。微信上发来的照片也在这儿收拾好再给模型看。"""
import base64
import io

from PIL import Image, ImageDraw, ImageFont, ImageOps

W, H = 128, 64
FONTS = ["/System/Library/Fonts/STHeiti Medium.ttc", "/System/Library/Fonts/Hiragino Sans GB.ttc",
         "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"]  # 最后一个是云上那台的


def _font(size):
    for f in FONTS:
        try:
            return ImageFont.truetype(f, size)
        except OSError:
            continue
    raise RuntimeError("找不到中文字体")


def pack(img):
    """每行 16 字节，高位在左，1 表示点亮。"""
    return base64.b64encode(img.tobytes()).decode()


def text_image(text):
    img = Image.new("1", (W, H))
    d = ImageDraw.Draw(img)
    best = None
    for size in range(56, 11, -2):  # 找能放下的最大字号，最多三行
        font = _font(size)
        lines, cur = [], ""
        for ch in text:
            if cur and d.textlength(cur + ch, font=font) > W:
                lines.append(cur)
                cur = ch
            else:
                cur += ch
        lines.append(cur)
        best = (font, size, lines)
        if len(lines) * (size + 2) <= H and len(lines) <= 3:
            break
    font, size, lines = best
    top = (H - len(lines) * (size + 2)) / 2
    for i, line in enumerate(lines):
        d.text((W / 2, top + (i + 0.5) * (size + 2)), line, font=font, fill=1, anchor="mm")
    return img


def shapes_image(shapes):
    img = Image.new("1", (W, H))
    d = ImageDraw.Draw(img)
    for kind, *v, fill in shapes:
        if kind == "l":
            d.line(v, fill=1, width=2)
            continue
        if kind == "r":
            x, y, w, h = v
            box = [x, y, x + max(w, 0), y + max(h, 0)]
        else:
            x, y, r = v
            box = [x - abs(r), y - abs(r), x + abs(r), y + abs(r)]
        draw = d.rectangle if kind == "r" else d.ellipse
        draw(box, fill=1 if fill else None, outline=1, width=2)
    return img


def for_model(photo, side=1568, room=400_000):
    """微信发来的图（base64）：摆正，去掉拍摄地点这类附带信息，压小。返回 JPEG 的 base64，坏图会抛错。

    模型每答一句都要把前面的图重传一遍，云上往外只有两三兆带宽，两兆的图一趟就要七八秒。
    """
    img = Image.open(io.BytesIO(base64.b64decode(photo, validate=True)))
    if img.width * img.height > 40_000_000:
        raise ValueError("图太大")
    return base64.b64encode(jpeg(ImageOps.exif_transpose(img).convert("RGB"), side, room)).decode()


def jpeg(img, side, room):
    """缩到 side 以内，压到 room 字节上下。"""
    img.thumbnail((side, side))
    for quality in (85, 75, 60, 45):
        out = io.BytesIO()
        img.save(out, "JPEG", quality=quality, optimize=True)
        if out.tell() <= room:
            break
    return out.getvalue()
