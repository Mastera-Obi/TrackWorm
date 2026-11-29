"""Extract the original SWAY symbol and build TrackWorm's web and Windows icons."""

from pathlib import Path

from PIL import Image, ImageDraw


ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "trackbench/studio/web"


def extract_symbol(sticker):
    # The symbol and the two-line wordmark have a transparent gutter between them.
    alpha = sticker.getchannel("A")
    left, top, right, bottom = alpha.getbbox()
    columns = alpha.getprojection()[0]
    split = columns.index(0, left + 1, right)
    symbol = sticker.crop((left, top, split, bottom))
    return symbol.crop(symbol.getchannel("A").getbbox())


def main():
    assets = WEB / "brand"
    assets.mkdir(exist_ok=True)
    with Image.open(WEB / "assets/sway.png") as sticker:
        symbol = extract_symbol(sticker.convert("RGBA"))
    symbol.save(assets / "sway-mark.png", optimize=True)

    # Use the original silhouette for the small launcher icon as well.
    size = 1024
    badge = Image.new("RGBA", (size, size))
    pen = ImageDraw.Draw(badge)
    pen.rounded_rectangle((26, 26, 998, 998), radius=222, fill="#202A35")
    mask = symbol.getchannel("A")
    mask.thumbnail((720, 752), Image.Resampling.LANCZOS)
    offset = ((size - mask.width) // 2, (size - mask.height) // 2)
    badge.paste("#18BCA9", offset, mask)
    icon = badge.resize((256, 256), Image.Resampling.LANCZOS)
    icon.save(assets / "trackworm-icon.png", optimize=True)
    icon.save(ROOT / "windows/TrackWorm.ico",
              sizes=[(n, n) for n in (16, 20, 24, 32, 40, 48, 64, 128, 256)])


if __name__ == "__main__":
    main()
