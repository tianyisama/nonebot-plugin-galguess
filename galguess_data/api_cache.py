import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .names import unique_names
from .sync import infobox_aliases
from .text import normalize_name


def apply_api_cache(catalog: Path, cache: Path) -> int:
    if not cache.is_dir():
        return 0
    count = 0
    with closing(sqlite3.connect(catalog)) as db, db:
        for kind, table in (("subjects", "bgm_subjects"), ("characters", "bgm_characters")):
            for path in (cache / kind).glob("*.json"):
                row = json.loads(path.read_text(encoding="utf-8"))
                if kind == "subjects" and row.get("type") != 4:
                    continue
                chinese, aliases = infobox_aliases(row)
                chinese = row.get("name_cn") or chinese or ""
                old = db.execute(
                    f"SELECT name,name_cn,aliases FROM {table} WHERE id=?", (row["id"],)
                ).fetchone()
                if old:
                    chinese = chinese or old[1] or ""
                    aliases.extend((old[0], old[1], *json.loads(old[2])))
                aliases.extend(x for x in (row["name"], chinese) if x)
                aliases = list(unique_names(aliases))
                values = (
                    row["id"],
                    row["name"],
                    chinese,
                    json.dumps(aliases, ensure_ascii=False),
                    row.get("summary", ""),
                )
                if kind == "subjects":
                    values += (row.get("date"),)
                values += (json.dumps(row, ensure_ascii=False),)
                db.execute(
                    f"INSERT OR REPLACE INTO {table} VALUES ({','.join('?' for _ in values)})",
                    values,
                )
                name_kind = "work" if kind == "subjects" else "character"
                db.execute(
                    "DELETE FROM bgm_names WHERE kind=? AND entity_id=?", (name_kind, row["id"])
                )
                db.executemany(
                    "INSERT OR IGNORE INTO bgm_names VALUES (?,?,?)",
                    (
                        (name_kind, normalize_name(alias), row["id"])
                        for alias in aliases
                        if normalize_name(alias)
                    ),
                )
                count += 1
        for path in (cache / "subjects").glob("*/characters.json"):
            subject_id = int(path.parent.name)
            rows = json.loads(path.read_text(encoding="utf-8"))
            db.execute("DELETE FROM bgm_relations WHERE subject_id=?", (subject_id,))
            db.executemany(
                "INSERT INTO bgm_relations VALUES (?,?,?)",
                (
                    (
                        subject_id,
                        row["id"],
                        {"主角": 1, "配角": 2, "客串": 3}.get(row["relation"], 2),
                    )
                    for row in rows
                ),
            )
    print(f"已整合 {count} 份认证 API 最新缓存。", flush=True)
    return count
