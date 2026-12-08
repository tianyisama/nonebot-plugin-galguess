import asyncio
import hashlib
import json
import sqlite3
import zipfile
from contextlib import closing

import httpx
import pytest
from nonebot.message import handle_event
from test_plugin import arena as arena  # noqa: F401
from test_plugin import event

import nonebot_plugin_galguess as plugin
from galguess_data.companies import CompanyCache
from galguess_data.models import Character, Work
from galguess_data.release import build_release
from galguess_data.resources import (
    ResourceError,
    ResourceManager,
    download_asset,
    install_asset,
    local_health,
    validate_manifest,
)
from galguess_data.store import Store


@pytest.fixture
def release(arena, tmp_path):
    root = plugin.config.galguess_data_dir
    output = tmp_path / "release"
    manifest = build_release(root, output, tag="data-test", repository="test/repo", shard_bytes=100)
    requests = []

    def server(request):
        requests.append(request)
        name = request.url.path.rsplit("/", 1)[-1]
        if name == "manifest.json":
            return httpx.Response(200, json=manifest)
        path = output / name
        assert path.is_file()
        content = path.read_bytes()
        if range_ := request.headers.get("Range"):
            start = int(range_[6:-1])
            return httpx.Response(
                206,
                content=content[start:],
                headers={
                    "Content-Range": f"bytes {start}-{len(content) - 1}/{len(content)}",
                },
            )
        return httpx.Response(200, content=content)

    return root, output, manifest, requests, httpx.MockTransport(server)


async def test_fresh_release_install_is_local_complete_and_pinned(release, tmp_path):
    root, _, manifest, requests, transport = release
    target = tmp_path / "fresh"
    async with httpx.AsyncClient(transport=transport) as client:
        manager = ResourceManager(target)
        await manager.ensure(client=client)
        assert manager.ready and local_health(target)
        assert len(requests) == len(manifest["assets"]) + 1
        original, copied = CompanyCache(root).get(), CompanyCache(target).get()
        assert copied.normal == original.normal and copied.niche == original.niche
        requests.clear()
        await ResourceManager(target, "https://example.com/newer-version.json").ensure(
            client=client
        )
        assert not requests
    assert (
        json.loads((target / "runtime-release.json").read_text("utf-8"))["version"] == "data-test"
    )
    assert not list((target / "cache/downloads").glob("*.zip"))
    assert not (target / ".env").exists()


async def test_complete_existing_bank_does_not_contact_release_or_replace_aliases(release):
    root, _, _, requests, transport = release
    store = Store(root)
    store.save_work(
        Work("v999", "自己补充的作品", "简介"),
        [
            Character("c999", "本地角色", ("本地别名",), "images/c1.png"),
        ],
    )
    original = (root / "questions.sqlite3").read_bytes()
    async with httpx.AsyncClient(transport=transport) as client:
        manager = ResourceManager(root)
        await manager.ensure(client=client)
    assert manager.ready and not requests
    assert (root / "questions.sqlite3").read_bytes() == original
    assert Store(root).candidates(work_ids=("v999",))[0].character.name == "本地角色"


async def test_corrupt_image_repairs_only_its_shard_preserving_mutable_database(release, tmp_path):
    _, _, manifest, requests, transport = release
    target = tmp_path / "repair"
    async with httpx.AsyncClient(transport=transport) as client:
        await ResourceManager(target).ensure(client=client)
        store = Store(target)
        store.save_work(
            Work("v999", "本地增加作品", "本地简介"),
            [
                Character("c999", "自定义中文名", ("自定义别名",), "images/c1.png"),
            ],
        )
        image = target / "images/c1.png"
        original = image.read_bytes()
        image.write_bytes(b"damaged image")
        requests.clear()
        manager = ResourceManager(target)
        await manager.ensure(client=client)
        assert manager.ready and image.read_bytes() == original
        assert [r.url.path.rsplit("/", 1)[-1] for r in requests] == [manifest["assets"][1]["name"]]
        character = store.candidates(work_ids=("v999",))[0].character
        assert character.name == "自定义中文名" and "自定义别名" in character.aliases


async def test_corrupt_database_is_backed_up_before_repair(release, tmp_path):
    _, _, _, _, transport = release
    target = tmp_path / "db-repair"
    async with httpx.AsyncClient(transport=transport) as client:
        await ResourceManager(target).ensure(client=client)
        (target / "questions.sqlite3").write_bytes(b"broken sqlite")
        await ResourceManager(target).ensure(client=client)
    backups = list((target / "backups/resource-repair").rglob("questions.sqlite3"))
    assert len(backups) == 1 and backups[0].read_bytes() == b"broken sqlite"
    assert local_health(target)


async def test_resume_download_verifies_hash_before_install(release, tmp_path):
    _, output, manifest, requests, transport = release
    asset = manifest["assets"][0]
    cache = tmp_path / "download"
    cache.mkdir()
    data = (output / asset["name"]).read_bytes()
    (cache / (asset["name"] + ".part")).write_bytes(data[:100])
    async with httpx.AsyncClient(transport=transport) as client:
        packed = await download_asset(client, manifest["base_url"], asset, cache)
    assert requests[-1].headers["Range"] == "bytes=100-"
    assert packed.read_bytes() == data


async def test_corrupt_download_never_reaches_live_files(release, tmp_path):
    _, _, manifest, _, _ = release
    asset = manifest["assets"][0]
    cache = tmp_path / "bad-download"
    cache.mkdir()

    def server(request):
        return httpx.Response(200, content=b"x" * asset["size"])

    async with httpx.AsyncClient(transport=httpx.MockTransport(server)) as client:
        with pytest.raises(ResourceError, match="SHA256"):
            await download_asset(client, manifest["base_url"], asset, cache)
    assert list(cache.iterdir()) == []


def test_release_excludes_private_files_and_complete_source_library(release):
    root, output, manifest, _, _ = release
    assert (root / "questions.sqlite3").is_file()
    paths = {entry["path"] for entry in manifest["files"]}
    assert not any(".env" in p or "sources/" in p or "backups/" in p for p in paths)
    with closing(sqlite3.connect(output / "runtime/catalog.sqlite3")) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert tables == {
            "metadata",
            "vndb_vn",
            "vndb_releases",
            "vndb_releases_vn",
            "vndb_producers",
            "vndb_releases_producers",
        }


@pytest.mark.parametrize(
    "path",
    ["../escape", "/absolute", "C:/escape", "images/../../escape", "images\\evil.png", ".env"],
)
def test_manifest_rejects_unsafe_or_unrelated_paths(release, path):
    manifest = json.loads(json.dumps(release[2]))
    manifest["files"].append(
        {"path": path, "size": 1, "asset": manifest["assets"][0]["name"], "sha256": "0" * 64}
    )
    with pytest.raises(ResourceError):
        validate_manifest(manifest)


def test_archive_paths_are_checked_before_any_extraction(tmp_path):
    path = tmp_path / "unsafe.zip"
    data = b"escape"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("../outside", data)
    with pytest.raises(ResourceError):
        install_asset(
            tmp_path / "data",
            path,
            [
                {
                    "path": "../outside",
                    "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            ],
            {"../outside"},
        )
    assert not (tmp_path / "outside").exists()


async def test_startup_check_runs_in_background_and_blocks_only_this_plugin(arena, monkeypatch):
    bot, sent, _ = arena
    release = asyncio.Event()

    async def delayed(self):
        await release.wait()
        self.ready = True

    monkeypatch.setattr(ResourceManager, "ensure", delayed)
    monkeypatch.setattr(plugin, "_resources", None)
    await asyncio.wait_for(plugin.prepare_resources(), 0.1)
    assert plugin._resources.task and not plugin._resources.task.done()
    await handle_event(bot, event("/猜角色1"))
    assert "后台检查或下载" in str(sent[-1][1]) and not plugin._active_sessions
    release.set()
    await asyncio.wait_for(plugin._resources.task, 0.2)
    assert plugin._resources.ready
    await plugin.stop_resources()


async def test_shutdown_cancels_background_check(arena, monkeypatch):
    entered = asyncio.Event()

    async def delayed(self):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(ResourceManager, "ensure", delayed)
    monkeypatch.setattr(plugin, "_resources", None)
    await plugin.prepare_resources()
    await entered.wait()
    await plugin.stop_resources()
    assert plugin._resources.task.cancelled()
