import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

from nonebot_plugin_galguess.galguess_data.companies import (
    AmbiguousCompany,
    CompanyCache,
    CompanyNotFound,
)
from nonebot_plugin_galguess.galguess_data.models import Character, Work
from nonebot_plugin_galguess.galguess_data.store import EmptyBank, Store


@pytest.fixture
def company_root(tmp_path):
    store = Store(tmp_path)
    store.initialize()
    for number in range(1, 6):
        store.save_work(
            Work(f"v{number}", f"作品{number}", "简介"),
            [
                Character(
                    f"c{number}", f"角色{number}", (f"角色{number}",), f"images/c{number}.png"
                ),
            ],
        )
    with closing(sqlite3.connect(tmp_path / "catalog.sqlite3")) as db:
        db.executescript("""
            CREATE TABLE vndb_vn (id TEXT,olang TEXT,devstatus TEXT,c_votecount TEXT);
            INSERT INTO vndb_vn VALUES ('v1','ja','0','1000'),('v2','ja','0','500'),
                ('v3','ja','0','499'),('v4','ja','0','1700'),('v5','en','0','1000');
            CREATE TABLE vndb_releases (id TEXT,olang TEXT,patch TEXT);
            INSERT INTO vndb_releases VALUES ('r1','ja','f'),('r2','ja','f'),('r3','ja','f'),
                ('r4','ja','f'),('r5','en','f'),('r6','ja','f'),('r7','ja','t');
            CREATE TABLE vndb_releases_vn (id TEXT,vid TEXT,rtype TEXT);
            INSERT INTO vndb_releases_vn VALUES ('r1','v1','complete'),('r2','v2','complete'),
                ('r3','v3','complete'),('r4','v4','complete'),('r5','v5','complete'),
                ('r6','v2','trial'),('r7','v1','complete');
            CREATE TABLE vndb_producers (
                id TEXT,type TEXT,lang TEXT,name TEXT,latin TEXT,alias TEXT);
            INSERT INTO vndb_producers VALUES ('p1','co','ja','会社甲','Studio Alpha','甲社');
            INSERT INTO vndb_producers VALUES ('p2','co','ja','会社乙','Studio Beta','乙社');
            INSERT INTO vndb_producers VALUES ('p3','in','ja','个人作者',NULL,'');
            INSERT INTO vndb_producers VALUES ('p4','co','en','English Studio',NULL,'');
            INSERT INTO vndb_producers VALUES ('p5','co','ja','仅有试玩',NULL,'');
            INSERT INTO vndb_producers VALUES ('p6','co','ja','仅有补丁',NULL,'');
            CREATE TABLE vndb_releases_producers (id TEXT,pid TEXT,developer TEXT,publisher TEXT);
            INSERT INTO vndb_releases_producers VALUES ('r1','p1','t','t'),('r3','p1','t','t'),
                ('r2','p2','t','t'),('r1','p2','f','t'),('r4','p3','t','t'),
                ('r5','p4','t','t'),('r6','p5','t','t'),('r7','p6','t','t');
        """)
    return tmp_path


def test_thresholds_are_inclusive_and_niche_is_company_difference(company_root):
    index = CompanyCache(company_root, company_root / "index-cache").get()
    assert [(c.number, c.producer_id) for c in index.normal] == [(1, "p1")]
    assert [(c.number, c.producer_id) for c in index.niche] == [(1, "p2")]


def test_company_pool_keeps_low_vote_works_and_all_existing_roles(company_root):
    index = CompanyCache(company_root, company_root / "index-cache").get()
    company = index.normal[0]
    assert company.work_ids == ("v1", "v3")
    assert company.characters == 2
    assert company.qualifying_works == 1
    questions = Store(company_root).candidates(work_ids=company.work_ids)
    assert {q.character.id for q in questions} == {"c1", "c3"}
    assert {q.work.id for q in questions} == {"v1", "v3"}


def test_id_scope_and_company_name_aliases(company_root):
    index = CompanyCache(company_root, company_root / "index-cache").get()
    assert index.resolve("normal", "1").producer_id == "p1"
    assert index.resolve("niche", "1").producer_id == "p2"
    assert index.resolve("normal", "ＳＴＵＤＩＯ　ＡＬＰＨＡ").producer_id == "p1"
    assert index.resolve("normal", "甲社").producer_id == "p1"
    with pytest.raises(CompanyNotFound):
        index.resolve("normal", "乙社")
    with pytest.raises(CompanyNotFound):
        index.resolve("normal", "0")


def test_disk_cache_is_reused_across_instances_without_expiry(company_root, monkeypatch):
    cache = CompanyCache(company_root, company_root / "index-cache")
    first = cache.get()
    path = cache.directory / "companies.json"
    stamp = path.stat().st_mtime_ns

    def should_not_rebuild(*args):
        raise AssertionError("未更新的数据不应重建缓存")

    monkeypatch.setattr(
        "nonebot_plugin_galguess.galguess_data.companies.build_company_index", should_not_rebuild
    )
    second = CompanyCache(company_root, company_root / "index-cache").get()
    assert second == first
    assert cache.get() is first
    assert path.stat().st_mtime_ns == stamp


def test_data_update_invalidates_cached_filter_results(company_root):
    cache = CompanyCache(company_root, company_root / "index-cache")
    first = cache.get()
    with closing(sqlite3.connect(company_root / "catalog.sqlite3")) as db, db:
        db.execute("UPDATE vndb_vn SET c_votecount='1001' WHERE id='v2'")
    second = cache.get()
    assert first.fingerprint != second.fingerprint
    assert {c.producer_id for c in second.normal} == {"p1", "p2"}
    assert second.niche == ()


def test_ambiguous_company_alias_requires_id(company_root):
    with closing(sqlite3.connect(company_root / "catalog.sqlite3")) as db, db:
        db.execute("INSERT INTO vndb_producers VALUES ('p7','co','ja','另一个公司',NULL,'甲社')")
        db.execute("INSERT INTO vndb_releases_producers VALUES ('r1','p7','t','t')")
    index = CompanyCache(company_root, company_root / "index-cache").get()
    with pytest.raises(AmbiguousCompany):
        index.resolve("normal", "甲社")


def test_missing_image_bank_is_not_replaced_by_company_cache(company_root):
    store = Store(company_root)
    with pytest.raises(EmptyBank, match="该会社没有可用作品"):
        store.candidates(work_ids=())


def test_concurrent_cache_requests_build_filters_once(company_root, monkeypatch):
    from nonebot_plugin_galguess.galguess_data import companies

    cache = CompanyCache(company_root, company_root / "index-cache")
    original = companies.build_company_index
    started = Barrier(8)
    calls = []

    def slow_build(*args):
        calls.append(1)
        time.sleep(0.05)
        return original(*args)

    def get():
        started.wait(timeout=5)
        return cache.get()

    monkeypatch.setattr(companies, "build_company_index", slow_build)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: get(), range(8)))
    assert len(calls) == 1
    assert all(index is results[0] for index in results)
