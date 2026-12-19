"""只从已知作品的中日对照角色条目提取名字，不推测音译。"""

import asyncio
import hashlib
import json
import re
import sqlite3
import sys
from collections import defaultdict
from contextlib import closing
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
from opencc import OpenCC

from nonebot_plugin_galguess.galguess_data.catalog import copy_value
from nonebot_plugin_galguess.galguess_data.companies import CompanyCache, atomic_json
from nonebot_plugin_galguess.galguess_data.text import normalize_name

SIMPLIFY = OpenCC("t2s")


class CharacterTerms(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.current = None
        self.skip = 0
        self.terms = []

    def handle_starttag(self, tag, attrs):
        if tag == "dt":
            self.current = []
            self.skip = 0
        if self.current is not None and tag in {"rt", "rp", "sup"}:
            self.skip += 1

    def handle_endtag(self, tag):
        if self.current is not None and tag in {"rt", "rp", "sup"}:
            self.skip = max(0, self.skip - 1)
        if tag == "dt" and self.current is not None:
            self.terms.append("".join(self.current))
            self.current = None

    def handle_data(self, data):
        if self.current is not None and not self.skip:
            self.current.append(data)


def bilingual_pairs(html):
    parser = CharacterTerms()
    parser.feed(html)
    for text in parser.terms:
        match = re.match(
            r"\s*([^（(]+)[（(]\s*(?:日(?:语|語|文)(?:名)?[：:]\s*)?([^（(，,；;）)]+)",
            text,
        )
        if not match:
            continue
        chinese = match[1].strip()
        japanese = match[2].strip()
        if not 2 <= len(chinese) <= 40 or not re.search(r"[\u4e00-\u9fff]", chinese):
            continue
        if re.search(r"[\u3040-\u30ff，。；：\[\]《》]", chinese):
            continue
        if japanese.startswith(("声", "聲", "CV", "配音")):
            continue
        if japanese:
            yield SIMPLIFY.convert(chinese), chinese, japanese


async def build(root: Path, output: Path):
    with TemporaryDirectory(prefix="galguess-wiki-") as temp:
        index = CompanyCache(root, Path(temp)).get()
    active = set().union(*(set(c.work_ids) for c in (*index.normal, *index.niche)))
    with closing(sqlite3.connect(root / "catalog.sqlite3")) as db:
        wanted = {
            vid
            for vid, votes in db.execute("SELECT id,c_votecount FROM vndb_vn")
            if vid in active and int(votes or 0) >= 500
        }
        names = defaultdict(lambda: defaultdict(set))
        cid_names = defaultdict(list)
        for cid, name, latin in db.execute("SELECT id,name,latin FROM vndb_chars_names"):
            cid_names[cid].extend(x for x in (name, latin) if x)
        for cid, vid in db.execute("SELECT DISTINCT id,vid FROM vndb_chars_vns WHERE spoil='0'"):
            if vid in wanted:
                for name in cid_names[cid]:
                    names[vid][normalize_name(name)].add(cid)
    folder = root / "sources/name-localization"
    folder.mkdir(parents=True, exist_ok=True)
    source = root / "sources/vndb"
    keys = (source / "wikidata.header").read_text(encoding="utf-8").strip().split("\t")
    entities = {}
    with (source / "wikidata").open(encoding="utf-8") as stream:
        for line in stream:
            row = dict(
                zip(keys, (copy_value(x) for x in line.rstrip("\n").split("\t")), strict=True)
            )
            works = set(re.findall(r"\bv\d+\b", row.get("vndb") or "")) & wanted
            if works:
                entities["Q" + row["id"]] = sorted(works)
    data = json.loads(await asyncio.to_thread(output.read_text, encoding="utf-8"))
    pages, failures, added = defaultdict(set), [], 0
    async with httpx.AsyncClient(
        timeout=30,
        follow_redirects=True,
        headers={"User-Agent": "nonebot-plugin-galguess/0.3.1 (local character name metadata)"},
    ) as client:
        identifiers = list(entities)
        for offset in range(0, len(identifiers), 50):
            batch = identifiers[offset : offset + 50]
            fingerprint = hashlib.sha256("|".join(batch).encode()).hexdigest()[:16]
            cache = folder / f"entities-{fingerprint}.json"
            if cache.is_file():
                response = json.loads(cache.read_text(encoding="utf-8"))
            else:
                result = await client.get(
                    "https://www.wikidata.org/w/api.php",
                    params={
                        "action": "wbgetentities",
                        "ids": "|".join(batch),
                        "props": "sitelinks",
                        "sitefilter": "zhwiki",
                        "format": "json",
                    },
                )
                result.raise_for_status()
                response = result.json()
                atomic_json(cache, response)
                await asyncio.sleep(0.6)
            for qid, entity in response.get("entities", {}).items():
                title = entity.get("sitelinks", {}).get("zhwiki", {}).get("title")
                if title:
                    pages[title].update(entities.get(qid, ()))
        print(f"已确认 {len(pages)} 个中文作品条目。", flush=True)
        for number, (title, works) in enumerate(pages.items(), 1):
            url = "https://zh.wikipedia.org/wiki/" + quote(title.replace(" ", "_"))
            key = hashlib.sha256(url.encode()).hexdigest()[:20]
            cache = folder / f"page-{key}.html"
            try:
                if cache.is_file():
                    html = cache.read_text(encoding="utf-8")
                else:
                    result = await client.get(url)
                    result.raise_for_status()
                    html = result.text
                    cache.write_text(html, encoding="utf-8")
                    await asyncio.sleep(0.6)
            except httpx.HTTPError as exc:
                failures.append({"title": title, "error": type(exc).__name__})
                continue
            for chinese, original_chinese, japanese in bilingual_pairs(html):
                normalized = normalize_name(japanese)
                matches = set().union(*(names[work].get(normalized, set()) for work in works))
                if len(matches) != 1:
                    continue
                cid = next(iter(matches))
                matched_works = sorted(
                    work for work in works if cid in names[work].get(normalized, set())
                )
                entry = data["characters"].setdefault(
                    cid,
                    {
                        "name": chinese,
                        "aliases": [],
                        "work_ids": [],
                        "original_names": [],
                        "sources": [],
                    },
                )
                entry["aliases"] = list(
                    dict.fromkeys([*entry["aliases"], chinese, original_chinese])
                )
                entry["work_ids"] = sorted(set(entry["work_ids"]) | set(matched_works))
                entry["original_names"] = list(dict.fromkeys([*entry["original_names"], japanese]))
                entry["sources"] = list(dict.fromkeys([*entry["sources"], url]))
                added += 1
            if number % 20 == 0:
                atomic_json(output, data)
                print(
                    f"作品 {number}/{len(pages)}，"
                    f"已收录 {len(data['characters'])} 个中日名字对应。",
                    flush=True,
                )
    atomic_json(output, data)
    report = {
        "pages": len(pages),
        "character_localizations": len(data["characters"]),
        "verified_pairs": added,
        "failed_pages": failures,
    }
    atomic_json(folder / "report.json", report)
    print(json.dumps(report, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    project = Path(__file__).resolve().parents[1]
    asyncio.run(
        build(
            project / "data/galguess",
            project / "nonebot_plugin_galguess/galguess_data/resources/character_names.json",
        )
    )
