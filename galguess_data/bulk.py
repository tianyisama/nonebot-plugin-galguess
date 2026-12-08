import argparse
import asyncio
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import httpx
from dotenv import load_dotenv

from .api_cache import apply_api_cache
from .catalog import import_catalog
from .download import download_archives
from .merge import build_bank, merge_catalog


def find_rsync(root: Path, explicit: str | None = None) -> str | None:
    if explicit:
        return explicit
    if executable := shutil.which("rsync"):
        return executable
    local = root / "tools/msys/usr/bin/rsync.exe"
    return str(local.resolve()) if local.is_file() else None


async def sync_http_images(root: Path, catalog: Path) -> None:
    with closing(sqlite3.connect(catalog)) as db:
        ids = [
            row[0]
            for row in db.execute(
                "SELECT DISTINCT i.id FROM vndb_images i JOIN vndb_chars c ON c.image=i.id",
            )
        ]
    queue: asyncio.Queue[str] = asyncio.Queue()
    for image in ids:
        queue.put_nowait(image)
    count, failed = 0, []
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:

        async def worker():
            nonlocal count
            while not queue.empty():
                image = queue.get_nowait()
                number = int(image.removeprefix("ch"))
                suffix = f"{number % 100:02d}/{number}.jpg"
                path = root / "images/vndb/ch" / suffix
                if not path.is_file():
                    for attempt in range(4):
                        try:
                            response = await client.get(f"https://t.vndb.org/ch/{suffix}")
                            response.raise_for_status()
                            if not response.content:
                                raise ValueError("图片为空")
                            path.parent.mkdir(parents=True, exist_ok=True)
                            temporary = path.with_suffix(".partial")
                            temporary.write_bytes(response.content)
                            temporary.replace(path)
                            break
                        except (httpx.HTTPError, ValueError):
                            if attempt == 3:
                                failed.append(image)
                            else:
                                await asyncio.sleep(2**attempt)
                count += 1
                if count % 1000 == 0:
                    print(f"角色图片 {count:,}/{len(ids):,}，失败 {len(failed)}", flush=True)

        await asyncio.gather(*(worker() for _ in range(4)))
    (root / "failed-images.json").write_text(json.dumps(failed), encoding="utf-8")
    if failed:
        raise ValueError(f"{len(failed)} 张图片下载失败，重新运行可续传")


async def sync_images(root: Path, catalog: Path, executable: str | None) -> None:
    destination = root / "images/vndb/ch"
    destination.mkdir(parents=True, exist_ok=True)
    if not executable:
        print("使用 HTTPS 同步全部角色图片（已存在的文件直接复用）。", flush=True)
        await sync_http_images(root, catalog)
        return
    # 相对路径避免 Windows 驱动器冒号被 rsync 当作远程主机分隔符。
    process = await asyncio.create_subprocess_exec(
        executable,
        "-rt",
        "--partial",
        "--timeout=120",
        "--contimeout=30",
        "--stats",
        "rsync://dl.vndb.org/vndb-img/ch/",
        "images/vndb/ch/",
        cwd=root,
    )
    if code := await process.wait():
        raise RuntimeError(f"rsync 退出码 {code}；重新运行可增量续传")


async def run(args: argparse.Namespace) -> None:
    load_dotenv(".env")
    root = args.data_dir.resolve()
    if args.skip_download:
        release = root / "sources/vndb-release.json"
        if release.is_file():
            vndb = root / "sources" / json.loads(release.read_text())["name"]
        else:
            vndb = root / "sources/vndb-db-latest.tar.zst"
        bangumi = sorted((root / "sources").glob("dump-*.zip"))[-1]
    else:
        vndb, bangumi = await download_archives(root / "sources")
    overrides = json.loads(args.overrides.read_text(encoding="utf-8-sig")) if args.overrides else {}
    catalog = await asyncio.to_thread(import_catalog, vndb, bangumi, root)
    await asyncio.to_thread(apply_api_cache, catalog, root / "sources/bangumi-api")
    merge_stats = await asyncio.to_thread(merge_catalog, catalog, overrides)
    if args.metadata_only:
        return
    if not args.skip_images:
        await sync_images(root, catalog, find_rsync(root, args.rsync))
    stats = await asyncio.to_thread(
        build_bank,
        catalog,
        root,
        overrides,
        all_roles=args.all_roles,
        max_image_score=args.max_image_score,
    )
    stats.update(merge_stats)
    with closing(sqlite3.connect(catalog)) as db:
        for label, table in (
            ("source_vndb_works", "vndb_vn"),
            ("source_vndb_characters", "vndb_chars"),
            ("source_bangumi_games", "bgm_subjects"),
            ("source_bangumi_characters", "bgm_characters"),
        ):
            stats[label] = db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    count, size = 0, 0
    for image in (root / "images/vndb/ch").rglob("*.jpg"):
        count += 1
        size += image.stat().st_size
    stats.update(vndb_image_files=count, vndb_image_bytes=size)
    (root / "bank-stats.json").write_text(
        json.dumps(stats, indent=2, ensure_ascii=False), encoding="utf-8"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="下载 VNDB/Bangumi 全量归档并构建离线角色题库")
    parser.add_argument("--data-dir", type=Path, default=Path("data/galguess"))
    parser.add_argument("--overrides", type=Path)
    parser.add_argument("--rsync", help="rsync 可执行文件路径；未安装时使用 HTTPS")
    parser.add_argument("--skip-download", action="store_true", help="复用已下载的源数据包")
    parser.add_argument("--skip-images", action="store_true", help="复用已同步的角色图库")
    parser.add_argument("--metadata-only", action="store_true", help="只构建源目录及跨库映射")
    parser.add_argument("--all-roles", action="store_true", help="允许配角和客串角色进入题库")
    parser.add_argument("--max-image-score", type=float, default=0.4)
    args = parser.parse_args()
    if not 0 <= args.max_image_score <= 2:
        parser.error("--max-image-score 应在 0～2 之间")
    try:
        asyncio.run(run(args))
    except (httpx.HTTPError, OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        parser.exit(1, f"全量同步未完成：{exc}\n")


if __name__ == "__main__":
    main()
