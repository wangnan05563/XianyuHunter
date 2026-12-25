"""生成微信朋友圈九宫格宣传配图（1080x1080）。

用法::

    pip install Pillow qrcode
    python scripts/make_moments_promo.py

输出目录：docs/marketing/朋友圈宣传-20261225/images/
配图取材于 docs/assets/product-shots/ 下的真实产品截图（示例数据已打码）。
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parents[1]
SHOTS = ROOT / "docs" / "assets" / "product-shots"
OUT = ROOT / "docs" / "marketing" / "朋友圈宣传-20261225" / "images"

GITHUB_URL = "https://github.com/wangnan05563/XianyuHunter"
GITHUB_SHORT = "github.com/wangnan05563/XianyuHunter"

# 品牌色（docs/assets/brand/xianyu-hunter-brand.json）
ORANGE_600 = (255, 98, 0)
ORANGE_500 = (255, 133, 51)
ORANGE_800 = (163, 61, 0)
ORANGE_50 = (255, 242, 232)
INK_900 = (38, 38, 38)
INK_600 = (89, 89, 89)
INK_500 = (107, 107, 107)
WHITE = (255, 255, 255)

FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REGULAR = r"C:\Windows\Fonts\msyh.ttc"
FONT_LIGHT = r"C:\Windows\Fonts\msyhl.ttc"

SIZE = 1080
_font_cache: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}


def font(path: str, size: int) -> ImageFont.FreeTypeFont:
    key = (path, size)
    if key not in _font_cache:
        _font_cache[key] = ImageFont.truetype(path, size)
    return _font_cache[key]


def fit_font(
    draw: ImageDraw.ImageDraw, text: str, path: str, size: int, max_w: float
) -> ImageFont.FreeTypeFont:
    """从 size 起逐级缩小，直到文本宽度不超过 max_w。"""
    while size > 18:
        f = font(path, size)
        if draw.textlength(text, font=f) <= max_w:
            return f
        size -= 2
    return font(path, 18)


def lerp(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return tuple(round(a + (b - a) * t) for a, b in zip(c1, c2))  # type: ignore[return-value]


def gradient(
    size: tuple[int, int],
    c1: tuple[int, int, int],
    c2: tuple[int, int, int],
    fx: float = 0.55,
    fy: float = 0.45,
) -> Image.Image:
    """低分辨率打点后放大，得到平滑的对角线性渐变。"""
    n = 135
    small = Image.new("RGB", (n, n))
    px = small.load()
    for y in range(n):
        for x in range(n):
            px[x, y] = lerp(c1, c2, (x + y) / (2 * (n - 1)))
    return small.resize(size, Image.BICUBIC).convert("RGBA")


def overlay(base: Image.Image) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    return layer, ImageDraw.Draw(layer)


def rounded_layer(
    size: tuple[int, int], box: tuple[int, int, int, int], radius: int, fill: tuple[int, ...]
) -> Image.Image:
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle(box, radius=radius, fill=fill)
    return layer


def paste_rounded(
    base: Image.Image,
    img: Image.Image,
    box: tuple[int, int, int, int],
    radius: int,
    border: tuple[int, int, int, int] | None = None,
    border_w: int = 2,
) -> None:
    """把图片以圆角遮罩贴到 base 的 box 区域（超采样遮罩抗锯齿）。"""
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    im = img.convert("RGB").resize((w, h), Image.LANCZOS)
    ss = 4
    mask = Image.new("L", (w * ss, h * ss), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, w * ss - 1, h * ss - 1), radius=radius * ss, fill=255
    )
    mask = mask.resize((w, h), Image.LANCZOS)
    base.paste(im, (x0, y0), mask)
    if border is not None:
        ov, d = overlay(base)
        d.rounded_rectangle(box, radius=radius, outline=border, width=border_w)
        base.alpha_composite(ov)


def soft_shadow(
    base: Image.Image,
    box: tuple[int, int, int, int],
    radius: int,
    blur: int = 22,
    offset: tuple[int, int] = (0, 14),
    color: tuple[int, int, int, int] = (150, 60, 0, 95),
) -> None:
    x0, y0, x1, y1 = box
    sh = rounded_layer(
        base.size,
        (x0 + offset[0], y0 + offset[1], x1 + offset[0], y1 + offset[1]),
        radius,
        color,
    )
    base.alpha_composite(sh.filter(ImageFilter.GaussianBlur(blur)))


def draw_text(
    img: Image.Image,
    xy: tuple[float, float],
    text: str,
    f: ImageFont.FreeTypeFont,
    fill: tuple[int, ...] = WHITE,
    anchor: str = "la",
) -> None:
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).text(xy, text, font=f, fill=fill, anchor=anchor)
    img.alpha_composite(layer)


def draw_logo_tile(img: Image.Image, x: int, y: int, size: int, radius: int) -> None:
    """白底圆角方块 + 品牌橙「闲」字标。"""
    tile = Image.new("RGBA", (size * 4, size * 4), (0, 0, 0, 0))
    d = ImageDraw.Draw(tile)
    d.rounded_rectangle((0, 0, size * 4 - 1, size * 4 - 1), radius=radius * 4, fill=WHITE)
    f = font(FONT_BOLD, int(size * 0.74 * 4))
    d.text((size * 2, size * 2 - size * 0.02 * 4), "闲", font=f, fill=ORANGE_600, anchor="mm")
    tile = tile.resize((size, size), Image.LANCZOS)
    img.alpha_composite(tile, (x, y))




# --------------------------------------------------------------------------------------
# 01 封面
# --------------------------------------------------------------------------------------
def build_cover() -> Image.Image:
    img = gradient((SIZE, SIZE), (222, 82, 12), (255, 142, 46))
    # 光晕圆
    ov, d = overlay(img)
    for cx, cy, r, a in [(180, 40, 300, 16), (1000, 20, 210, 12), (930, 1010, 300, 12), (60, 900, 190, 10)]:
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(255, 255, 255, a))
    img.alpha_composite(ov.filter(ImageFilter.GaussianBlur(2)))

    # 斜向光束
    ray, rd = overlay(img)
    rd.line([(140, 1140), (1120, 80)], fill=(255, 226, 170, 70), width=120)
    rd.line([(360, 1180), (1200, 280)], fill=(255, 235, 190, 44), width=38)
    img.alpha_composite(ray.filter(ImageFilter.GaussianBlur(38)))

    # 品牌行
    draw_logo_tile(img, 72, 72, 104, 26)
    draw_text(img, (200, 74), "闲鱼猎人", font(FONT_BOLD, 52), WHITE, "la")
    draw_text(img, (202, 138), "XianyuHunter · 开源项目", font(FONT_REGULAR, 28), (255, 255, 255, 228), "la")

    # 主标题（带柔和投影）
    ft = font(FONT_BOLD, 104)
    for text, y in [("捡漏这件事，", 262), ("交给程序盯。", 392)]:
        draw_text(img, (72 + 2, y + 8), text, ft, (150, 45, 0, 110), "la")
        draw_text(img, (72, y), text, ft, WHITE, "la")

    # 副标题
    sub = "关键词监控 · 价格过滤 · 卖家评估 · 自动抢单 · 即时推送"
    draw_text(img, (76, 545), sub, fit_font(ImageDraw.Draw(img), sub, FONT_REGULAR, 36, 940), (255, 255, 255, 242), "la")

    # 卖点胶囊
    chips = ["Windows 桌面版", "数据全本地", "MIT 开源", "内置 AI 客服"]
    fchip = font(FONT_BOLD, 31)
    tmp = ImageDraw.Draw(img)
    pad_x, gap, ch = 26, 16, 68
    widths = [int(tmp.textlength(c, font=fchip)) + pad_x * 2 for c in chips]
    x = (SIZE - (sum(widths) + gap * (len(chips) - 1))) // 2
    for c, w in zip(chips, widths):
        ov, d = overlay(img)
        d.rounded_rectangle((x, 626, x + w, 626 + ch), radius=ch // 2, fill=(255, 255, 255, 52))
        d.rounded_rectangle((x, 626, x + w, 626 + ch), radius=ch // 2, outline=(255, 255, 255, 120), width=2)
        img.alpha_composite(ov)
        draw_text(img, (x + w / 2, 626 + ch / 2 - 1), c, fchip, WHITE, "mm")
        x += w + gap

    # GitHub 地址卡片
    box = (64, 878, 1016, 1012)
    soft_shadow(img, box, 30, blur=24, offset=(0, 14), color=(130, 40, 0, 110))
    img.alpha_composite(rounded_layer(img.size, box, 30, (255, 255, 255, 250)))
    draw_text(img, (104, 902), "GitHub 开源地址 · 欢迎 Star", font(FONT_REGULAR, 28), INK_500, "la")
    url_font = fit_font(ImageDraw.Draw(img), GITHUB_SHORT, FONT_BOLD, 44, 740)
    draw_text(img, (104, 1012 - 14), GITHUB_SHORT, url_font, INK_900, "ls")
    # 右侧圆形箭头
    cxp, cyp, r = 948, 945, 42
    ov, d = overlay(img)
    d.ellipse((cxp - r, cyp - r, cxp + r, cyp + r), fill=ORANGE_600 + (255,))
    d.line([(cxp - 12, cyp), (cxp + 12, cyp)], fill=WHITE + (255,), width=6)
    d.line([(cxp + 2, cyp - 11), (cxp + 13, cyp), (cxp + 2, cyp + 11)], fill=WHITE + (255,), width=6, joint="curve")
    img.alpha_composite(ov)

    draw_text(img, (SIZE / 2, 1044), "仅供个人学习研究 · 使用前请阅读 README 风险说明", font(FONT_REGULAR, 25), (255, 255, 255, 222), "mm")
    return img


# --------------------------------------------------------------------------------------
# 02-06 / 08 功能卡片（统一版式）
# --------------------------------------------------------------------------------------
FEATURE_CARDS = [
    dict(no="02", file="任务管理", title="想蹲什么，建个任务就行", sub="关键词 + 价格区间 + 巡检周期，90~150 秒自动搜一轮", shot="01-tasks.png"),
    dict(no="03", file="价格策略", title="先算账，再出手", sub="上限 / 下限防引流 / 市场参考价 / 同类低价 TopN，四档独立开关", shot="04-price-strategy.png"),
    dict(no="04", file="评估明细", title="卖家靠不靠谱，打分说话", sub="职业度 · 信用 · 纠纷 · 价格异动，四项评分一目了然", shot="03-evaluations.png"),
    dict(no="05", file="抢单记录", title="抢不抢、怎么抢，你说了算", sub="自动 / 半自动 / 确认 / 仅通知，下单前再核对一次价格容差", shot="05-orders.png"),
    dict(no="06", file="通知渠道", title="八个推送渠道，一个都不漏", sub="Server酱 · PushPlus · Bark · 钉钉 · 企微 · TG · ntfy · Webhook", shot="06-notifier.png"),
    dict(no="08", file="反爬与登录管理", title="能跑，更要跑得稳", sub="限速 · 类人操作间隔 · 登录态分层轮换 · 风控即暂停", shot="09-anticrawl.png"),
]


def build_feature(card: dict) -> Image.Image:
    img = Image.new("RGBA", (SIZE, SIZE), ORANGE_50 + (255,))
    # 顶部橙色渐变头图
    header = gradient((SIZE, 320), (255, 122, 26), (240, 78, 0))
    img.paste(header, (0, 0))

    # 头部装饰圆
    ov, d = overlay(img)
    d.ellipse((760, -160, 1220, 300), fill=(255, 255, 255, 26))
    d.ellipse((930, 150, 1130, 350), fill=(255, 255, 255, 20))
    img.alpha_composite(ov)

    # 半透明大序号水印
    draw_text(img, (1028, 276), card["no"], font(FONT_BOLD, 212), (255, 255, 255, 30), "rs")

    # 序号胶囊
    pill = f"{card['no']} / 09"
    fp = font(FONT_BOLD, 27)
    pw = int(d.textlength(pill, font=fp)) + 40
    ov, d2 = overlay(img)
    d2.rounded_rectangle((64, 52, 64 + pw, 106), radius=27, fill=(255, 255, 255, 46))
    img.alpha_composite(ov)
    draw_text(img, (64 + pw / 2, 78), pill, fp, WHITE, "mm")

    # 标题 / 副标题
    draw_text(img, (62 + 1, 128 + 5), card["title"], fit_font(d, card["title"], FONT_BOLD, 70, 800), (150, 45, 0, 120), "la")
    draw_text(img, (62, 128), card["title"], fit_font(d, card["title"], FONT_BOLD, 70, 800), WHITE, "la")
    draw_text(img, (66, 224), card["sub"], fit_font(d, card["sub"], FONT_REGULAR, 34, 950), (255, 255, 255, 240), "la")

    # 截图卡片
    shot = Image.open(SHOTS / card["shot"])
    box = (30, 352, 1050, 926)
    soft_shadow(img, box, 26, blur=26, offset=(0, 16), color=(140, 60, 10, 96))
    paste_rounded(img, shot, box, 26, border=(255, 255, 255, 255), border_w=3)
    ov, db = overlay(img)
    db.rounded_rectangle(box, radius=26, outline=(255, 196, 150, 200), width=2)
    img.alpha_composite(ov)

    # 底部品牌行
    draw_logo_tile(img, 62, 962, 54, 14)
    draw_text(img, (130, 978), "闲鱼猎人", font(FONT_BOLD, 30), ORANGE_800, "lm")
    draw_text(img, (1016, 980), GITHUB_SHORT, font(FONT_REGULAR, 25), INK_500, "rm")
    return img


# --------------------------------------------------------------------------------------
# 07 移动端卡片
# --------------------------------------------------------------------------------------
def build_mobile() -> Image.Image:
    img = Image.new("RGBA", (SIZE, SIZE), ORANGE_50 + (255,))
    header = gradient((SIZE, 320), (255, 122, 26), (240, 78, 0))
    img.paste(header, (0, 0))
    ov, d = overlay(img)
    d.ellipse((760, -160, 1220, 300), fill=(255, 255, 255, 26))
    img.alpha_composite(ov)

    draw_text(img, (1028, 276), "07", font(FONT_BOLD, 212), (255, 255, 255, 30), "rs")
    fp = font(FONT_BOLD, 27)
    pill = "07 / 09"
    pw = int(d.textlength(pill, font=fp)) + 40
    ov, d2 = overlay(img)
    d2.rounded_rectangle((64, 52, 64 + pw, 106), radius=27, fill=(255, 255, 255, 46))
    img.alpha_composite(ov)
    draw_text(img, (64 + pw / 2, 78), pill, fp, WHITE, "mm")
    draw_text(img, (62 + 1, 128 + 5), "出门在外，手机也能盯盘", fit_font(d, "出门在外，手机也能盯盘", FONT_BOLD, 70, 860), (150, 45, 0, 120), "la")
    draw_text(img, (62, 128), "出门在外，手机也能盯盘", fit_font(d, "出门在外，手机也能盯盘", FONT_BOLD, 70, 860), WHITE, "la")
    draw_text(img, (66, 224), "PWA 装到手机主屏幕，看任务 · 收通知 · 改配置", fit_font(d, "PWA 装到手机主屏幕，看任务 · 收通知 · 改配置", FONT_REGULAR, 34, 950), (255, 255, 255, 240), "la")

    # 右侧手机样机
    shot = Image.open(SHOTS / "07-mobile-dashboard.png")
    ph_w = 326
    ph_h = round(ph_w * shot.height / shot.width)  # 390x844 -> ~705
    bezel = 12
    px0, py0 = 672, 344
    outer = (px0, py0, px0 + ph_w + bezel * 2, py0 + ph_h + bezel * 2)
    soft_shadow(img, outer, 52, blur=30, offset=(0, 20), color=(140, 60, 10, 120))
    img.alpha_composite(rounded_layer(img.size, outer, 52, (28, 28, 30, 255)))
    paste_rounded(img, shot, (outer[0] + bezel, outer[1] + bezel, outer[2] - bezel, outer[3] - bezel), 40)
    # 听筒（灵动岛）
    notch_x = (outer[0] + outer[2]) // 2
    ov, dh = overlay(img)
    dh.rounded_rectangle((notch_x - 44, outer[1] + 20, notch_x + 44, outer[1] + 30), radius=5, fill=(70, 70, 74, 255))
    img.alpha_composite(ov)

    # 左侧三条卖点
    items = [
        ("01", "实时仪表盘", "发现 / 评估 / 抢单 / 告警，一屏掌握"),
        ("02", "任务随时管", "启动、暂停、改配置，单手就能搞定"),
        ("03", "告警深链直达", "点开通知，直接跳到商品与订单"),
    ]
    y = 392
    for no, title, desc in items:
        ov, dc = overlay(img)
        dc.rounded_rectangle((64, y + 4, 64 + 60, y + 64), radius=16, fill=ORANGE_600 + (255,))
        img.alpha_composite(ov)
        draw_text(img, (64 + 30, y + 33), no, font(FONT_BOLD, 28), WHITE, "mm")
        draw_text(img, (144, y - 2), title, font(FONT_BOLD, 40), INK_900, "la")
        draw_text(img, (144, y + 56), desc, fit_font(dc, desc, FONT_REGULAR, 28, 480), INK_600, "la")
        y += 172

    # 底部品牌行（左侧两行，避让右侧手机样机）
    draw_logo_tile(img, 62, 930, 54, 14)
    draw_text(img, (130, 946), "闲鱼猎人", font(FONT_BOLD, 30), ORANGE_800, "lm")
    draw_text(img, (64, 1024), GITHUB_SHORT, font(FONT_REGULAR, 25), INK_500, "lm")
    return img


# --------------------------------------------------------------------------------------
# 09 尾卡：二维码
# --------------------------------------------------------------------------------------
def qr_image(url: str, px: int) -> Image.Image:
    import qrcode
    from qrcode.constants import ERROR_CORRECT_M

    qr = qrcode.QRCode(error_correction=ERROR_CORRECT_M, box_size=12, border=2)
    qr.add_data(url)
    qr.make(fit=True)
    im = qr.make_image(fill_color="#1F1F1F", back_color="white")
    im = im.get_image() if hasattr(im, "get_image") else im
    return im.convert("RGB").resize((px, px), Image.LANCZOS)


def build_tail() -> Image.Image:
    img = gradient((SIZE, SIZE), (225, 82, 12), (255, 140, 44))
    ov, d = overlay(img)
    for cx, cy, r, a in [(140, 100, 280, 14), (1010, 160, 220, 12), (960, 1000, 260, 12)]:
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(255, 255, 255, a))
    img.alpha_composite(ov.filter(ImageFilter.GaussianBlur(2)))
    ray, rd = overlay(img)
    rd.line([(60, 900), (1080, 620)], fill=(255, 228, 175, 42), width=90)
    img.alpha_composite(ray.filter(ImageFilter.GaussianBlur(46)))

    # 品牌行（居中）
    draw = ImageDraw.Draw(img)
    name = "闲鱼猎人 · XianyuHunter"
    fname = font(FONT_BOLD, 48)
    tw = draw.textlength(name, font=fname)
    total = 88 + 24 + tw
    sx = (SIZE - total) / 2
    draw_logo_tile(img, int(sx), 66, 88, 22)
    draw_text(img, (sx + 112, 110), name, fname, WHITE, "lm")

    # 大标题
    draw_text(img, (SIZE / 2 + 1, 214), "开源地址 · 扫码直达", font(FONT_BOLD, 78), (150, 45, 0, 110), "ma")
    draw_text(img, (SIZE / 2, 208), "开源地址 · 扫码直达", font(FONT_BOLD, 78), WHITE, "ma")

    # 二维码白卡
    box = (334, 330, 746, 742)
    soft_shadow(img, box, 34, blur=26, offset=(0, 16), color=(120, 35, 0, 120))
    img.alpha_composite(rounded_layer(img.size, box, 34, WHITE + (255,)))
    img.paste(qr_image(GITHUB_URL, 372), (354, 350))

    draw_text(img, (SIZE / 2, 792), GITHUB_SHORT, font(FONT_BOLD, 44), WHITE, "ma")
    draw_text(img, (SIZE / 2, 860), "Releases 页下载 Windows 安装包（标准版 / 轻量版）", font(FONT_REGULAR, 31), (255, 255, 255, 240), "ma")
    draw_text(img, (SIZE / 2, 918), "MIT License · 欢迎 Star / Issue / PR", font(FONT_BOLD, 32), WHITE, "ma")

    # 免责声明
    ov, d2 = overlay(img)
    d2.rounded_rectangle((60, 978, SIZE - 60, 1052), radius=20, fill=(120, 35, 0, 86))
    img.alpha_composite(ov)
    draw_text(img, (SIZE / 2, 1015), "仅供个人学习研究 · 自动化存在账号受限风险，请低频使用并遵守平台规则", font(FONT_REGULAR, 26), (255, 255, 255, 236), "mm")
    return img


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    outputs: list[tuple[str, Image.Image]] = [("01-封面.png", build_cover())]
    for card in FEATURE_CARDS[:5]:
        outputs.append((f"{card['no']}-{card['file']}.png", build_feature(card)))
    outputs.append(("07-移动端.png", build_mobile()))
    for card in FEATURE_CARDS[5:]:
        outputs.append((f"{card['no']}-{card['file']}.png", build_feature(card)))
    outputs.append(("09-扫码下载.png", build_tail()))

    for name, im in outputs:
        im.convert("RGB").save(OUT / name, "PNG", optimize=True)
        print("saved", OUT / name)
    return 0


if __name__ == "__main__":
    sys.exit(main())