"""从完整本地库导出当前会社的运行资源，不修改源库。"""

import argparse
import json
import sqlite3
import zipfile
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory

from .companies import CompanyCache, _tsv, atomic_json
from .download import sha256_file
from .store import SCHEMA

DEFAULT_TAG = "data-2026.12.06"
DEFAULT_REPOSITORY = "tianyisama/nonebot-plugin-galguess"


def select_ids(db: sqlite3.Connection, table: str, ids) -> None:
    db.execute(f"CREATE TEMP TABLE {table} (id TEXT PRIMARY KEY)")
    db.executemany(f"INSERT INTO {table} VALUES (?)", ((value,) for value in ids))


def export_databases(root: Path, target: Path, index, company_cache: Path) -> list[Path]:
    target.mkdir(parents=True, exist_ok=True)
    companies = (*index.normal, *index.niche)
    works = sorted({wid for company in companies for wid in company.work_ids})
    bank = target / "questions.sqlite3"
    catalog = target / "catalog.sqlite3"
    if bank.exists() or catalog.exists():
        raise ValueError("导出临时目录已包含数据库，请换一个空目录")
    with closing(sqlite3.connect(bank)) as db:
        db.executescript(SCHEMA)
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("ATTACH DATABASE ? AS src", (str(root / "questions.sqlite3"),))
        select_ids(db, "selected_works", works)
        with db:
            db.execute("INSERT INTO works SELECT * FROM src.works WHERE id IN selected_works")
            db.execute(
                "INSERT INTO characters SELECT * FROM src.characters WHERE id IN "
                "(SELECT character_id FROM src.appearances WHERE work_id IN selected_works)"
            )
            db.execute(
                "INSERT INTO appearances SELECT * FROM src.appearances "
                "WHERE work_id IN selected_works"
            )
        images = [row[0] for row in db.execute("SELECT DISTINCT image_path FROM characters")]
        if db.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError("导出题库的作品角色关系不完整")
    with closing(sqlite3.connect(catalog)) as db:
        db.execute("ATTACH DATABASE ? AS src", (str(root / "catalog.sqlite3"),))
        select_ids(db, "selected_works", works)
        select_ids(db, "selected_producers", {c.producer_id for c in companies})
        db.execute(
            "CREATE TEMP TABLE selected_releases AS SELECT DISTINCT id FROM src.vndb_releases_vn "
            "WHERE vid IN selected_works"
        )
        predicates = {
            "vndb_vn": "id IN selected_works",
            "vndb_releases": "id IN selected_releases",
            "vndb_releases_vn": "id IN selected_releases AND vid IN selected_works",
            "vndb_producers": "id IN selected_producers",
            "vndb_releases_producers": "id IN selected_releases AND pid IN selected_producers",
        }
        with db:
            for table, predicate in predicates.items():
                # 只保留会社筛选所需的事实数据；完整源库与原始归档不随运行资源发布。
                exists = db.execute(
                    "SELECT 1 FROM src.sqlite_master WHERE type='table' AND name=?", (table,)
                ).fetchone()
                if exists:
                    db.execute(
                        f"CREATE TABLE {table} AS SELECT * FROM src.{table} WHERE {predicate}"
                    )
                else:
                    source = company_cache / "source"
                    original = table.removeprefix("vndb_")
                    columns = (source / (original + ".header")).read_text().strip().split("\t")
                    fields = ",".join(f'"{column}" TEXT' for column in columns)
                    db.execute(f"CREATE TABLE {table} ({fields})")
                    producers = {c.producer_id for c in companies}
                    releases = {row[0] for row in db.execute("SELECT id FROM selected_releases")}
                    rows = (
                        row
                        for row in _tsv(source, original)
                        if (
                            row["id"] in producers
                            if original == "producers"
                            else row["id"] in releases and row["pid"] in producers
                        )
                    )
                    db.executemany(
                        f"INSERT INTO {table} VALUES ({','.join('?' for _ in columns)})",
                        (tuple(row[column] for column in columns) for row in rows),
                    )
                db.execute(f"CREATE INDEX idx_{table}_id ON {table}(id)")
            db.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY,value TEXT)")
            db.execute("INSERT INTO metadata VALUES ('scope','runtime-253')")
    atomic_json(
        target / "company-index.json",
        {mode: [asdict(c) for c in index.group(mode)] for mode in ("normal", "niche")},
    )
    return [root / relative for relative in sorted(images)]


def build_release(
    root: Path,
    output: Path,
    *,
    tag: str = DEFAULT_TAG,
    repository: str = DEFAULT_REPOSITORY,
    shard_bytes: int = 96 * 1024 * 1024,
) -> dict:
    root, output = root.resolve(), output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    staging = output / "runtime"
    # 离线导出不加载机器人，构建时解包的源表也不应留在发布目录。
    with TemporaryDirectory(prefix="galguess-export-") as temp:
        cache = CompanyCache(root, Path(temp) / "source")
        index = cache.get()
        images = export_databases(root, staging, index, cache.directory)
        # 验证精简后的目录仍产生完全相同的会社编号、角色池与评分门槛。
        rebuilt = CompanyCache(staging, Path(temp) / "runtime").get()
    if index.normal != rebuilt.normal or index.niche != rebuilt.niche:
        raise ValueError("精简后的会社与原题库不一致，停止发布")
    licenses = staging / "licenses"
    licenses.mkdir()
    for name in (
        "LICENSE-DBCL.txt",
        "LICENSE-ODBL.txt",
        "LICENSE-CC0.txt",
        "LICENSE-CC-BY-NC-SA.txt",
        "README.txt",
    ):
        candidates = sorted((root / "sources").rglob(name))
        if candidates:
            (licenses / name).write_bytes(candidates[0].read_bytes())
    (licenses / "SOURCES.txt").write_text(
        "VNDB database: https://vndb.org/d14 (ODbL / DbCL)\n"
        "Bangumi Archive: https://github.com/bangumi/Archive\n"
        "Chinese name facts and source links: "
        "nonebot_plugin_galguess/galguess_data/resources/character_names.json\n"
        "Character images belong to their respective creators and publishers.\n"
        "This bundle contains only the selected companies' runtime data.\n",
        encoding="utf-8",
    )
    files, assets = [], []

    def archive(name: str, entries: list[tuple[Path, str]], compression: int) -> None:
        destination = output / name
        with zipfile.ZipFile(destination, "w", compression=compression) as packed:
            for path, relative in entries:
                if not path.resolve().is_relative_to(root) and not path.resolve().is_relative_to(
                    staging
                ):
                    raise ValueError("资源文件超出允许的目录")
                packed.write(path, relative)
                files.append(
                    {
                        "path": relative,
                        "size": path.stat().st_size,
                        "sha256": sha256_file(path),
                        "asset": name,
                    }
                )
        assets.append(
            {"name": name, "size": destination.stat().st_size, "sha256": sha256_file(destination)}
        )
        print(f"{name}: {destination.stat().st_size / 1024**2:.1f} MiB", flush=True)

    core = [
        (staging / name, name)
        for name in ("questions.sqlite3", "catalog.sqlite3", "company-index.json")
    ]
    core.extend((path, path.relative_to(staging).as_posix()) for path in sorted(licenses.iterdir()))
    archive("galguess-core.zip", core, zipfile.ZIP_DEFLATED)
    chunk, size, part = [], 0, 1
    for path in images:
        relative = path.relative_to(root).as_posix()
        if not relative.startswith("images/") or not path.is_file():
            raise ValueError(f"题库图片缺失或路径异常：{relative}")
        if chunk and size + path.stat().st_size > shard_bytes:
            archive(f"galguess-images-{part:03}.zip", chunk, zipfile.ZIP_STORED)
            chunk, size, part = [], 0, part + 1
        chunk.append((path, relative))
        size += path.stat().st_size
    if chunk:
        archive(f"galguess-images-{part:03}.zip", chunk, zipfile.ZIP_STORED)
    manifest = {
        "schema": 1,
        "version": tag,
        "base_url": f"https://github.com/{repository}/releases/download/{tag}/",
        "companies": {"normal": len(index.normal), "niche": len(index.niche)},
        "assets": assets,
        "files": files,
    }
    atomic_json(output / "manifest.json", manifest)
    (output / "SHA256SUMS").write_text(
        "".join(
            f"{sha256_file(path)}  {path.name}\n"
            for path in [output / a["name"] for a in assets] + [output / "manifest.json"]
        ),
        encoding="utf-8",
    )
    print(
        json.dumps(
            {"companies": manifest["companies"], "images": len(images), "assets": len(assets)},
            ensure_ascii=False,
        ),
        flush=True,
    )
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data/galguess"))
    parser.add_argument("--output", type=Path, default=Path("dist/release-data"))
    parser.add_argument("--tag", default=DEFAULT_TAG)
    parser.add_argument("--repository", default=DEFAULT_REPOSITORY)
    args = parser.parse_args()
    build_release(args.data_dir, args.output, tag=args.tag, repository=args.repository)


if __name__ == "__main__":
    main()
