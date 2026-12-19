import hashlib
import json
import sqlite3
import tarfile
from collections import defaultdict
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import Lock
from typing import Literal
from uuid import uuid4

import zstandard

from .catalog import copy_value
from .download import sha256_file
from .store import EmptyBank
from .text import normalize_name

Mode = Literal["normal", "niche"]
CACHE_VERSION = 1
PRODUCER_TABLES = ("producers", "releases_producers")


@dataclass(frozen=True)
class Company:
    number: int
    producer_id: str
    name: str
    latin: str | None
    aliases: tuple[str, ...]
    work_ids: tuple[str, ...]
    characters: int
    qualifying_works: int
    qualifying_votes: int

    @property
    def title(self) -> str:
        return self.latin or self.name


class CompanyNotFound(ValueError):
    pass


class AmbiguousCompany(ValueError):
    pass


@dataclass(frozen=True)
class CompanyIndex:
    fingerprint: str
    normal: tuple[Company, ...]
    niche: tuple[Company, ...]

    def group(self, mode: Mode) -> tuple[Company, ...]:
        return self.normal if mode == "normal" else self.niche

    def resolve(self, mode: Mode, text: str) -> Company:
        group = self.group(mode)
        text = text.strip()
        if text.isascii() and text.isdecimal():
            number = int(text)
            if 1 <= number <= len(group):
                return group[number - 1]
            raise CompanyNotFound(f"ID 应为 1–{len(group)}")
        normalized = normalize_name(text)
        matches = [
            company
            for company in group
            if normalized
            and any(
                normalize_name(alias) == normalized
                for alias in (company.name, company.latin or "", *company.aliases)
            )
        ]
        if len(matches) == 1:
            return matches[0]
        if matches:
            choices = "、".join(f"{c.number} {c.title}" for c in matches)
            raise AmbiguousCompany(f"该名称对应多个会社，请使用 ID：{choices}")
        raise CompanyNotFound("该会社不在当前菜单中，请发送图中的 /ID 或 /会社名。")


def atomic_json(path: Path, value: dict) -> None:
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _stamp(path: Path):
    if not path.is_file():
        return None
    stat = path.stat()
    return [stat.st_size, stat.st_mtime_ns]


def data_fingerprint(root: Path) -> str:
    values = {"version": CACHE_VERSION}
    for name in ("catalog.sqlite3", "questions.sqlite3"):
        stamp = _stamp(root / name)
        if stamp is None:
            raise EmptyBank("会社选择需要完整的 catalog.sqlite3 和 questions.sqlite3")
        values[name] = stamp
        wal = _stamp(root / (name + "-wal"))
        if wal and wal[0]:
            values[name + "-wal"] = wal
    values["vndb-release"] = _stamp(root / "sources/vndb-release.json")
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def _read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)


def _table_exists(db: sqlite3.Connection, name: str) -> bool:
    return (
        db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
        is not None
    )


def _producer_sources(root: Path, cache: Path, expected_hash: str | None) -> Path:
    directory = cache / "source"
    directory.mkdir(parents=True, exist_ok=True)
    manifest = directory / "source.json"
    if manifest.is_file():
        try:
            metadata = json.loads(manifest.read_text(encoding="utf-8"))
            if metadata.get("archive_hash") == expected_hash and all(
                (directory / name).is_file()
                for table in PRODUCER_TABLES
                for name in (table, table + ".header")
            ):
                return directory
        except (OSError, ValueError):
            pass
    release = root / "sources/vndb-release.json"
    archive = None
    if release.is_file():
        metadata = json.loads(release.read_text(encoding="utf-8"))
        candidate = (root / "sources" / metadata["name"]).resolve()
        if not candidate.is_relative_to((root / "sources").resolve()):
            raise ValueError("VNDB 归档路径超出数据目录")
        if candidate.is_file():
            archive = candidate
    if archive is None:
        candidates = list((root / "sources").glob("vndb-db-*.tar.zst"))
        if candidates:
            archive = max(candidates, key=lambda path: path.stat().st_mtime_ns)
    if archive is None:
        raise EmptyBank("会社数据缺失，请保留 sources 中的 VNDB 归档，或更新完整目录数据库")
    if expected_hash and sha256_file(archive) != expected_hash:
        matching = [
            path
            for path in (root / "sources").glob("vndb-db-*.tar.zst")
            if path != archive and sha256_file(path) == expected_hash
        ]
        if not matching:
            raise EmptyBank("会社归档与目录数据库版本不一致，请完成本地数据同步后再开局")
        archive = matching[0]
    found = set()
    with archive.open("rb") as raw, zstandard.ZstdDecompressor().stream_reader(raw) as stream:
        with tarfile.open(fileobj=stream, mode="r|") as source:
            for member in source:
                name = member.name.removeprefix("db/")
                if not member.isfile() or not member.name.startswith("db/"):
                    continue
                if name.removesuffix(".header") not in PRODUCER_TABLES:
                    continue
                (directory / name).write_bytes(source.extractfile(member).read())
                found.add(name)
    expected = {name for table in PRODUCER_TABLES for name in (table, table + ".header")}
    if found != expected:
        raise EmptyBank("VNDB 归档不含完整的会社与开发关系表")
    atomic_json(manifest, {"archive_hash": expected_hash, "archive": archive.name})
    return directory


def _tsv(directory: Path, table: str):
    headers = (directory / (table + ".header")).read_text(encoding="utf-8").strip().split("\t")
    with (directory / table).open(encoding="utf-8") as stream:
        for line in stream:
            values = [copy_value(value) for value in line.rstrip("\n").split("\t")]
            if len(values) != len(headers):
                raise ValueError(f"会社数据列数错误：{table}")
            yield dict(zip(headers, values, strict=True))


def build_company_index(root: Path, fingerprint: str, cache: Path) -> CompanyIndex:
    with closing(_read_only(root / "questions.sqlite3")) as bank:
        work_characters = defaultdict(set)
        for character, work in bank.execute("SELECT character_id,work_id FROM appearances"):
            work_characters[work].add(character)
    with closing(_read_only(root / "catalog.sqlite3")) as db:
        works = {
            row[0]: (row[1], row[2], int(row[3] or 0))
            for row in db.execute("SELECT id,olang,devstatus,c_votecount FROM vndb_vn")
        }
        releases = {
            row[0]: (row[1], row[2])
            for row in db.execute("SELECT id,olang,patch FROM vndb_releases")
        }
        release_works = defaultdict(set)
        for release, work in db.execute(
            "SELECT id,vid FROM vndb_releases_vn WHERE rtype='complete'"
        ):
            if work not in work_characters:
                continue
            if works[work][:2] == ("ja", "0") and releases[release] == ("ja", "f"):
                release_works[release].add(work)
        if all(_table_exists(db, "vndb_" + table) for table in PRODUCER_TABLES):
            db.row_factory = sqlite3.Row
            producers = {row["id"]: dict(row) for row in db.execute("SELECT * FROM vndb_producers")}
            relations = [dict(row) for row in db.execute("SELECT * FROM vndb_releases_producers")]
        else:
            row = (
                db.execute("SELECT value FROM metadata WHERE key='archives'").fetchone()
                if _table_exists(db, "metadata")
                else None
            )
            archive_hash = row[0].split(":", 1)[0] if row else None
            source = _producer_sources(root, cache, archive_hash)
            producers = {row["id"]: row for row in _tsv(source, "producers")}
            relations = _tsv(source, "releases_producers")
        company_works = defaultdict(set)
        for row in relations:
            producer = producers[row["pid"]]
            if row["developer"] == "t" and producer["type"] == "co" and producer["lang"] == "ja":
                company_works[row["pid"]].update(release_works[row["id"]])

    def companies(threshold: int, exclude: set[str]) -> tuple[Company, ...]:
        rows = []
        for producer_id, company_titles in company_works.items():
            qualified = [work for work in company_titles if works[work][2] >= threshold]
            if producer_id in exclude or not qualified:
                continue
            producer = producers[producer_id]
            character_ids = set().union(*(work_characters[work] for work in company_titles))
            rows.append(
                Company(
                    0,
                    producer_id,
                    producer["name"],
                    producer["latin"],
                    tuple((producer["alias"] or "").splitlines()),
                    tuple(sorted(company_titles, key=lambda value: int(value[1:]))),
                    len(character_ids),
                    len(qualified),
                    sum(works[work][2] for work in qualified),
                )
            )
        rows.sort(key=lambda row: (-row.qualifying_votes, int(row.producer_id[1:])))
        return tuple(
            Company(**{**asdict(row), "number": number}) for number, row in enumerate(rows, 1)
        )

    normal = companies(1000, set())
    niche = companies(500, {row.producer_id for row in normal})
    return CompanyIndex(fingerprint, normal, niche)


class CompanyCache:
    def __init__(self, root: Path, cache_dir: Path):
        self.root = root.resolve()
        self.directory = cache_dir.resolve() / "companies"
        self.index: CompanyIndex | None = None
        self._lock = Lock()

    def get(self) -> CompanyIndex:
        # 群聊并行开局时，同一目录的首次筛选只构建一次。
        with self._lock:
            return self._get()

    def _get(self) -> CompanyIndex:
        fingerprint = data_fingerprint(self.root)
        if self.index and self.index.fingerprint == fingerprint:
            return self.index
        self.directory.mkdir(parents=True, exist_ok=True)
        cache = self.directory / "companies.json"
        if cache.is_file():
            try:
                data = json.loads(cache.read_text(encoding="utf-8"))
                if data["fingerprint"] == fingerprint:
                    groups = {}
                    for mode in ("normal", "niche"):
                        groups[mode] = tuple(
                            Company(
                                **{
                                    **row,
                                    "aliases": tuple(row["aliases"]),
                                    "work_ids": tuple(row["work_ids"]),
                                }
                            )
                            for row in data[mode]
                        )
                    self.index = CompanyIndex(fingerprint, **groups)
                    return self.index
            except (OSError, ValueError, KeyError, TypeError):
                pass
        for _ in range(2):
            index = build_company_index(self.root, fingerprint, self.directory)
            current = data_fingerprint(self.root)
            if current == fingerprint:
                atomic_json(
                    cache,
                    {
                        "fingerprint": fingerprint,
                        "normal": [asdict(row) for row in index.normal],
                        "niche": [asdict(row) for row in index.niche],
                    },
                )
                self.index = index
                return index
            fingerprint = current
        raise ValueError("本地数据正在更新，请同步完成后重试")
