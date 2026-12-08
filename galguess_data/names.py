import html
import json
import re
from functools import lru_cache
from pathlib import Path

from .models import Character
from .text import normalize_name, simplify_name

CHINESE_LABELS = {
    "简体中文名": 0,
    "中文名": 1,
    "繁体中文名": 2,
    "正体中文名": 2,
    "正體中文名": 2,
    "中文译名": 3,
    "中文譯名": 3,
    "第二中文名": 10,
    "第三中文名": 11,
}
PLACEHOLDERS = {"", "无", "無", "暂无", "暫無", "未知", "不明", "不详", "不詳", "-", "?", "？"}
KANA = re.compile(
    r"[\u3041-\u3096\u309d-\u309f\u30a1-\u30fa\u30fd-\u30ff\u31f0-\u31ff\uff66-\uff9f\u3005]"
)
ALIAS_LABELS = {"日文名", "英文名", "罗马字", "羅馬字", "纯假名", "純假名", "昵称", "暱稱"}


def unique_names(values) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(value.strip() for value in values if isinstance(value, str) and value.strip())
    )


def is_chinese_display(value: str) -> bool:
    return bool(re.search(r"[\u3400-\u9fff]", value)) and not KANA.search(value)


def collect_infobox_names(name: str, fields, name_cn: str = "") -> tuple[str | None, list[str]]:
    aliases = [name]
    candidates = []

    def add_chinese(label: str, value: str):
        value = html.unescape(value).strip()
        if value in PLACEHOLDERS:
            return
        aliases.append(value)
        if not KANA.search(value) and (CHINESE_LABELS[label] < 10 or is_chinese_display(value)):
            converted = simplify_name(value)
            aliases.append(converted)
            candidates.append((CHINESE_LABELS[label], len(candidates), converted))

    if name_cn:
        add_chinese("简体中文名", name_cn)
    for key, value in fields:
        key = key.strip()
        if key in CHINESE_LABELS and isinstance(value, str):
            add_chinese(key, value)
        elif key == "别名":
            if isinstance(value, str):
                if value.strip():
                    aliases.append(value)
            elif isinstance(value, list):
                for entry in value:
                    if isinstance(entry, str):
                        aliases.append(entry)
                        continue
                    if not isinstance(entry, dict) or not isinstance(entry.get("v"), str):
                        continue
                    label, alias = entry.get("k", "").strip(), entry["v"].strip()
                    if label in CHINESE_LABELS:
                        add_chinese(label, alias)
                    elif alias:
                        aliases.append(alias)
        elif key in ALIAS_LABELS and isinstance(value, str) and value.strip():
            aliases.append(value)
    preferred = min(candidates)[2] if candidates else None
    return preferred, list(unique_names(aliases))


def api_character_names(character: dict) -> tuple[str | None, list[str]]:
    fields = [
        (item.get("key", ""), item.get("value"))
        for item in (character.get("infobox") or [])
        if isinstance(item, dict)
    ]
    return collect_infobox_names(character.get("name", ""), fields, character.get("name_cn") or "")


@lru_cache(maxsize=1)
def localizations() -> dict:
    path = Path(__file__).parent / "resources/character_names.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    return data["characters"]


def localization_for(character: Character, work_ids: tuple[str, ...]) -> dict | None:
    entry = localizations().get(character.id)
    if not entry or not set(work_ids).intersection(entry["work_ids"]):
        return None
    actual = {normalize_name(value) for value in (character.name, *character.aliases)}
    known = {normalize_name(value) for value in entry["original_names"]}
    return entry if actual.intersection(known) else None


def merge_character_names(
    incoming: Character,
    previous: Character | None = None,
    *,
    work_ids: tuple[str, ...] = (),
    forced_name: str | None = None,
) -> Character:
    aliases = [incoming.name, *incoming.aliases]
    name = incoming.name
    if previous:
        aliases.extend((previous.name, *previous.aliases))
        if is_chinese_display(previous.name) and not is_chinese_display(name):
            name = previous.name
    identity = Character(incoming.id, name, unique_names(aliases), incoming.image_path)
    entry = localization_for(identity, work_ids)
    if entry:
        aliases.extend((entry["name"], *entry["aliases"], *entry["original_names"]))
        original_names = {normalize_name(value) for value in entry["original_names"]}
        if not is_chinese_display(name) or normalize_name(name) in original_names:
            name = entry["name"]
    if is_chinese_display(name):
        name = simplify_name(name)
    if forced_name:
        name = forced_name
    return Character(incoming.id, name, unique_names((name, *aliases)), incoming.image_path)
