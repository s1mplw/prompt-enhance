"""生成应用图标：深蓝圆角底 + 白色双星闪光（对应原版按钮的图标语言）。"""

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent / "icon.ico"
BLUE = (24, 95, 165, 255)
WHITE = (255, 255, 255, 255)


def draw_icon(size: int) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    d.rounded_rectangle([0, 0, size - 1, size - 1],
                        radius=int(size * 0.20), fill=BLUE)

    def sparkle(cx: float, cy: float, radius: float, ratio: float = 0.26) -> None:
        dd = radius * ratio
        pts = [
            (cx, cy - radius),
            (cx + dd, cy - dd),
            (cx + radius, cy),
            (cx + dd, cy + dd),
            (cx, cy + radius),
            (cx - dd, cy + dd),
            (cx - radius, cy),
            (cx - dd, cy - dd),
        ]
        d.polygon(pts, fill=WHITE)

    sparkle(size * 0.40, size * 0.38, size * 0.245)
    sparkle(size * 0.71, size * 0.70, size * 0.115)
    return img


def main() -> None:
    big = draw_icon(512)
    big.save(OUT, format="ICO",
             sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print(f"已生成 {OUT} ({OUT.stat().st_size} bytes)")
    # 同时留一张 png 便于预览
    big.resize((128, 128), Image.LANCZOS).save(OUT.with_suffix(".png"))


if __name__ == "__main__":
    main()
