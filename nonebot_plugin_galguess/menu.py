import hashlib
import json
import math
from pathlib import Path
from threading import Lock
from uuid import uuid4

from PIL import Image, ImageDraw, ImageFont

from .galguess_data.companies import Company, CompanyIndex, Mode, atomic_json

RENDER_VERSION = 2
_render_lock = Lock()
FONT_PATH = Path(__file__).parent / "assets/NotoSansCJKsc-Regular.otf"
WIDTH = 1200
MARGIN = 54
ROW_HEIGHT = 92
HEADER_HEIGHT = 258
FOOTER_HEIGHT = 64
COLORS = {
    "background": "#FFFFFF",
    "text": "#182334",
    "muted": "#586477",
    "line": "#DDE3EB",
    "alternate": "#F4F6F9",
    "normal": "#274FC4",
    "niche": "#17705E",
}


def split_companies(
    companies: tuple[Company, ...],
) -> tuple[tuple[Company, ...], tuple[Company, ...]]:
    midpoint = math.ceil(len(companies) / 2)
    return companies[:midpoint], companies[midpoint:]


def _ellipsize(
    draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, width: int
) -> str:
    if draw.textlength(text, font=font) <= width:
        return text
    while text and draw.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return text + "…"


def _name_lines(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, width: int):
    lines, current = [], ""
    for char in text:
        if current and draw.textlength(current + char, font=font) > width:
            lines.append(current)
            current = char
        else:
            current += char
    if current:
        lines.append(current)
    return lines or [""]


def render_page(
    companies: tuple[Company, ...], mode: Mode, page: int, total: int, selection_timeout: float = 30
) -> Image.Image:
    fonts = {size: ImageFont.truetype(str(FONT_PATH), size) for size in (22, 25, 29, 34, 50)}
    height = HEADER_HEIGHT + max(1, len(companies)) * ROW_HEIGHT + FOOTER_HEIGHT
    image = Image.new("RGB", (WIDTH, height), COLORS["background"])
    draw = ImageDraw.Draw(image)
    accent = COLORS[mode]
    title = "猜角色 · 会社选择" if mode == "normal" else "猜小众角色 · 会社选择"
    subtitle = (
        "至少一部作品有 1,000 人评分"
        if mode == "normal"
        else "至少一部作品有 500 人评分，且没有作品达到 1,000 人评分"
    )
    draw.rectangle((0, 0, WIDTH, 10), fill=accent)
    draw.text((MARGIN, 40), title, font=fonts[50], fill=COLORS["text"])
    draw.text((WIDTH - MARGIN, 55), f"{page} / 2", font=fonts[29], fill=accent, anchor="ra")
    draw.text((MARGIN, 116), subtitle, font=fonts[25], fill=COLORS["muted"])
    draw.text(
        (MARGIN, 159),
        f"共 {total} 家 · 由发起者发送 /ID 或 /会社名 · {selection_timeout:g} 秒内选择",
        font=fonts[25],
        fill=COLORS["text"],
    )
    top = HEADER_HEIGHT - 54
    draw.line((MARGIN, top, WIDTH - MARGIN, top), fill=COLORS["line"], width=2)
    draw.text((MARGIN + 8, top + 16), "ID", font=fonts[25], fill=COLORS["muted"])
    draw.text((168, top + 16), "会社 / 品牌", font=fonts[25], fill=COLORS["muted"])
    draw.text((976, top + 16), "作品", font=fonts[25], fill=COLORS["muted"], anchor="ra")
    draw.text(
        (WIDTH - MARGIN - 8, top + 16), "角色", font=fonts[25], fill=COLORS["muted"], anchor="ra"
    )
    for offset, company in enumerate(companies):
        y = HEADER_HEIGHT + offset * ROW_HEIGHT
        if offset % 2 == 0:
            draw.rectangle((MARGIN, y, WIDTH - MARGIN, y + ROW_HEIGHT), fill=COLORS["alternate"])
        draw.text((MARGIN + 10, y + 25), str(company.number), font=fonts[34], fill=accent)
        name_font = fonts[34]
        lines = _name_lines(draw, company.title, name_font, 710)
        if len(lines) > 2:
            name_font = fonts[29]
            lines = _name_lines(draw, company.title, name_font, 710)
        if len(lines) > 2:
            name_font = fonts[25]
            lines = _name_lines(draw, company.title, name_font, 710)
        if len(lines) > 2:
            raise ValueError(f"会社名称超过两行：{company.title}")
        if len(lines) == 2:
            for line_number, line in enumerate(lines):
                draw.text(
                    (168, y + 4 + line_number * 42), line, font=name_font, fill=COLORS["text"]
                )
        else:
            alias_parts = []
            if company.name != company.title:
                alias_parts.append(company.name)
            alias_parts.extend(
                alias
                for alias in company.aliases
                if any("\u4e00" <= char <= "\u9fff" for char in alias)
            )
            secondary = " · ".join(dict.fromkeys(alias_parts))
            draw.text(
                (168, y + (5 if secondary else 25)), lines[0], font=name_font, fill=COLORS["text"]
            )
            if secondary:
                draw.text(
                    (168, y + 53),
                    _ellipsize(draw, secondary, fonts[22], 710),
                    font=fonts[22],
                    fill=COLORS["muted"],
                )
        draw.text(
            (976, y + 26),
            f"{len(company.work_ids):,}",
            font=fonts[29],
            fill=COLORS["text"],
            anchor="ra",
        )
        draw.text(
            (WIDTH - MARGIN - 8, y + 26),
            f"{company.characters:,}",
            font=fonts[29],
            fill=COLORS["text"],
            anchor="ra",
        )
    footer = height - FOOTER_HEIGHT + 18
    draw.text(
        (MARGIN, footer),
        "作品与角色数量包含该会社当前题库中的全部作品、全部角色。",
        font=fonts[22],
        fill=COLORS["muted"],
    )
    return image


def ensure_menu_images(
    index: CompanyIndex, directory: Path, selection_timeout: float = 30
) -> dict[Mode, tuple[Path, Path]]:
    with _render_lock:
        return _ensure_menu_images(index, directory, selection_timeout)


def _ensure_menu_images(
    index: CompanyIndex, directory: Path, selection_timeout: float
) -> dict[Mode, tuple[Path, Path]]:
    directory.mkdir(parents=True, exist_ok=True)
    font_stat = FONT_PATH.stat()
    signature = hashlib.sha256(
        json.dumps(
            {
                "data": index.fingerprint,
                "render": RENDER_VERSION,
                "font": [font_stat.st_size, font_stat.st_mtime_ns],
                "selection_timeout": selection_timeout,
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()
    paths = {
        mode: (directory / f"{mode}-1.png", directory / f"{mode}-2.png")
        for mode in ("normal", "niche")
    }
    manifest = directory / "menu-images.json"
    if manifest.is_file():
        try:
            cached = json.loads(manifest.read_text(encoding="utf-8"))
            if cached.get("fingerprint") == signature and all(
                path.is_file() and path.stat().st_size > 0
                for pair in paths.values()
                for path in pair
            ):
                return paths
        except (OSError, ValueError):
            pass
    for mode in ("normal", "niche"):
        companies = index.group(mode)
        for number, rows in enumerate(split_companies(companies), 1):
            target = paths[mode][number - 1]
            temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
            try:
                with render_page(rows, mode, number, len(companies), selection_timeout) as image:
                    image.save(temporary, format="PNG", compress_level=6)
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
    atomic_json(manifest, {"fingerprint": signature})
    return paths
