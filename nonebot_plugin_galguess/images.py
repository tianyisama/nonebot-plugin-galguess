from io import BytesIO
from random import Random

from PIL import Image, ImageFilter, ImageOps

from .galguess_data.models import Question
from .galguess_data.store import EmptyBank, Store


def decode(raw: bytes) -> Image.Image:
    with Image.open(BytesIO(raw)) as source:
        source.load()
        image = ImageOps.exif_transpose(source).convert("RGBA")
    background = Image.new("RGBA", image.size, "white")
    return Image.alpha_composite(background, image).convert("RGB")


def encode(image: Image.Image) -> bytes:
    output = BytesIO()
    image.save(output, format="JPEG", quality=92)
    return output.getvalue()


def load_question(
    store: Store,
    work_ids: tuple[str, ...] | None = None,
) -> tuple[Question, bytes, Image.Image]:
    for question in store.candidates(work_ids=work_ids):
        try:
            raw = store.image_path(question).read_bytes()
            return question, raw, decode(raw)
        except (OSError, ValueError):
            continue
    raise EmptyBank("题库图片缺失或损坏，请重新同步")


def blurred(image: Image.Image, radius: float) -> bytes:
    return encode(image.filter(ImageFilter.GaussianBlur(radius)))


def random_crop(image: Image.Image, rng: Random | None = None) -> bytes:
    rng = rng or Random()
    width, height = image.size
    crop_width = min(width, max(1, round(width * rng.uniform(0.25, 0.5))))
    crop_height = min(height, max(1, round(height * rng.uniform(0.25, 0.5))))
    left = rng.randint(0, width - crop_width)
    top = rng.randint(0, height - crop_height)
    return encode(image.crop((left, top, left + crop_width, top + crop_height)))
