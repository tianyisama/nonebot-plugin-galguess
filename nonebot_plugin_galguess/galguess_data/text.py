import html
import re
import unicodedata
from functools import lru_cache

from opencc import OpenCC

_simplify = OpenCC("t2s")
# 在模块导入时完成惰性初始化，后续不同群的工作线程只读取转换字典。
_simplify.convert("")


def simplify_name(value: str) -> str:
    return _simplify.convert(unicodedata.normalize("NFKC", value)).strip()


@lru_cache(maxsize=4096)
def normalize_name(value: str) -> str:
    value = _simplify.convert(unicodedata.normalize("NFKC", value).casefold())
    return "".join(c for c in value if c.isalnum())


def parse_guess(text: str) -> str | None:
    if not text.startswith("/") or text.startswith(("/猜角色", "/猜小众角色")):
        return None
    answer = text[1:].strip()
    return answer if normalize_name(answer) else None


def plain_summary(value: str | None) -> str:
    value = re.sub(r"\[spoiler\].*?\[/spoiler\]", "", value or "", flags=re.I | re.S)
    value = re.sub(r"\[url=[^\]]+\](.*?)\[/url\]", r"\1", value, flags=re.I | re.S)
    value = re.sub(r"\[/?(?:b|i|u|s|quote|raw|code)(?:=[^\]]*)?\]", "", value, flags=re.I)
    return html.unescape(value).strip()
