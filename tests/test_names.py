import asyncio
import json
import sqlite3
from contextlib import closing

import pytest

from nonebot_plugin_galguess.galguess_data.api_cache import apply_api_cache
from nonebot_plugin_galguess.galguess_data.catalog import wiki_names
from nonebot_plugin_galguess.galguess_data.models import Character, Work
from nonebot_plugin_galguess.galguess_data.names import api_character_names, merge_character_names
from nonebot_plugin_galguess.galguess_data.repair_names import repair
from nonebot_plugin_galguess.galguess_data.store import Store
from nonebot_plugin_galguess.game import Guess, play_round


def shirley():
    return Character(
        "c12410",
        "シャーリィ・ウォリック",
        ("シャーリィ・ウォリック", "Shirley Warwick"),
        "images/shirley.jpg",
    )


def test_verified_chinese_name_applies_only_to_same_character_and_work():
    result = merge_character_names(shirley(), work_ids=("v12167",))
    assert result.name == "夏莉·沃里克"
    assert "夏莉" in result.aliases and "雪莉·沃里克" in result.aliases
    assert "シャーリィ・ウォリック" in result.aliases
    assert "Shirley Warwick" in result.aliases
    wrong_work = merge_character_names(shirley(), work_ids=("v999999",))
    assert wrong_work.name == shirley().name and "夏莉" not in wrong_work.aliases
    wrong_person = merge_character_names(
        Character("c83970", "シャーリー・フェネット", ("Shirley Fenette",), "a.jpg"),
        work_ids=("v12167",),
    )
    assert "夏莉·沃里克" not in wrong_person.aliases


def test_localization_does_not_trust_an_id_with_unrelated_original_name():
    wrong = Character("c12410", "另一个人", ("Other Person",), "a.jpg")
    assert merge_character_names(wrong, work_ids=("v12167",)).name == "另一个人"


def test_verified_chinese_form_is_preferred_over_japanese_kanji(monkeypatch):
    monkeypatch.setattr(
        "nonebot_plugin_galguess.galguess_data.names.localizations",
        lambda: {
            "c2": {
                "name": "樱咲",
                "aliases": ["樱咲"],
                "original_names": ["桜咲"],
                "work_ids": ["v2"],
            }
        },
    )
    result = merge_character_names(Character("c2", "桜咲", ("桜咲",), "a.jpg"), work_ids=("v2",))
    assert result.name == "樱咲" and "桜咲" in result.aliases


def test_existing_custom_chinese_name_is_preserved_with_verified_aliases(monkeypatch):
    monkeypatch.setattr(
        "nonebot_plugin_galguess.galguess_data.names.localizations",
        lambda: {
            "c2": {
                "name": "樱咲",
                "aliases": ["樱咲"],
                "original_names": ["桜咲"],
                "work_ids": ["v2"],
            }
        },
    )
    result = merge_character_names(Character("c2", "樱酱", ("桜咲",), "a.jpg"), work_ids=("v2",))
    assert result.name == "樱酱" and "樱咲" in result.aliases


@pytest.mark.parametrize(
    "answer", ["夏莉", "夏莉沃里克", "雪莉", "雪莉·沃里克", "Shirley", "シャーリィ"]
)
async def test_shirley_chinese_japanese_and_english_answers_are_all_accepted(tmp_path, answer):
    store = Store(tmp_path)
    store.initialize()
    store.save_work(Work("v12167", "天色幻想岛", "简介"), [shirley()])
    question = store.candidates()[0]
    queue = asyncio.Queue()
    queue.put_nowait(Guess(2, answer))

    async def hint(count):
        raise AssertionError("同一个角色的已知译名不应判错")

    result = await play_round(question, queue, hint, deadline=asyncio.get_running_loop().time() + 1)
    assert result.reason == "correct"


def test_runtime_overlay_repairs_previously_downloaded_database(tmp_path):
    store = Store(tmp_path)
    store.initialize()
    store.save_work(Work("v12167", "天色幻想岛", "简介"), [shirley()])
    with closing(sqlite3.connect(store.database)) as db, db:
        db.execute(
            "UPDATE characters SET name=?,aliases=? WHERE id='c12410'",
            (
                shirley().name,
                json.dumps(shirley().aliases),
            ),
        )
    question = store.candidates()[0]
    assert question.character.name == "夏莉·沃里克"
    assert "夏莉" in question.character.aliases


def test_wiki_and_api_infobox_use_same_chinese_priority_and_all_aliases():
    box = """{{Infobox Crt
|别名={
[第二中文名|夏莉]
[英文名|Shirley Warwick]
}
|繁体中文名= 夏莉·沃里克
|简体中文名= 夏莉·沃里克
}}"""
    chinese, aliases = wiki_names(shirley().name, box)
    api_chinese, api_aliases = api_character_names(
        {
            "name": shirley().name,
            "infobox": [
                {
                    "key": "别名",
                    "value": [
                        {"k": "第二中文名", "v": "夏莉"},
                        {"k": "英文名", "v": "Shirley Warwick"},
                    ],
                },
                {"key": "繁体中文名", "value": "夏莉·沃里克"},
                {"key": "简体中文名", "value": "夏莉·沃里克"},
            ],
        }
    )
    assert chinese == api_chinese == "夏莉·沃里克"
    assert set(aliases) == set(api_aliases)
    assert "夏莉" in aliases and "Shirley Warwick" in aliases


def test_secondary_chinese_name_is_used_when_primary_field_is_blank():
    chinese, aliases = api_character_names(
        {
            "name": "シャーリィ・ウォリック",
            "infobox": [
                {"key": "简体中文名", "value": ""},
                {"key": "别名", "value": [{"k": "第二中文名", "v": "夏莉"}]},
            ],
        }
    )
    assert chinese == "夏莉" and "夏莉" in aliases


def test_japanese_style_separator_does_not_make_chinese_name_a_kana_name():
    chinese, aliases = api_character_names(
        {
            "name": "シャーリィ・ウォリック",
            "infobox": [{"key": "简体中文名", "value": "夏莉・沃里克"}],
        }
    )
    assert chinese == "夏莉・沃里克" and chinese in aliases


def test_incremental_sync_does_not_erase_existing_chinese_name_or_nickname(tmp_path):
    store = Store(tmp_path)
    store.initialize()
    work = Work("v1", "作品", "简介")
    store.save_work(work, [Character("c1", "爱丽丝", ("爱丽丝", "小爱"), "image.jpg")])
    store.save_work(work, [Character("c1", "アリス", ("Alice",), "image.jpg")])
    result = store.candidates()[0].character
    assert result.name == "爱丽丝"
    assert {"小爱", "アリス", "Alice"}.issubset(result.aliases)
    store.save_work(
        work,
        [Character("c1", "アリス", ("Alice",), "image.jpg")],
        forced_names={"c1": "自定义称呼"},
    )
    assert store.candidates()[0].character.name == "自定义称呼"


def test_empty_api_chinese_field_keeps_old_localized_metadata(tmp_path):
    database = tmp_path / "catalog.sqlite3"
    with closing(sqlite3.connect(database)) as db:
        db.executescript("""
            CREATE TABLE bgm_characters (id INTEGER PRIMARY KEY,name TEXT,name_cn TEXT,
                aliases TEXT,summary TEXT,raw_json TEXT);
            INSERT INTO bgm_characters VALUES
                (1,'アリス','爱丽丝','["アリス","爱丽丝","小爱"]','','{}');
            CREATE TABLE bgm_subjects (id INTEGER PRIMARY KEY,name TEXT,name_cn TEXT,
                aliases TEXT,summary TEXT,date TEXT,raw_json TEXT);
            CREATE TABLE bgm_names (kind TEXT,normalized TEXT,entity_id INTEGER,
                PRIMARY KEY (kind,normalized,entity_id));
            CREATE TABLE bgm_relations (subject_id INTEGER,character_id INTEGER,role INTEGER);
        """)
    cache = tmp_path / "api"
    (cache / "characters").mkdir(parents=True)
    (cache / "characters/1.json").write_text(
        json.dumps({"id": 1, "name": "アリス", "infobox": []}), encoding="utf-8"
    )
    apply_api_cache(database, cache)
    with closing(sqlite3.connect(database)) as db:
        chinese, aliases = db.execute(
            "SELECT name_cn,aliases FROM bgm_characters WHERE id=1"
        ).fetchone()
    assert chinese == "爱丽丝" and "小爱" in json.loads(aliases)


def test_english_text_in_secondary_chinese_field_does_not_replace_display_name():
    chinese, aliases = api_character_names(
        {
            "name": "ロイ",
            "infobox": [{"key": "别名", "value": [{"k": "第二中文名", "v": "Roy"}]}],
        }
    )
    assert chinese is None and "Roy" in aliases


def test_offline_repair_is_idempotent_and_keeps_pool_and_original_names(tmp_path):
    store = Store(tmp_path)
    store.initialize()
    store.save_work(Work("v12167", "天色幻想岛", "简介"), [shirley()])
    with closing(sqlite3.connect(store.database)) as db, db:
        db.execute(
            "UPDATE characters SET name=?,aliases=?",
            (shirley().name, json.dumps(shirley().aliases)),
        )
    raw = json.dumps({"id": 19285, "name": shirley().name, "infobox": []})
    with closing(sqlite3.connect(tmp_path / "catalog.sqlite3")) as db:
        db.executescript("""
            CREATE TABLE bgm_characters (id INTEGER PRIMARY KEY,name TEXT,name_cn TEXT,
                aliases TEXT,summary TEXT,raw_json TEXT);
            CREATE TABLE bgm_names (kind TEXT,normalized TEXT,entity_id INTEGER,
                PRIMARY KEY (kind,normalized,entity_id));
            CREATE TABLE vndb_chars_names (id TEXT,lang TEXT,name TEXT,latin TEXT);
            INSERT INTO vndb_chars_names VALUES
                ('c12410','ja','シャーリィ・ウォリック','Shirley Warwick');
            CREATE TABLE vndb_chars_alias (id TEXT,name TEXT,latin TEXT,spoil TEXT);
            CREATE TABLE character_links (vndb_id TEXT,bgm_id INTEGER);
            INSERT INTO character_links VALUES ('c12410',19285);
            CREATE TABLE vndb_chars_vns (id TEXT,vid TEXT);
            INSERT INTO vndb_chars_vns VALUES ('c12410','v12167');
        """)
        with db:
            db.execute(
                "INSERT INTO bgm_characters VALUES (?,?,?,?,?,?)",
                (
                    19285,
                    shirley().name,
                    "",
                    json.dumps([shirley().name]),
                    "",
                    raw,
                ),
            )
    first = repair(tmp_path, backup=False)
    assert first["characters_updated"] == 1 and first["pool_counts_unchanged"]
    with closing(sqlite3.connect(store.database)) as db:
        name, aliases = db.execute(
            "SELECT name,aliases FROM characters WHERE id='c12410'"
        ).fetchone()
    assert name == "夏莉·沃里克"
    assert {"Shirley Warwick", "シャーリィ・ウォリック", "夏莉"}.issubset(json.loads(aliases))
    second = repair(tmp_path, backup=False)
    assert second["characters_updated"] == 0 and second["bgm_name_rows_updated"] == 0
