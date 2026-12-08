import html
import json
import re
import sqlite3
import tarfile
import zipfile
from contextlib import closing
from pathlib import Path

import zstandard

from .download import sha256_file
from .names import collect_infobox_names
from .text import normalize_name

TABLES = {
    "vn",
    "vn_titles",
    "vn_extlinks",
    "vn_relations",
    "chars",
    "chars_names",
    "chars_alias",
    "chars_vns",
    "images",
    "extlinks",
    "releases",
    "releases_vn",
    "releases_extlinks",
    "releases_titles",
    "producers",
    "releases_producers",
}
ESCAPES = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v", "\\": "\\"}


def copy_value(value: str) -> str | None:
    if value == r"\N":
        return None

    def replace(match):
        text = match[1]
        if text[0] in "01234567":
            return chr(int(text, 8))
        if text.startswith("x") and len(text) > 1:
            return chr(int(text[1:], 16))
        return ESCAPES.get(text, text)

    return re.sub(r"\\([0-7]{1,3}|x[0-9a-fA-F]{1,2}|.)", replace, value)


def wiki_names(name: str, infobox: str, name_cn: str = "") -> tuple[str, list[str]]:
    parsed = []
    fields = re.finditer(
        r"^\|([^=\r\n]+)=(.*?)(?=^\|[^\r\n=]+=|^\}\}\s*$|\Z)",
        infobox or "",
        flags=re.M | re.S,
    )
    for field in fields:
        key, value = field[1].strip(), html.unescape(field[2]).strip()
        if key == "别名":
            if value.startswith("{"):
                values = []
                for item in re.findall(r"\[([^\[\]\r\n]+)\]", value):
                    parts = item.split("|", 1)
                    values.append({"k": parts[0] if len(parts) == 2 else "", "v": parts[-1]})
                parsed.append((key, values))
            else:
                parsed.append((key, value))
        else:
            parsed.append((key, value))
    chinese, aliases = collect_infobox_names(name, parsed, name_cn)
    return chinese or "", aliases


def extract_vndb(archive: Path, directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    with archive.open("rb") as raw, zstandard.ZstdDecompressor().stream_reader(raw) as stream:
        with tarfile.open(fileobj=stream, mode="r|") as tar:
            for member in tar:
                name = member.name.removeprefix("db/")
                is_table = member.name.startswith("db/") and name.removesuffix(".header") in TABLES
                is_license = member.name.startswith("LICENSE-") or member.name == "README.txt"
                if not member.isfile() or not (is_table or is_license):
                    continue
                destination = (directory / name).resolve()
                if not destination.is_relative_to(directory.resolve()):
                    raise ValueError("数据包路径超出源文件目录")
                source = tar.extractfile(member)
                with destination.open("wb") as output:
                    while block := source.read(1024 * 1024):
                        output.write(block)


def load_vndb(db: sqlite3.Connection, directory: Path) -> None:
    for table in sorted(TABLES):
        headers = (directory / (table + ".header")).read_text(encoding="utf-8").strip().split("\t")
        if any(not re.fullmatch(r"[a-z][a-z_0-9]*", h) for h in headers):
            raise ValueError(f"VNDB 表头不合法：{table}")
        target = "vndb_" + table
        with db:
            db.execute(f'DROP TABLE IF EXISTS "{target}"')
            columns = ",".join(f'"{column}" TEXT' for column in headers)
            db.execute(f'CREATE TABLE "{target}" ({columns})')
            sql = f'INSERT INTO "{target}" VALUES ({",".join("?" for _ in headers)})'
            count, batch = 0, []
            with (directory / table).open(encoding="utf-8") as stream:
                for line in stream:
                    values = tuple(copy_value(x) for x in line.rstrip("\n").split("\t"))
                    if len(values) != len(headers):
                        raise ValueError(f"VNDB 列数变化：{table}")
                    batch.append(values)
                    count += 1
                    if len(batch) == 5000:
                        db.executemany(sql, batch)
                        batch.clear()
                db.executemany(sql, batch)
            if "id" in headers:
                db.execute(f'CREATE INDEX "idx_{target}_id" ON "{target}" (id)')
            if "vid" in headers:
                db.execute(f'CREATE INDEX "idx_{target}_vid" ON "{target}" (vid)')
        print(f"VNDB {table}: {count:,} 行", flush=True)


def jsonlines(archive: zipfile.ZipFile, name: str):
    with archive.open(name) as stream:
        for line in stream:
            yield json.loads(line)


def load_bangumi(db: sqlite3.Connection, path: Path) -> None:
    db.executescript("""
        DROP TABLE IF EXISTS bgm_subjects;
        DROP TABLE IF EXISTS bgm_characters;
        DROP TABLE IF EXISTS bgm_relations;
        DROP TABLE IF EXISTS bgm_names;
        CREATE TABLE bgm_subjects (
            id INTEGER PRIMARY KEY, name TEXT, name_cn TEXT, aliases TEXT,
            summary TEXT, date TEXT, raw_json TEXT
        );
        CREATE TABLE bgm_characters (
            id INTEGER PRIMARY KEY, name TEXT, name_cn TEXT, aliases TEXT,
            summary TEXT, raw_json TEXT
        );
        CREATE TABLE bgm_relations (subject_id INTEGER, character_id INTEGER, role INTEGER);
        CREATE INDEX bgm_relations_subject ON bgm_relations(subject_id);
        CREATE INDEX bgm_relations_character ON bgm_relations(character_id);
        CREATE TABLE bgm_names (kind TEXT, normalized TEXT, entity_id INTEGER,
            PRIMARY KEY (kind, normalized, entity_id));
    """)
    games, needed = set(), set()
    with zipfile.ZipFile(path) as archive, db:
        for row in jsonlines(archive, "subject.jsonlines"):
            if row["type"] != 4:
                continue
            chinese, aliases = wiki_names(
                row["name"], row.get("infobox", ""), row.get("name_cn", "")
            )
            games.add(row["id"])
            db.execute(
                "INSERT INTO bgm_subjects VALUES (?,?,?,?,?,?,?)",
                (
                    row["id"],
                    row["name"],
                    chinese,
                    json.dumps(aliases, ensure_ascii=False),
                    row.get("summary", ""),
                    row.get("date", ""),
                    json.dumps(row, ensure_ascii=False),
                ),
            )
            db.executemany(
                "INSERT OR IGNORE INTO bgm_names VALUES ('work',?,?)",
                ((normalize_name(alias), row["id"]) for alias in aliases if normalize_name(alias)),
            )
        print(f"Bangumi 游戏作品：{len(games):,}", flush=True)
        for row in jsonlines(archive, "subject-characters.jsonlines"):
            if row["subject_id"] in games:
                needed.add(row["character_id"])
                db.execute(
                    "INSERT INTO bgm_relations VALUES (?,?,?)",
                    (
                        row["subject_id"],
                        row["character_id"],
                        row["type"],
                    ),
                )
        count = 0
        for row in jsonlines(archive, "character.jsonlines"):
            if row["id"] not in needed:
                continue
            chinese, aliases = wiki_names(row["name"], row.get("infobox", ""))
            db.execute(
                "INSERT INTO bgm_characters VALUES (?,?,?,?,?,?)",
                (
                    row["id"],
                    row["name"],
                    chinese,
                    json.dumps(aliases, ensure_ascii=False),
                    row.get("summary", ""),
                    json.dumps(row, ensure_ascii=False),
                ),
            )
            db.executemany(
                "INSERT OR IGNORE INTO bgm_names VALUES ('character',?,?)",
                ((normalize_name(alias), row["id"]) for alias in aliases if normalize_name(alias)),
            )
            count += 1
        print(f"Bangumi 游戏关联角色：{count:,}", flush=True)


def import_catalog(vndb: Path, bangumi: Path, root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    target = root / "catalog.sqlite3"
    fingerprint = sha256_file(vndb) + ":" + sha256_file(bangumi) + ":catalog-v3"
    with closing(sqlite3.connect(target)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA cache_size=-65536")
        db.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT)")
        row = db.execute("SELECT value FROM metadata WHERE key='archives'").fetchone()
        if row and row[0] == fingerprint:
            print("本地源目录与归档校验一致，复用已导入资料。", flush=True)
            return target
        directory = root / "sources/vndb"
        extract_vndb(vndb, directory)
        load_vndb(db, directory)
        load_bangumi(db, bangumi)
        with db:
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('archives',?)", (fingerprint,))
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return target
