import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "wiki_names_tool",
    Path(__file__).resolve().parents[1] / "tools/enrich_wiki_names.py",
)
wiki = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wiki)


def test_explicit_bilingual_character_name_ignores_voice_actor():
    html = """<dl><dt>夏莉·沃里克（日語：<span lang="ja">シャーリィ·ウォリック</span>，
        聲：北见六花（日语：北見六花））</dt></dl>"""
    assert list(wiki.bilingual_pairs(html)) == [
        ("夏莉·沃里克", "夏莉·沃里克", "シャーリィ·ウォリック")
    ]


def test_parenthetical_original_name_without_language_label_is_supported():
    html = """<dt>御門瑪利亞（御門 まりや（みかど まりや），聲優：あおいひとみ）</dt>"""
    assert list(wiki.bilingual_pairs(html)) == [("御门玛利亚", "御門瑪利亞", "御門 まりや")]


def test_voice_actor_only_parenthesis_is_not_a_character_translation():
    html = """<dt>夏莉（聲：北见六花（日语：北見六花））</dt>"""
    assert list(wiki.bilingual_pairs(html)) == []
