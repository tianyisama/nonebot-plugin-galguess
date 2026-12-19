import hashlib
import json
import sqlite3
import zipfile
from contextlib import closing

import pytest
from PIL import Image

from nonebot_plugin_galguess.galguess_data.catalog import copy_value, load_bangumi, wiki_names
from nonebot_plugin_galguess.galguess_data.download import download_file
from nonebot_plugin_galguess.galguess_data.merge import build_bank, merge_catalog
from nonebot_plugin_galguess.galguess_data.store import Store


def test_copy_format_keeps_unicode_and_literal_escapes():
    assert copy_value(r"\N") is None
    assert copy_value(r"朝武\t芳乃\n第二行\\n") == "朝武\t芳乃\n第二行\\n"
    assert copy_value(r"\101\x42") == "AB"
    assert copy_value("") == ""


def test_bangumi_wiki_aliases_use_values_not_field_labels():
    chinese, aliases = wiki_names(
        "綾地寧々",
        """{{Infobox Crt
|简体中文名= 绫地宁宁
|别名={
[昵称|宁宁]
[罗马字|Ayachi Nene]
[綾地寧寧]
}
|性别= 女
}}""",
    )
    assert chinese == "绫地宁宁"
    assert aliases == ["綾地寧々", "绫地宁宁", "宁宁", "Ayachi Nene", "綾地寧寧"]


def test_archive_only_imports_games_and_their_characters(tmp_path):
    archive = tmp_path / "bgm.zip"
    with zipfile.ZipFile(archive, "w") as package:
        records = {
            "subject.jsonlines": [
                {"id": 1, "type": 4, "name": "ゲーム", "name_cn": "游戏"},
                {"id": 2, "type": 2, "name": "アニメ"},
            ],
            "subject-characters.jsonlines": [
                {"subject_id": 1, "character_id": 10, "type": 1},
                {"subject_id": 2, "character_id": 20, "type": 1},
            ],
            "character.jsonlines": [
                {"id": 10, "name": "游戏角色"},
                {"id": 20, "name": "动画角色"},
            ],
        }
        for name, rows in records.items():
            package.writestr(name, "\n".join(json.dumps(row) for row in rows))
    with closing(sqlite3.connect(tmp_path / "catalog.sqlite3")) as db:
        load_bangumi(db, archive)
        assert db.execute("SELECT id FROM bgm_subjects").fetchall() == [(1,)]
        assert db.execute("SELECT id FROM bgm_characters").fetchall() == [(10,)]
        assert db.execute("SELECT * FROM bgm_relations").fetchall() == [(1, 10, 1)]


@pytest.fixture
def catalog(tmp_path):
    path = tmp_path / "catalog.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE vndb_vn (id TEXT,olang TEXT,alias TEXT,description TEXT);
            INSERT INTO vndb_vn VALUES ('v1','ja','','English description');
            INSERT INTO vndb_vn VALUES ('v2','ja','','Ambiguous description');
            CREATE TABLE vndb_vn_titles (id TEXT,lang TEXT,title TEXT,latin TEXT);
            INSERT INTO vndb_vn_titles VALUES ('v1','ja','サノバウィッチ','Sanoba Witch');
            INSERT INTO vndb_vn_titles VALUES ('v2','ja','同名作品',NULL);
            CREATE TABLE vndb_chars_names (id TEXT,lang TEXT,name TEXT,latin TEXT);
            INSERT INTO vndb_chars_names VALUES ('c1','ja','綾地 寧々','Ayachi Nene');
            CREATE TABLE vndb_chars_alias (id TEXT,name TEXT,latin TEXT,spoil TEXT);
            CREATE TABLE vndb_chars_vns (id TEXT,vid TEXT,role TEXT,spoil TEXT);
            INSERT INTO vndb_chars_vns VALUES ('c1','v1','primary','0');
            CREATE TABLE vndb_extlinks (id TEXT,site TEXT,value TEXT);
            CREATE TABLE vndb_vn_extlinks (id TEXT,link TEXT);
            CREATE TABLE vndb_releases_extlinks (id TEXT,link TEXT);
            CREATE TABLE vndb_releases_vn (id TEXT,vid TEXT);
            CREATE TABLE vndb_chars (id TEXT,image TEXT);
            INSERT INTO vndb_chars VALUES ('c1','ch12');
            CREATE TABLE vndb_images (id TEXT,c_sexual_avg TEXT,c_violence_avg TEXT);
            INSERT INTO vndb_images VALUES ('ch12','0','0');
            CREATE TABLE bgm_subjects (id INTEGER,name TEXT,name_cn TEXT,summary TEXT);
            INSERT INTO bgm_subjects VALUES (1,'サノバウィッチ','魔女的夜宴','中文简介');
            INSERT INTO bgm_subjects VALUES (2,'同名作品','同名甲','简介甲');
            INSERT INTO bgm_subjects VALUES (3,'同名作品','同名乙','简介乙');
            CREATE TABLE bgm_characters (id INTEGER,name_cn TEXT,aliases TEXT);
            INSERT INTO bgm_characters VALUES (10,'绫地宁宁','["綾地寧々","宁宁"]');
            INSERT INTO bgm_characters VALUES (20,'别的宁宁','["綾地寧々"]');
            CREATE TABLE bgm_relations (subject_id INTEGER,character_id INTEGER);
            INSERT INTO bgm_relations VALUES (1,10);
            INSERT INTO bgm_relations VALUES (2,20);
            CREATE TABLE bgm_names (kind TEXT,normalized TEXT,entity_id INTEGER);
        """)
    return path


def test_cross_catalog_character_matching_stays_in_correct_work(catalog):
    stats = merge_catalog(catalog, {})
    assert stats == {"mapped_works": 1, "mapped_characters": 1, "ambiguous_works": 1}
    with closing(sqlite3.connect(catalog)) as db:
        assert db.execute("SELECT vndb_id,bgm_id FROM character_links").fetchall() == [("c1", 10)]
        assert db.execute("SELECT vndb_id FROM unmatched_work_candidates").fetchall() == [("v2",)]


def test_build_bank_uses_local_images_chinese_names_and_provenance(catalog, tmp_path):
    merge_catalog(catalog, {})
    path = tmp_path / "images/vndb/ch/12/12.jpg"
    path.parent.mkdir(parents=True)
    Image.new("RGB", (10, 20), "red").save(path)
    stats = build_bank(catalog, tmp_path, {})
    assert stats["playable_characters"] == 1
    question = Store(tmp_path).candidates()[0]
    assert question.character.name == "绫地宁宁"
    assert "綾地 寧々" in question.character.aliases
    assert "宁宁" in question.character.aliases
    assert question.work.title == "魔女的夜宴"
    assert question.work.summary == "中文简介"
    with closing(sqlite3.connect(tmp_path / "questions.sqlite3")) as db:
        assert db.execute("SELECT bgm_id FROM character_sources").fetchone()[0] == 10


def test_empty_rebuild_keeps_previous_working_database(catalog, tmp_path):
    merge_catalog(catalog, {})
    path = tmp_path / "questions.sqlite3"
    path.write_bytes(b"previous bank")
    with pytest.raises(ValueError, match="保留上一版"):
        build_bank(catalog, tmp_path, {})
    assert path.read_bytes() == b"previous bank"


async def test_cached_archive_must_pass_expected_checksum(tmp_path):
    path = tmp_path / "archive.zip"
    path.write_bytes(b"downloaded archive")
    checksum = hashlib.sha256(path.read_bytes()).hexdigest()
    assert await download_file("https://unused.test/archive", path, checksum) == path
    with pytest.raises(ValueError, match="SHA256"):
        await download_file("https://unused.test/archive", path, "0" * 64)
