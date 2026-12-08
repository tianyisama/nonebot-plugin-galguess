"""在现有数据库中补中文名与别名，不改角色池、作品、图片和会社筛选。"""

import argparse
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from .catalog import wiki_names
from .models import Character
from .names import api_character_names, merge_character_names, unique_names
from .text import normalize_name


def backup_database(path: Path, destination: Path) -> None:
    if destination.exists():
        return
    temporary = destination.with_name(f".{destination.name}.{uuid4().hex}.tmp")
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as source:
            with closing(sqlite3.connect(temporary)) as target:
                source.backup(target)
                if target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError(f"数据库备份校验失败：{path.name}")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def repair(root: Path, *, backup: bool = True) -> dict:
    root = root.resolve()
    catalog = root / "catalog.sqlite3"
    bank = root / "questions.sqlite3"
    if not catalog.is_file() or not bank.is_file():
        raise ValueError(
            "请将数据目录指向包含 catalog.sqlite3 和 questions.sqlite3 的 galguess 目录"
        )
    if backup:
        folder = root / "backups/names-0.3.1"
        folder.mkdir(parents=True, exist_ok=True)
        backup_database(catalog, folder / "catalog.sqlite3")
        backup_database(bank, folder / "questions.sqlite3")
    catalog_changes = 0
    with closing(sqlite3.connect(catalog)) as source:
        source.execute("PRAGMA foreign_keys=ON")
        rows = source.execute(
            "SELECT id,name,name_cn,aliases,raw_json FROM bgm_characters"
        ).fetchall()
        with source:
            for bid, name, old_chinese, old_aliases, raw in rows:
                record = json.loads(raw)
                if isinstance(record.get("infobox"), str):
                    chinese, aliases = wiki_names(
                        record.get("name", name), record["infobox"], record.get("name_cn") or ""
                    )
                else:
                    chinese, aliases = api_character_names(record)
                chinese = chinese or old_chinese or ""
                aliases = unique_names((name, chinese, *json.loads(old_aliases), *aliases))
                serialized = json.dumps(aliases, ensure_ascii=False)
                if chinese == (old_chinese or "") and set(json.loads(old_aliases)) == set(aliases):
                    continue
                source.execute(
                    "UPDATE bgm_characters SET name_cn=?,aliases=? WHERE id=?",
                    (chinese, serialized, bid),
                )
                source.executemany(
                    "INSERT OR IGNORE INTO bgm_names VALUES ('character',?,?)",
                    ((normalize_name(value), bid) for value in aliases if normalize_name(value)),
                )
                catalog_changes += 1
        names = defaultdict(list)
        preferred, ranks = {}, {"zh-Hans": 0, "zh": 0, "zh-Hant": 1}
        for cid, lang, name, latin in source.execute(
            "SELECT id,lang,name,latin FROM vndb_chars_names"
        ):
            names[cid].extend(value for value in (name, latin) if value)
            if lang in ranks and (cid not in preferred or ranks[lang] < preferred[cid][0]):
                preferred[cid] = (ranks[lang], name)
        for cid, name, latin in source.execute(
            "SELECT id,name,latin FROM vndb_chars_alias WHERE spoil='0'"
        ):
            names[cid].extend(value for value in (name, latin) if value)
        bgm = {
            bid: (name, chinese, json.loads(aliases))
            for bid, name, chinese, aliases in source.execute(
                "SELECT id,name,name_cn,aliases FROM bgm_characters",
            )
        }
        links = dict(source.execute("SELECT vndb_id,bgm_id FROM character_links"))
        works = defaultdict(set)
        for cid, vid in source.execute("SELECT DISTINCT id,vid FROM vndb_chars_vns"):
            works[cid].add(vid)
        source.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    changes = []
    with closing(sqlite3.connect(bank)) as target:
        before = {
            table: target.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("characters", "appearances", "works")
        }
        rows = target.execute("SELECT id,name,aliases,image_path FROM characters").fetchall()
        with target:
            for cid, old_name, old_aliases, image in rows:
                previous = Character(cid, old_name, tuple(json.loads(old_aliases)), image)
                preferred_name = preferred.get(cid, (None, old_name))[1]
                aliases = list(names[cid])
                linked = bgm.get(links.get(cid))
                if linked:
                    original, chinese, values = linked
                    aliases.extend((original, chinese, *values))
                    preferred_name = chinese or preferred_name
                incoming = Character(cid, preferred_name, unique_names(aliases), image)
                merged = merge_character_names(incoming, previous, work_ids=tuple(works[cid]))
                if merged.name == old_name and set(merged.aliases) == set(previous.aliases):
                    continue
                target.execute(
                    "UPDATE characters SET name=?,aliases=? WHERE id=?",
                    (
                        merged.name,
                        json.dumps(merged.aliases, ensure_ascii=False),
                        cid,
                    ),
                )
                extra = [name for name in merged.aliases if name not in previous.aliases]
                changes.append(
                    {"id": cid, "old_name": old_name, "name": merged.name, "added_aliases": extra}
                )
        after = {
            table: target.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in before
        }
        if before != after or target.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError("名字修补后的角色/作品关联校验失败")
        if target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("名字修补后的数据库完整性校验失败")
    report = {
        "version": "0.3.1",
        "bgm_name_rows_updated": catalog_changes,
        "characters_updated": len(changes),
        "display_names_updated": sum(row["name"] != row["old_name"] for row in changes),
        "pool_counts_unchanged": before == after,
        "pool_counts": after,
        "changes": changes,
    }
    (root / "name-repair-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            {key: value for key, value in report.items() if key != "changes"}, ensure_ascii=False
        ),
        flush=True,
    )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="为现有猜角色数据库补全中文名和别名，保留原角色池")
    parser.add_argument("--data-dir", type=Path, default=Path("data/galguess"))
    args = parser.parse_args()
    try:
        repair(args.data_dir)
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"中文名修补失败：{exc}\n")


if __name__ == "__main__":
    main()
