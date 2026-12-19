import json
import os
from io import BytesIO
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image

from nonebot_plugin_galguess.galguess_data import sync
from nonebot_plugin_galguess.galguess_data.models import Character, Work
from nonebot_plugin_galguess.galguess_data.store import Store
from nonebot_plugin_galguess.galguess_data.sync import Api, collect_works, sync_work


def png_bytes():
    output = BytesIO()
    Image.new("RGB", (64, 80), "blue").save(output, format="PNG")
    return output.getvalue()


def character(cid, *, role="primary", spoiler=0, sexual=0):
    return {
        "id": cid,
        "name": "Ayachi Nene",
        "original": "綾地 寧々",
        "aliases": [],
        "image": {"url": f"https://images.test/{cid}.png", "sexual": sexual, "violence": 0},
        "vns": [{"id": "v1", "role": role, "spoiler": spoiler}],
    }


async def test_sync_paging_per_work_roles_and_exact_chinese_mapping(tmp_path):
    requested_details = []

    def respond(request):
        path = request.url.path
        if path == "/v0/subjects/42":
            return httpx.Response(
                200, json={"type": 4, "name_cn": "魔女的夜宴", "summary": "中文简介"}
            )
        if path == "/v0/subjects/42/characters":
            return httpx.Response(
                200,
                json=[
                    {"id": 7, "name": "綾地寧々"},
                    {"id": 8, "name": "綾地寧"},
                ],
            )
        if path.startswith("/v0/characters/"):
            requested_details.append(path)
            return httpx.Response(
                200,
                json={
                    "name": "綾地寧々",
                    "infobox": [
                        {"key": "简体中文名", "value": "绫地宁宁"},
                        {"key": "别名", "value": [{"v": "宁宁"}]},
                    ],
                },
            )
        if path == "/kana/character":
            page = json.loads(request.content)["page"]
            if page == 1:
                side = character("c2", role="side")
                side["vns"].append({"id": "v2", "role": "primary", "spoiler": 0})
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            character("c1"),
                            side,
                            character("c3", spoiler=1),
                            character("c4", sexual=1),
                        ],
                        "more": True,
                    },
                )
            return httpx.Response(200, json={"results": [character("c5")], "more": False})
        if request.url.host == "images.test":
            return httpx.Response(200, content=png_bytes())
        raise AssertionError(request.url)

    store = Store(tmp_path)
    store.initialize()
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        total = await sync_work(
            Api(client, 0),
            store,
            {"id": "v1", "title": "Test", "description": "Original"},
            {"works": {"v1": {"bangumi_id": 42}}},
            use_bangumi=True,
            all_roles=False,
            max_image_score=0.4,
        )
    questions = store.candidates()
    assert total == 2
    assert {q.character.id for q in questions} == {"c1", "c5"}
    assert all(q.character.name == "绫地宁宁" for q in questions)
    assert all("宁宁" in q.character.aliases for q in questions)
    assert all(q.work.title == "魔女的夜宴" and q.work.summary == "中文简介" for q in questions)
    assert requested_details == ["/v0/characters/7", "/v0/characters/7"]


async def test_image_failure_keeps_previous_work_transaction(tmp_path):
    store = Store(tmp_path)
    store.initialize()
    store.save_work(
        Work("v1", "原作品名", "原简介"),
        [Character("c9", "原角色", (), "images/old.png")],
    )

    def respond(request):
        if request.url.path == "/kana/character":
            return httpx.Response(200, json={"results": [character("c1")], "more": False})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(httpx.HTTPStatusError):
            await sync_work(
                Api(client, 0),
                store,
                {"id": "v1", "title": "New"},
                {},
                use_bangumi=False,
                all_roles=False,
                max_image_score=0.4,
            )
    question = store.candidates()[0]
    assert question.work.title == "原作品名"
    assert question.character.id == "c9"


async def test_collect_top_uses_fixed_page_size():
    pages = []

    def respond(request):
        payload = json.loads(request.content)
        pages.append((payload["page"], payload["results"]))
        start = (payload["page"] - 1) * payload["results"]
        return httpx.Response(
            200,
            json={
                "results": [{"id": f"v{i + 1}"} for i in range(start, start + 100)],
                "more": True,
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        works = await collect_works(Api(client, 0), None, 150)
    assert pages == [(1, 100), (2, 100)]
    assert len({v["id"] for v in works}) == 150


async def test_vndb_throttle_is_retried(monkeypatch):
    attempts = 0
    sleeps = []

    def respond(request):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "3"})
        return httpx.Response(200, json={"results": [], "more": False})

    async def sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr("nonebot_plugin_galguess.galguess_data.sync.asyncio.sleep", sleep)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        await Api(client, 0).query("vn", {})
    assert attempts == 2
    assert 3 in sleeps


@pytest.mark.parametrize("env_token", [None, "environment-token"])
async def test_sync_passes_only_bangumi_auth_from_settings(tmp_path, monkeypatch, env_token):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("BANGUMI_TOKEN", raising=False)
    (tmp_path / ".env").write_text("BANGUMI_TOKEN=local-test-token\n", encoding="utf-8")
    if env_token:
        monkeypatch.setenv("BANGUMI_TOKEN", env_token)
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={})

    async def collect(api, ids, top):
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            api.client = client
            await api.bangumi("subjects/42")
            await api.query("vn", {})
        return []

    monkeypatch.setattr(sync, "collect_works", collect)
    args = SimpleNamespace(
        data_dir=tmp_path / "bank", overrides=None, delay=0, vn=None, top=20, bangumi=True
    )
    assert await sync.run(args) == 1
    assert requests[0].headers["Authorization"] == f"Bearer {env_token or 'local-test-token'}"
    assert "Authorization" not in requests[1].headers
    assert os.environ.get("BANGUMI_TOKEN") == env_token
