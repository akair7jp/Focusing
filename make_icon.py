"""Focusing のアイコン (icon.png / icon.ico) を生成する。"""
from PIL import Image, ImageDraw

size = 1024
img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle([0, 0, size, size], radius=size // 5, fill=(88, 101, 242, 255))
cx = cy = size // 2
for r in (size * 0.30, size * 0.19):
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(255, 255, 255, 255), width=size // 28)
r = size * 0.07
d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(255, 255, 255, 255))
img.save("assets/icon.png")
img.save("assets/icon.ico", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
