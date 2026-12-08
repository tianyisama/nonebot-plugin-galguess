import asyncio
import hashlib
import json
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


async def download_file(url: str, path: Path, expected_sha256: str | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if await asyncio.to_thread(path.is_file):
        if not expected_sha256 or await asyncio.to_thread(sha256_file, path) == expected_sha256:
            print(f"复用数据包：{path.name}", flush=True)
            return path
        raise ValueError(f"已有文件 SHA256 不匹配：{path}")
    temporary = path.with_suffix(path.suffix + ".part")
    async with httpx.AsyncClient(
        follow_redirects=True,
        timeout=httpx.Timeout(60, connect=20),
        headers={"User-Agent": "nonebot-plugin-galguess/0.2.0", "Accept-Encoding": "identity"},
    ) as client:
        for attempt in range(6):
            offset = temporary.stat().st_size if temporary.exists() else 0
            try:
                async with client.stream(
                    "GET",
                    url,
                    headers={"Range": f"bytes={offset}-"} if offset else {},
                ) as response:
                    response.raise_for_status()
                    if response.status_code == 206:
                        if not response.headers.get("Content-Range", "").startswith(
                            f"bytes {offset}-"
                        ):
                            raise ValueError("断点续传位置不匹配")
                    else:
                        offset = 0
                    received, reported = offset, offset
                    with temporary.open("ab" if offset else "wb") as output:
                        async for block in response.aiter_raw(1024 * 1024):
                            output.write(block)
                            received += len(block)
                            if received - reported >= 32 * 1024 * 1024:
                                print(
                                    f"{path.name} 已下载 {received / 1024**2:.0f} MiB", flush=True
                                )
                                reported = received
                    length = response.headers.get("Content-Length")
                    if length and received - offset != int(length):
                        raise ValueError(f"数据包长度不完整：{path.name}")
                if expected_sha256:
                    actual = await asyncio.to_thread(sha256_file, temporary)
                    if actual != expected_sha256:
                        raise ValueError(f"数据包 SHA256 不匹配：{path.name}")
                temporary.replace(path)
                print(f"下载完成：{path.name}，{received / 1024**2:.1f} MiB", flush=True)
                return path
            except httpx.HTTPError:
                if attempt == 5:
                    raise
                await asyncio.sleep(min(30, 2**attempt))
    raise RuntimeError("下载重试次数耗尽")


async def download_archives(root: Path) -> tuple[Path, Path]:
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
        response = await client.get(
            "https://raw.githubusercontent.com/bangumi/Archive/master/aux/latest.json",
        )
        response.raise_for_status()
        metadata = response.json()
        vndb_url = "https://dl.vndb.org/dump/vndb-db-latest.tar.zst"
        head = await client.head(vndb_url)
        head.raise_for_status()
        modified = head.headers.get("Last-Modified")
        date = parsedate_to_datetime(modified).date().isoformat() if modified else "latest"
        vndb_release = {
            "url": vndb_url,
            "name": f"vndb-db-{date}.tar.zst",
            "last_modified": modified,
            "size": int(head.headers.get("Content-Length", 0)),
        }
    await asyncio.to_thread(root.mkdir, parents=True, exist_ok=True)
    (root / "bangumi-release.json").write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    vndb_path = root / vndb_release["name"]
    legacy = root / "vndb-db-latest.tar.zst"
    if date != "latest" and legacy.is_file() and not vndb_path.exists():
        if legacy.stat().st_size == vndb_release["size"]:
            legacy.replace(vndb_path)
    vndb, bangumi = await asyncio.gather(
        download_file(vndb_url, vndb_path),
        download_file(
            metadata["browser_download_url"],
            root / metadata["name"],
            metadata.get("digest", "").removeprefix("sha256:") or None,
        ),
    )
    vndb_release["sha256"] = await asyncio.to_thread(sha256_file, vndb)
    (root / "vndb-release.json").write_text(
        json.dumps(vndb_release, indent=2),
        encoding="utf-8",
    )
    return vndb, bangumi


if __name__ == "__main__":
    asyncio.run(download_archives(Path("data/galguess/sources")))
