"""固定版本的运行资源下载、校验与按需修复。"""

import asyncio
import hashlib
import json
import re
import shutil
import sqlite3
import zipfile
from contextlib import closing
from pathlib import Path, PurePosixPath
from time import monotonic
from uuid import uuid4

import httpx
from nonebot import logger
from PIL import Image

from .companies import CompanyCache, atomic_json
from .download import sha256_file
from .release import DEFAULT_REPOSITORY, DEFAULT_TAG
from .store import EmptyBank

MANIFEST_URL = (
    f"https://github.com/{DEFAULT_REPOSITORY}/releases/download/{DEFAULT_TAG}/manifest.json"
)
DATABASES = {"questions.sqlite3", "catalog.sqlite3"}


class ResourceError(Exception):
    pass


def format_bytes(size: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return f"{size:.1f} {unit}"
        size /= 1024
    raise AssertionError("unreachable")


class DownloadProgress:
    def __init__(self, name: str, total: int, offset: int):
        self.name = name
        self.total = total
        self.offset = offset
        self.started = self.last_logged = monotonic()

    def report(self, written: int, *, force: bool = False, now: float | None = None) -> None:
        now = monotonic() if now is None else now
        if not force and now - self.last_logged < 2:
            return
        self.last_logged = now
        fraction = min(1, written / self.total)
        filled = int(fraction * 20)
        bar = "#" * filled + "-" * (20 - filled)
        elapsed = now - self.started
        speed = max(0, written - self.offset) / elapsed if elapsed > 0 else 0
        logger.info(
            f"猜角色资源下载 {self.name} [{bar}] {fraction:5.1%} | "
            f"{format_bytes(written)} / {format_bytes(self.total)} | "
            f"平均 {format_bytes(speed)}/s"
        )


def safe_path(root: Path, relative: str) -> Path:
    parts = PurePosixPath(relative).parts
    if (
        not parts
        or "\\" in relative
        or ":" in relative
        or PurePosixPath(relative).as_posix() != relative
        or any(p in ("..", ".") for p in parts)
    ):
        raise ResourceError("资源清单包含无效路径")
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()) or PurePosixPath(relative).is_absolute():
        raise ResourceError("资源路径超出数据目录")
    return path


def database_healthy(root: Path, name: str) -> bool:
    path = root / name
    if not path.is_file():
        return False
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                return False
            if name == "questions.sqlite3":
                db.execute("SELECT id,name,aliases,image_path FROM characters LIMIT 1").fetchone()
                db.execute("SELECT id,title,summary FROM works LIMIT 1").fetchone()
                return bool(
                    db.execute(
                        "SELECT 1 FROM appearances a JOIN works w ON w.id=a.work_id "
                        "JOIN characters c ON c.id=a.character_id LIMIT 1"
                    ).fetchone()
                )
            db.execute("SELECT id,olang,devstatus,c_votecount FROM vndb_vn LIMIT 1")
            db.execute("SELECT id,olang,patch FROM vndb_releases LIMIT 1")
            db.execute("SELECT id,vid,rtype FROM vndb_releases_vn LIMIT 1")
            tables = {
                row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if {"vndb_producers", "vndb_releases_producers"} <= tables:
                db.execute("SELECT id,type,lang,name,latin,alias FROM vndb_producers LIMIT 1")
                db.execute("SELECT id,pid,developer FROM vndb_releases_producers LIMIT 1")
                return bool(db.execute("SELECT 1 FROM vndb_producers LIMIT 1").fetchone())
            # 兼容早期完整本地库：会社关系位于已经解包的源文件或原始归档中。
            return (
                (root / "cache/companies/source/producers").is_file()
                and (root / "cache/companies/source/releases_producers").is_file()
            ) or any((root / "sources").glob("vndb-db-*.tar.zst"))
    except (OSError, sqlite3.Error):
        return False


def image_healthy(path: Path) -> bool:
    try:
        with Image.open(path) as image:
            image.load()
        return True
    except (OSError, ValueError, Image.DecompressionBombError):
        return False


def local_health(root: Path) -> bool:
    if not all(database_healthy(root, name) for name in DATABASES):
        return False
    try:
        index = CompanyCache(root).get()
        work_ids = {wid for c in (*index.normal, *index.niche) for wid in c.work_ids}
        if not work_ids:
            return False
        with closing(
            sqlite3.connect(
                f"{(root / 'questions.sqlite3').resolve().as_uri()}?mode=ro",
                uri=True,
            )
        ) as db:
            # 用临时表避免不同 SQLite 构建的变量数量限制。
            db.execute("CREATE TEMP TABLE wanted (id TEXT PRIMARY KEY)")
            db.executemany("INSERT INTO wanted VALUES (?)", ((wid,) for wid in work_ids))
            paths = [
                row[0]
                for row in db.execute(
                    "SELECT DISTINCT image_path FROM characters WHERE id IN "
                    "(SELECT character_id FROM appearances WHERE work_id IN wanted)"
                )
            ]
        cache_path = root / "cache/resource-check.json"
        try:
            checked = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            checked = {}
        current = {}
        healthy = True
        for relative in paths:
            path = safe_path(root, relative)
            if not path.is_file():
                healthy = False
                continue
            stat = path.stat()
            stamp = [stat.st_size, stat.st_mtime_ns]
            if checked.get(relative) == stamp or image_healthy(path):
                current[relative] = stamp
            else:
                healthy = False
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(cache_path, current)
        return healthy
    except (OSError, ValueError, sqlite3.Error, EmptyBank, ResourceError):
        return False


def validate_manifest(value: dict) -> dict:
    if value.get("schema") != 1 or not isinstance(value.get("version"), str):
        raise ResourceError("运行资源清单版本不受支持")
    if not str(value.get("base_url", "")).startswith("https://"):
        raise ResourceError("运行资源需要 HTTPS 下载地址")
    assets = value.get("assets", [])
    names = set()
    for asset in assets:
        name = asset["name"]
        if not re.fullmatch(r"galguess-(?:core|images-[0-9]{3})\.zip", name) or name in names:
            raise ResourceError("资源附件名称无效或重复")
        names.add(name)
        if not 0 < asset["size"] < 2**31 or not re.fullmatch(r"[a-f0-9]{64}", asset["sha256"]):
            raise ResourceError("资源附件大小或摘要无效")
    seen = set()
    for entry in value.get("files", []):
        relative = entry["path"]
        safe_path(Path.cwd(), relative)
        if (
            relative in seen
            or entry["asset"] not in names
            or entry["size"] <= 0
            or not re.fullmatch(r"[a-f0-9]{64}", entry["sha256"])
        ):
            raise ResourceError("资源文件信息无效")
        if not (
            relative in DATABASES | {"company-index.json"}
            or relative.startswith(("images/", "licenses/"))
        ):
            raise ResourceError("资源清单包含非运行文件")
        seen.add(relative)
    if not DATABASES <= seen:
        raise ResourceError("资源清单缺少核心数据库")
    return value


def needs_repair(root: Path, entry: dict, healthy_db: dict[str, bool]) -> bool:
    relative = entry["path"]
    path = safe_path(root, relative)
    if relative in DATABASES:
        # 用户补充的中文名、别名和完整源库可以与 Release 的摘要不同。
        return not healthy_db[relative]
    return (
        not path.is_file()
        or path.stat().st_size != entry["size"]
        or (sha256_file(path) != entry["sha256"])
    )


async def download_asset(
    client: httpx.AsyncClient, base_url: str, asset: dict, directory: Path
) -> Path:
    target = directory / asset["name"]
    if target.is_file() and target.stat().st_size == asset["size"]:
        if await asyncio.to_thread(sha256_file, target) == asset["sha256"]:
            logger.info(f"猜角色复用已校验的下载缓存：{asset['name']}")
            return target
    temporary = target.with_suffix(".zip.part")
    offset = temporary.stat().st_size if temporary.is_file() else 0
    if offset >= asset["size"]:
        temporary.unlink()
        offset = 0
    headers = {"Range": f"bytes={offset}-"} if offset else {}
    async with client.stream(
        "GET", base_url.rstrip("/") + "/" + asset["name"], headers=headers
    ) as response:
        response.raise_for_status()
        if response.status_code == 206:
            expected = f"bytes {offset}-{asset['size'] - 1}/{asset['size']}"
            if response.headers.get("Content-Range") != expected:
                raise ResourceError("资源断点响应与文件范围不一致")
        elif response.status_code == 200:
            offset = 0
        else:
            raise ResourceError("资源服务器返回了意外状态")
        progress = DownloadProgress(asset["name"], asset["size"], offset)
        progress.report(offset, force=True)
        with temporary.open("ab" if offset else "wb") as output:
            written = offset
            async for block in response.aiter_bytes():
                written += len(block)
                if written > asset["size"]:
                    raise ResourceError("下载文件超出清单大小")
                output.write(block)
                if written < asset["size"]:
                    progress.report(written)
        finished = monotonic()
    if temporary.stat().st_size != asset["size"]:
        raise ResourceError("资源下载不完整，下次启动将继续下载")
    if await asyncio.to_thread(sha256_file, temporary) != asset["sha256"]:
        temporary.unlink(missing_ok=True)
        raise ResourceError("资源附件 SHA256 校验失败")
    temporary.replace(target)
    progress.report(written, force=True, now=finished)
    logger.info(f"猜角色资源校验通过：{asset['name']}")
    return target


def install_asset(root: Path, path: Path, entries: list[dict], wanted: set[str]) -> None:
    expected = {entry["path"]: entry for entry in entries}
    with zipfile.ZipFile(path) as archive:
        seen = set()
        for info in archive.infolist():
            relative = info.filename
            safe_path(root, relative)
            entry = expected.get(relative)
            if (
                entry is None
                or relative in seen
                or info.file_size != entry["size"]
                or (info.external_attr >> 16) & 0o170000 == 0o120000
            ):
                raise ResourceError("资源压缩包与清单不一致")
            seen.add(relative)
        if seen != set(expected):
            raise ResourceError("资源压缩包缺少文件")
        for relative in wanted:
            destination = safe_path(root, relative)
            destination.parent.mkdir(parents=True, exist_ok=True)
            temporary = destination.with_name(f".{destination.name}.{uuid4().hex}.tmp")
            try:
                digest = hashlib.sha256()
                with archive.open(relative) as source, temporary.open("wb") as output:
                    while block := source.read(1024 * 1024):
                        digest.update(block)
                        output.write(block)
                if digest.hexdigest() != expected[relative]["sha256"]:
                    raise ResourceError("解包后的资源 SHA256 校验失败")
                if relative in DATABASES:
                    if database_healthy(root, relative):
                        continue
                    if destination.exists():
                        backup = root / "backups/resource-repair" / uuid4().hex
                        backup.mkdir(parents=True)
                        shutil.copy2(destination, backup / relative)
                        for suffix in ("-wal", "-shm"):
                            sidecar = safe_path(root, relative + suffix)
                            if sidecar.exists():
                                shutil.copy2(sidecar, backup / (relative + suffix))
                                sidecar.unlink()
                temporary.replace(destination)
            finally:
                temporary.unlink(missing_ok=True)


class ResourceManager:
    def __init__(self, root: Path, manifest_url: str = MANIFEST_URL):
        self.root = root.resolve()
        self.manifest_url = manifest_url
        self.ready = False
        self.error: str | None = None
        self.task: asyncio.Task | None = None

    def start(self) -> None:
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self.run())

    async def run(self) -> None:
        logger.info("猜角色开始检查本地资源")
        try:
            await self.ensure()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"
            logger.error(f"猜角色资源准备失败：{self.error}")
        else:
            logger.success("猜角色资源已就绪")

    async def ensure(self, *, client: httpx.AsyncClient | None = None) -> None:
        if await asyncio.to_thread(local_health, self.root):
            self.ready = True
            return
        self.root.mkdir(parents=True, exist_ok=True)
        if client is None:
            async with httpx.AsyncClient(
                follow_redirects=True,
                timeout=60,
                headers={"User-Agent": "nonebot-plugin-galguess/0.4"},
            ) as owned:
                await self.ensure(client=owned)
            return
        manifest_path = self.root / "runtime-release.json"
        if manifest_path.is_file():
            manifest = validate_manifest(json.loads(manifest_path.read_text(encoding="utf-8")))
        else:
            response = await client.get(self.manifest_url)
            response.raise_for_status()
            manifest = validate_manifest(response.json())
            # 固定本机已选的数据版本，后续启动只修复这一版。
            atomic_json(manifest_path, manifest)
        healthy_db = {
            name: await asyncio.to_thread(database_healthy, self.root, name) for name in DATABASES
        }
        wanted = await asyncio.to_thread(
            lambda: [
                entry for entry in manifest["files"] if needs_repair(self.root, entry, healthy_db)
            ]
        )
        directory = self.root / "cache/downloads"
        directory.mkdir(parents=True, exist_ok=True)
        needed_assets = {entry["asset"] for entry in wanted}
        assets = [asset for asset in manifest["assets"] if asset["name"] in needed_assets]
        for number, asset in enumerate(assets, 1):
            entries = [entry for entry in manifest["files"] if entry["asset"] == asset["name"]]
            selected = {entry["path"] for entry in wanted if entry["asset"] == asset["name"]}
            logger.info(f"猜角色准备资源包 ({number}/{len(assets)})：{asset['name']}")
            packed = await download_asset(client, manifest["base_url"], asset, directory)
            logger.info(f"猜角色正在安装资源包：{asset['name']}")
            await asyncio.to_thread(install_asset, self.root, packed, entries, selected)
            packed.unlink(missing_ok=True)
        if not await asyncio.to_thread(local_health, self.root):
            raise ResourceError("现有题库仍缺少可用资源，请查看本地数据与 Release 的版本是否对应")
        self.ready, self.error = True, None
