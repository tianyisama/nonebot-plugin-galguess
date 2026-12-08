import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from .models import Character
from .names import merge_character_names
from .store import SCHEMA
from .text import normalize_name, plain_summary


def grouped_names(db: sqlite3.Connection, table: str, name_column: str):
    result, preferred = defaultdict(list), {}
    ranks = {"zh-Hans": 0, "zh": 0, "zh-Hant": 1, "ja": 2, "en": 3}
    for entity, lang, name, latin in db.execute(f"SELECT id,lang,{name_column},latin FROM {table}"):
        result[entity].extend(x for x in (name, latin) if x)
        rank = ranks.get(lang, 4)
        if entity not in preferred or rank < preferred[entity][0]:
            preferred[entity] = (rank, name)
    return result, {key: value[1] for key, value in preferred.items()}


def merge_catalog(path: Path, overrides: dict) -> dict:
    with closing(sqlite3.connect(path)) as db:
        work_names, _ = grouped_names(db, "vndb_vn_titles", "title")
        char_names, _ = grouped_names(db, "vndb_chars_names", "name")
        for entity, alias in db.execute("SELECT id,alias FROM vndb_vn"):
            work_names[entity].extend((alias or "").splitlines())
        for entity, name, latin in db.execute(
            "SELECT id,name,latin FROM vndb_chars_alias WHERE spoil='0'",
        ):
            char_names[entity].extend(x for x in (name, latin) if x)
        bgm_subjects = {row[0] for row in db.execute("SELECT id FROM bgm_subjects")}
        bgm_work_names, bgm_primary_names = defaultdict(set), defaultdict(set)
        for name, entity in db.execute(
            "SELECT normalized,entity_id FROM bgm_names WHERE kind='work'"
        ):
            bgm_work_names[name].add(entity)
        for entity, name in db.execute("SELECT id,name FROM bgm_subjects"):
            bgm_primary_names[normalize_name(name)].add(entity)
        direct = defaultdict(set)
        for vid, value in db.execute("""
            SELECT v.id,e.value FROM vndb_vn_extlinks v
            JOIN vndb_extlinks e ON e.id=v.link WHERE e.site='bgmtv'
            UNION
            SELECT v.vid,e.value FROM vndb_releases_extlinks r
            JOIN vndb_extlinks e ON e.id=r.link JOIN vndb_releases_vn v ON v.id=r.id
            WHERE e.site='bgmtv'
        """):
            if str(value).isdigit() and int(value) in bgm_subjects:
                direct[vid].add(int(value))
        db.executescript("""
            DROP TABLE IF EXISTS work_links;
            DROP TABLE IF EXISTS character_links;
            DROP TABLE IF EXISTS unmatched_work_candidates;
            CREATE TABLE work_links (vndb_id TEXT PRIMARY KEY,bgm_id INTEGER,method TEXT);
            CREATE INDEX work_links_bgm ON work_links(bgm_id);
            CREATE TABLE character_links (vndb_id TEXT PRIMARY KEY,bgm_id INTEGER,method TEXT);
            CREATE TABLE unmatched_work_candidates (vndb_id TEXT PRIMARY KEY,candidates TEXT);
        """)
        work_links, ambiguous = {}, 0
        with db:
            for vid, olang in db.execute("SELECT id,olang FROM vndb_vn").fetchall():
                override_id = overrides.get("works", {}).get(vid, {}).get("bangumi_id")
                candidates, method = set(), ""
                if override_id and int(override_id) in bgm_subjects:
                    candidates, method = {int(override_id)}, "explicit_mapping"
                elif len(direct[vid]) == 1:
                    candidates, method = direct[vid], "source_link"
                else:
                    original = db.execute(
                        "SELECT title FROM vndb_vn_titles WHERE id=? AND lang=?",
                        (vid, olang),
                    ).fetchone()
                    if original:
                        candidates = bgm_primary_names.get(normalize_name(original[0]), set())
                        method = "exact_original_title"
                    if not candidates:
                        candidates = set().union(
                            *(
                                bgm_work_names.get(normalize_name(name), set())
                                for name in work_names[vid]
                                if len(normalize_name(name)) >= 4
                            )
                        )
                        method = "exact_title_alias"
                if len(candidates) == 1:
                    bgm_id = next(iter(candidates))
                    work_links[vid] = bgm_id
                    db.execute("INSERT INTO work_links VALUES (?,?,?)", (vid, bgm_id, method))
                elif candidates:
                    ambiguous += 1
                    db.execute(
                        "INSERT INTO unmatched_work_candidates VALUES (?,?)",
                        (
                            vid,
                            json.dumps(sorted(candidates)),
                        ),
                    )

        # 角色必须在已确认的同一游戏中匹配；全库同名不会被直接合并。
        names_in_work = defaultdict(lambda: defaultdict(set))
        aliases = {
            entity: json.loads(names)
            for entity, names in db.execute("SELECT id,aliases FROM bgm_characters")
        }
        for subject, character in db.execute("SELECT subject_id,character_id FROM bgm_relations"):
            for alias in aliases.get(character, ()):
                name = normalize_name(alias)
                if name:
                    names_in_work[subject][name].add(character)
        candidates_by_char = defaultdict(set)
        for cid, vid in db.execute("SELECT DISTINCT id,vid FROM vndb_chars_vns WHERE spoil='0'"):
            if vid not in work_links:
                continue
            index = names_in_work[work_links[vid]]
            for name in char_names[cid]:
                candidates_by_char[cid].update(index.get(normalize_name(name), ()))
        count = 0
        with db:
            for cid, candidates in candidates_by_char.items():
                explicit = overrides.get("characters", {}).get(cid, {}).get("bangumi_id")
                if explicit and int(explicit) in candidates:
                    candidates = {int(explicit)}
                if len(candidates) == 1:
                    db.execute(
                        "INSERT INTO character_links VALUES (?,?,?)",
                        (
                            cid,
                            next(iter(candidates)),
                            "same_work_exact_name",
                        ),
                    )
                    count += 1
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        stats = {
            "mapped_works": len(work_links),
            "mapped_characters": count,
            "ambiguous_works": ambiguous,
        }
        print("跨库整合：" + json.dumps(stats, ensure_ascii=False), flush=True)
        return stats


def build_bank(
    catalog: Path,
    root: Path,
    overrides: dict,
    *,
    all_roles: bool = False,
    max_image_score: float = 0.4,
) -> dict:
    previous_characters = {}
    previous_database = root / "questions.sqlite3"
    if previous_database.is_file():
        try:
            with closing(
                sqlite3.connect(f"{previous_database.resolve().as_uri()}?mode=ro", uri=True)
            ) as old:
                previous_characters = {
                    cid: Character(cid, name, tuple(json.loads(aliases)), image)
                    for cid, name, aliases, image in old.execute(
                        "SELECT id,name,aliases,image_path FROM characters"
                    )
                }
        except sqlite3.DatabaseError:
            previous_characters = {}
    staging = root / "questions.next.sqlite3"
    with closing(sqlite3.connect(catalog)) as source, closing(sqlite3.connect(staging)) as target:
        target.executescript("""
            DROP TABLE IF EXISTS appearances;
            DROP TABLE IF EXISTS characters;
            DROP TABLE IF EXISTS works;
            DROP TABLE IF EXISTS work_sources;
            DROP TABLE IF EXISTS character_sources;
        """)
        target.executescript(SCHEMA)
        target.executescript("""
            CREATE TABLE work_sources (id TEXT PRIMARY KEY, bgm_id INTEGER, method TEXT);
            CREATE TABLE character_sources (id TEXT PRIMARY KEY, bgm_id INTEGER);
        """)
        work_names, work_titles = grouped_names(source, "vndb_vn_titles", "title")
        char_names, char_titles = grouped_names(source, "vndb_chars_names", "name")
        for cid, name, latin in source.execute(
            "SELECT id,name,latin FROM vndb_chars_alias WHERE spoil='0'",
        ):
            char_names[cid].extend(x for x in (name, latin) if x)
        bgm_works = {
            row[0]: row[1:]
            for row in source.execute(
                "SELECT id,name,name_cn,summary FROM bgm_subjects",
            )
        }
        bgm_chars = {
            row[0]: row[1:]
            for row in source.execute(
                "SELECT id,name_cn,aliases FROM bgm_characters",
            )
        }
        work_links = {row[0]: row[1:] for row in source.execute("SELECT * FROM work_links")}
        char_links = dict(source.execute("SELECT vndb_id,bgm_id FROM character_links"))
        character_works = defaultdict(set)
        for cid, vid in source.execute("SELECT DISTINCT id,vid FROM vndb_chars_vns"):
            character_works[cid].add(vid)
        works, characters, missing, chinese_works, chinese_characters = 0, 0, 0, 0, 0
        with target:
            for vid, summary in source.execute("SELECT id,description FROM vndb_vn"):
                title = work_titles.get(vid) or next(iter(work_names[vid]), vid)
                bgm_id, method = work_links.get(vid, (None, None))
                if bgm_id in bgm_works:
                    _, chinese, bgm_summary = bgm_works[bgm_id]
                    title = chinese or title
                    summary = bgm_summary or summary
                    chinese_works += bool(bgm_summary)
                override = overrides.get("works", {}).get(vid, {})
                title = override.get("title") or title
                summary = override.get("summary") or summary
                target.execute(
                    "INSERT INTO works VALUES (?,?,?)", (vid, title, plain_summary(summary))
                )
                target.execute("INSERT INTO work_sources VALUES (?,?,?)", (vid, bgm_id, method))
                works += 1
            for cid, image, sexual, violence in source.execute("""
                SELECT c.id,c.image,i.c_sexual_avg,i.c_violence_avg
                FROM vndb_chars c JOIN vndb_images i ON i.id=c.image
            """):
                if max(float(sexual or 0), float(violence or 0)) > max_image_score * 100:
                    continue
                number = int(image.removeprefix("ch"))
                relative = f"images/vndb/ch/{number % 100:02d}/{number}.jpg"
                if not (root / relative).is_file():
                    missing += 1
                    continue
                name = char_titles.get(cid) or cid
                aliases = char_names[cid]
                bgm_id = char_links.get(cid)
                if bgm_id in bgm_chars:
                    chinese, names = bgm_chars[bgm_id]
                    aliases.extend(json.loads(names))
                    name = chinese or name
                    chinese_characters += bool(chinese)
                override = overrides.get("characters", {}).get(cid, {})
                aliases.extend(override.get("aliases", []))
                merged = merge_character_names(
                    Character(cid, name, tuple(aliases), relative),
                    previous_characters.get(cid),
                    work_ids=tuple(character_works[cid]),
                    forced_name=override.get("name"),
                )
                name, aliases = merged.name, merged.aliases
                target.execute(
                    "INSERT INTO characters VALUES (?,?,?,?)",
                    (
                        cid,
                        name,
                        json.dumps(aliases, ensure_ascii=False),
                        relative,
                    ),
                )
                target.execute("INSERT INTO character_sources VALUES (?,?)", (cid, bgm_id))
                characters += 1
            available = {row[0] for row in target.execute("SELECT id FROM characters")}
            target.executemany(
                "INSERT OR IGNORE INTO appearances VALUES (?,?)",
                (
                    (cid, vid)
                    for cid, vid, role, spoil in source.execute(
                        "SELECT id,vid,role,spoil FROM vndb_chars_vns",
                    )
                    if cid in available
                    and spoil == "0"
                    and (all_roles or role in {"main", "primary"})
                ),
            )
            # 有图但没有合适登场关联的角色保留在源目录，不进入出题表。
            target.execute(
                "DELETE FROM character_sources WHERE id NOT IN "
                "(SELECT character_id FROM appearances)"
            )
            target.execute(
                "DELETE FROM characters WHERE id NOT IN (SELECT character_id FROM appearances)"
            )
        stats = {
            "works": works,
            "playable_characters": target.execute("SELECT COUNT(*) FROM characters").fetchone()[0],
            "question_relations": target.execute("SELECT COUNT(*) FROM appearances").fetchone()[0],
            "safe_characters_with_images": characters,
            "missing_safe_images": missing,
            "works_with_bangumi_summary": chinese_works,
            "characters_with_bangumi_chinese_name": sum(
                bool(bgm_chars.get(bgm_id, ("", ""))[0])
                for (bgm_id,) in target.execute("SELECT bgm_id FROM character_sources")
            ),
        }
        if stats["question_relations"] == 0:
            raise ValueError("尚无可用角色图片，保留上一版游戏题库")
        if target.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError("题库角色和作品关联不一致")
        target.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        target.execute("PRAGMA journal_mode=DELETE")
    destination = root / "questions.sqlite3"
    if destination.exists():
        with closing(sqlite3.connect(destination)) as previous:
            previous.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            previous.execute("PRAGMA journal_mode=DELETE")
    staging.replace(destination)
    (root / "bank-stats.json").write_text(
        json.dumps(stats, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print("本地题库已启用：" + json.dumps(stats, ensure_ascii=False), flush=True)
    return stats
