from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

from PIL import Image

from nonebot_plugin_galguess.galguess_data.companies import Company, CompanyIndex
from nonebot_plugin_galguess.menu import ensure_menu_images, split_companies


def company(number):
    return Company(number, f"p{number}", f"会社{number}", None, (), ("v1",), 1234, 1, 1000)


def test_two_pages_are_balanced_without_missing_or_repeating_companies():
    for total, expected in ((145, (73, 72)), (108, (54, 54))):
        companies = tuple(company(n) for n in range(1, total + 1))
        first, second = split_companies(companies)
        assert (len(first), len(second)) == expected
        assert first + second == companies


def test_image_files_are_reused_until_data_fingerprint_changes(tmp_path, monkeypatch):
    index = CompanyIndex("dataset-v1", (company(1), company(2)), (company(1),))
    paths = ensure_menu_images(index, tmp_path)
    stamps = {path: path.stat().st_mtime_ns for pair in paths.values() for path in pair}
    for path in stamps:
        with Image.open(path) as image:
            image.load()
            assert image.width == 1200
    original = __import__("nonebot_plugin_galguess.menu", fromlist=["render_page"]).render_page

    def should_not_render(*args):
        raise AssertionError("未更新的数据不应重绘菜单")

    monkeypatch.setattr("nonebot_plugin_galguess.menu.render_page", should_not_render)
    assert ensure_menu_images(index, tmp_path) == paths
    assert all(path.stat().st_mtime_ns == stamp for path, stamp in stamps.items())
    monkeypatch.setattr("nonebot_plugin_galguess.menu.render_page", original)
    ensure_menu_images(replace(index, fingerprint="dataset-v2"), tmp_path)
    assert all(path.stat().st_mtime_ns != stamp for path, stamp in stamps.items())


def test_concurrent_menu_requests_render_single_set_of_four_images(tmp_path, monkeypatch):
    import nonebot_plugin_galguess.menu as menu

    index = CompanyIndex("shared-dataset", (company(1), company(2)), (company(1),))
    original = menu.render_page
    started = Barrier(4)
    calls = []

    def render(*args):
        calls.append(1)
        return original(*args)

    def ensure():
        started.wait(timeout=5)
        return ensure_menu_images(index, tmp_path)

    monkeypatch.setattr(menu, "render_page", render)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: ensure(), range(4)))
    assert len(calls) == 4
    assert all(paths == results[0] for paths in results)
