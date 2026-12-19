import argparse
import asyncio
import hashlib
import json
import re
import sqlite3
import sys
import time
from contextlib import closing
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
from nonebot.config import BaseSettings
from PIL import Image
from pydantic import SecretStr

from .models import Character, Work
from .names import api_character_names
from .store import Store
from .text import normalize_name, plain_summary

VN_FIELDS = "title,alttitle,titles{lang,title,main},description,extlinks{url,name,id}"
CHAR_FIELDS = "name,original,aliases,image{id,url,sexual,violence},vns{id,role,spoiler}"
USER_AGENT = "nonebot-plugin-galguess/0.5.0 (local VNDB question bank)"


class SyncSettings(BaseSettings, extra="ignore"):
    bangumi_token: SecretStr | None = None


class Api:
    def __init__(
        self,
        client: httpx.AsyncClient,
        delay: float,
        cache_dir: Path | None = None,
        *,
        bangumi_token: SecretStr | None = None,
    ):
        self.client = client
        self.delay = delay
        self.next_request = 0.0
        self.cache_dir = cache_dir
        self.bangumi_token = bangumi_token

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        for attempt in range(4):
            loop = asyncio.get_running_loop()
            await asyncio.sleep(max(0, self.next_request - loop.time()))
            self.next_request = loop.time() + self.delay
            try:
                response = await self.client.request(method, url, **kwargs)
            except httpx.TransportError:
                if attempt == 3:
                    raise
                await asyncio.sleep(2**attempt)
                continue
            if response.status_code not in {429, 500, 502, 503, 504} or attempt == 3:
                response.raise_for_status()
                return response
            retry_after = response.headers.get("Retry-After", "")
            pause = float(retry_after) if retry_after.isdigit() else 5 * 2**attempt
            await asyncio.sleep(min(60, pause))
        raise RuntimeError("请求重试次数耗尽")

    async def query(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        response = await self.request("POST", f"https://api.vndb.org/kana/{endpoint}", json=payload)
        return response.json()

    async def bangumi(self, endpoint: str) -> Any:
        cache = None
        if self.cache_dir and re.fullmatch(
            r"(?:subjects|characters)/\d+(?:/characters)?", endpoint
        ):
            cache = self.cache_dir / (endpoint + ".json")
            if cache.is_file() and time.time() - cache.stat().st_mtime < 86400:
                return json.loads(cache.read_text(encoding="utf-8"))
        headers = {}
        if self.bangumi_token:
            headers["Authorization"] = f"Bearer {self.bangumi_token.get_secret_value()}"
        response = await self.request("GET", f"https://api.bgm.tv/v0/{endpoint}", headers=headers)
        data = response.json()
        if cache:
            cache.parent.mkdir(parents=True, exist_ok=True)
            temporary = cache.with_suffix(".tmp")
            temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            temporary.replace(cache)
        return data


def work_title(vn: dict[str, Any]) -> str:
    titles = vn.get("titles", [])
    for lang in ("zh-Hans", "zh-Hant", "ja"):
        for title in titles:
            if title["lang"] == lang:
                return title["title"]
    return vn.get("alttitle") or vn["title"]


def bangumi_subject_id(vn: dict[str, Any], override: dict[str, Any]) -> int | None:
    if override.get("bangumi_id"):
        return int(override["bangumi_id"])
    for link in vn.get("extlinks", []):
        match = re.search(r"https?://(?:bgm\.tv|bangumi\.tv|chii\.in)/subject/(\d+)", link["url"])
        if match:
            return int(match[1])
    return None


def infobox_aliases(character: dict[str, Any]) -> tuple[str | None, list[str]]:
    return api_character_names(character)


async def download_image(api: Api, store: Store, char: dict[str, Any]) -> str:
    url = char["image"]["url"]
    digest = hashlib.sha256(url.encode()).hexdigest()[:16]
    relative = f"images/{char['id']}-{digest}.img"
    destination = store.root / relative
    if destination.is_file():
        try:
            with Image.open(destination) as image:
                image.verify()
            return relative
        except (OSError, ValueError):
            pass
    response = await api.request("GET", url)
    with Image.open(BytesIO(response.content)) as image:
        image.verify()
    temporary = destination.with_suffix(".tmp")
    temporary.write_bytes(response.content)
    temporary.replace(destination)
    return relative


async def sync_work(
    api: Api,
    store: Store,
    vn: dict[str, Any],
    overrides: dict[str, Any],
    *,
    use_bangumi: bool,
    all_roles: bool,
    max_image_score: float,
) -> int:
    work_override = overrides.get("works", {}).get(vn["id"], {})
    title, summary = work_title(vn), plain_summary(vn.get("description"))
    bgm_characters: list[dict[str, Any]] = []
    subject_id = bangumi_subject_id(vn, work_override)
    catalog = store.root / "catalog.sqlite3"
    if use_bangumi and not subject_id and catalog.is_file():
        with closing(sqlite3.connect(f"{catalog.as_uri()}?mode=ro", uri=True)) as db:
            row = db.execute(
                "SELECT bgm_id FROM work_links WHERE vndb_id=?", (vn["id"],)
            ).fetchone()
            if row:
                subject_id = row[0]
    if use_bangumi and not subject_id:
        print("  未配置 Bangumi 作品映射，使用 VNDB 资料。", flush=True)
    if use_bangumi and subject_id:
        try:
            subject = await api.bangumi(f"subjects/{subject_id}")
            if subject["type"] != 4:
                raise ValueError(f"Bangumi {subject_id} 不是游戏条目")
            title = subject.get("name_cn") or title
            summary = plain_summary(subject.get("summary")) or summary
            bgm_characters = await api.bangumi(f"subjects/{subject_id}/characters")
        except (httpx.HTTPError, ValueError) as exc:
            print(f"  中文补全跳过，保留 VNDB 资料：{exc}", flush=True)
    title = work_override.get("title") or title
    summary = work_override.get("summary") or summary

    characters = []
    page = 1
    while True:
        data = await api.query(
            "character",
            {
                "filters": ["vn", "=", ["id", "=", vn["id"]]],
                "fields": CHAR_FIELDS,
                "results": 100,
                "page": page,
                "sort": "id",
            },
        )
        for char in data["results"]:
            if not any(
                v["id"] == vn["id"]
                and v["spoiler"] == 0
                and (all_roles or v["role"] in {"main", "primary"})
                for v in char["vns"]
            ):
                continue
            image = char.get("image")
            if not image or any(
                image.get(key, 2) > max_image_score for key in ("sexual", "violence")
            ):
                continue
            override = overrides.get("characters", {}).get(char["id"], {})
            aliases = [char["name"], char.get("original") or "", *char.get("aliases", [])]
            name = char.get("original") or char["name"]
            normalized = {normalize_name(x) for x in aliases if x}
            matches = [
                c
                for c in bgm_characters
                if (override.get("bangumi_id") and c["id"] == int(override["bangumi_id"]))
                or (not override.get("bangumi_id") and normalize_name(c["name"]) in normalized)
            ]
            # 只在同一已映射游戏内，且唯一精确匹配时合并角色。
            if len(matches) == 1:
                try:
                    details = await api.bangumi(f"characters/{matches[0]['id']}")
                    name_cn, extra_aliases = infobox_aliases(details)
                    aliases.extend(extra_aliases)
                    name = name_cn or name
                except (httpx.HTTPError, ValueError) as exc:
                    print(f"  {char['id']} 中文别名补全跳过：{exc}", flush=True)
            aliases.extend(override.get("aliases", []))
            name = override.get("name") or name
            aliases.append(name)
            relative = await download_image(api, store, char)
            characters.append(
                Character(
                    char["id"],
                    name,
                    tuple(dict.fromkeys(x for x in aliases if x)),
                    relative,
                )
            )
        if not data["more"]:
            break
        page += 1
    forced_names = {
        cid: values["name"]
        for cid, values in overrides.get("characters", {}).items()
        if values.get("name")
    }
    store.save_work(Work(vn["id"], title, summary), characters, forced_names=forced_names)
    print(f"{vn['id']} {title}：已同步 {len(characters)} 个角色", flush=True)
    return len(characters)


async def collect_works(api: Api, vn_ids: list[str] | None, top: int) -> list[dict[str, Any]]:
    if vn_ids:
        works = []
        for offset in range(0, len(vn_ids), 100):
            batch = vn_ids[offset : offset + 100]
            filters = (
                ["id", "=", batch[0]]
                if len(batch) == 1
                else [
                    "or",
                    *(["id", "=", vid] for vid in batch),
                ]
            )
            data = await api.query("vn", {"filters": filters, "fields": VN_FIELDS, "results": 100})
            works.extend(data["results"])
        found = {v["id"] for v in works}
        if missing := set(vn_ids) - found:
            raise ValueError("VNDB 中找不到作品：" + ", ".join(sorted(missing)))
        return works
    works = []
    page = 1
    while len(works) < top:
        data = await api.query(
            "vn",
            {
                "filters": [
                    "and",
                    ["olang", "=", "ja"],
                    ["devstatus", "=", 0],
                    ["has_description", "=", 1],
                ],
                "fields": VN_FIELDS,
                "results": 100,
                "page": page,
                "sort": "votecount",
                "reverse": True,
            },
        )
        works.extend(data["results"])
        if not data["more"]:
            break
        page += 1
    return works[:top]


async def run(args: argparse.Namespace) -> int:
    token = SyncSettings().bangumi_token if args.bangumi else None
    store = Store(args.data_dir)
    store.initialize()
    overrides = json.loads(args.overrides.read_text(encoding="utf-8-sig")) if args.overrides else {}
    async with httpx.AsyncClient(
        timeout=30,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT},
    ) as client:
        api = Api(client, args.delay, store.root / "sources/bangumi-api", bangumi_token=token)
        works = await collect_works(api, args.vn, args.top or 20)
        total, failures = 0, 0
        for vn in works:
            print(f"正在同步 {vn['id']} {vn['title']}…", flush=True)
            try:
                total += await sync_work(
                    api,
                    store,
                    vn,
                    overrides,
                    use_bangumi=args.bangumi,
                    all_roles=args.all_roles,
                    max_image_score=args.max_image_score,
                )
            except (httpx.HTTPError, OSError, ValueError) as exc:
                failures += 1
                print(f"{vn['id']} 同步失败，保留该作品旧数据：{exc}", file=sys.stderr, flush=True)
        print(f"同步结束：{total} 条角色关联，{failures} 部作品失败。题库：{store.database}")
        return 1 if failures or total == 0 else 0


def main() -> None:
    parser = argparse.ArgumentParser(description="从 VNDB 同步本地猜角色题库")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--vn", nargs="+", help="作品 ID，如 v19073 v16044 v22230")
    group.add_argument("--top", type=int, help="按投票人数选取日语作品，默认 20 部")
    parser.add_argument("--data-dir", type=Path, default=Path("data/galguess"))
    parser.add_argument("--bangumi", action="store_true", help="按明确作品映射补全中文资料")
    parser.add_argument("--overrides", type=Path, help="自定义中文名、别名和 Bangumi 映射 JSON")
    parser.add_argument("--all-roles", action="store_true", help="包含配角；默认只选主角和主要角色")
    parser.add_argument("--max-image-score", type=float, default=0.4, help="图片分级上限，默认 0.4")
    parser.add_argument("--delay", type=float, default=1.6, help="相邻请求最小间隔秒数，默认 1.6")
    args = parser.parse_args()
    if args.vn and any(not re.fullmatch(r"v[1-9]\d*", v) for v in args.vn):
        parser.error("--vn 需要 v19073 这样的 VNDB 作品 ID")
    if args.top is not None and not 1 <= args.top <= 1000:
        parser.error("--top 应在 1～1000 之间")
    if args.delay < 0 or not 0 <= args.max_image_score <= 2:
        parser.error("--delay 应大于等于 0；--max-image-score 应在 0～2 之间")
    try:
        result = asyncio.run(run(args))
    except (httpx.HTTPError, OSError, ValueError) as exc:
        parser.exit(1, f"同步失败：{exc}\n")
    raise SystemExit(result)


if __name__ == "__main__":
    main()
