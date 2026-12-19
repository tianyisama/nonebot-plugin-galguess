import asyncio
import hashlib
import json
from itertools import count

import nonebot
import pytest
from nonebot.adapters.qq import Adapter as QQAdapter
from nonebot.adapters.qq import Bot as QQBot
from nonebot.adapters.qq.config import BotInfo
from nonebot.adapters.qq.event import C2CMessageCreateEvent, GroupAtMessageCreateEvent
from nonebot.adapters.telegram import Adapter as TGAdapter
from nonebot.adapters.telegram import Bot as TGBot
from nonebot.adapters.telegram.config import BotConfig
from nonebot.adapters.telegram.event import GroupMessageEvent as TGEvent
from nonebot.adapters.telegram.message import Message as TGMessage
from nonebot.message import handle_event
from test_plugin import Messages, begin, event
from test_plugin import arena as arena  # noqa: F401

from nonebot_plugin_galguess import qq
from nonebot_plugin_galguess import runtime as plugin

_ids = count(1)


def qq_event(text, *, user="u1", group="g1"):
    values = {
        "id": f"message-{next(_ids)}",
        "content": text,
        "timestamp": "2026-12-08T00:00:00+00:00",
    }
    if group is None:
        return C2CMessageCreateEvent(**values, author={"id": user, "user_openid": user})
    return GroupAtMessageCreateEvent(
        **values,
        group_id=group,
        group_openid=group,
        author={"id": user, "bot": False, "member_openid": user, "member_role": "member"},
    )


def tg_event(text, *, user=1, group=123):
    return TGEvent(
        message_id=next(_ids),
        date=0,
        chat={"id": group, "type": "group", "title": "Test"},
        **{"from": {"id": user, "is_bot": False, "first_name": "Test"}},
        message=TGMessage(text),
        original_message=TGMessage(text),
    )


@pytest.fixture
def qq_arena(arena, monkeypatch):
    bot = QQBot(QQAdapter(nonebot.get_driver()), "qq-app", BotInfo(id="qq-app", secret="test"))
    calls = []
    messages = Messages()
    uploads = {}

    async def fake_request(self, request):
        path = request.url.path
        data = request.json
        calls.append((request.method, path, data))
        if path.endswith("/prepare"):
            assert isinstance(data["file_size"], int)
            assert len(data["md5"]) == 32 and len(data["sha1"]) == 40
            assert "芳乃" not in data["file_name"]
            uid = str(len(uploads) + 1)
            uploads[uid] = data
            return {"upload_id": uid, "presigned_url": f"https://upload.example/{uid}"}
        if path.endswith("/complete"):
            uid = data["upload_id"]
            assert data["md5"] == uploads[uid]["md5"]
            return {"image_id": uid, "url": f"qqbot-media://image/v1/{uid}", "ttl": 7776000}
        if request.method == "DELETE":
            return {}
        if path.endswith("/messages"):
            assert data["msg_type"] == 2 and data["force_verify_image_resource"] is True
            assert "media" not in data and "file_info" not in str(data)
            messages.append(data)
            return {"id": "sent"}
        raise AssertionError(path)

    async def fake_put(url, data, content_type):
        assert uploads[url.rsplit("/", 1)[-1]]["file_size"] == len(data)
        return hashlib.md5(data).hexdigest()

    monkeypatch.setattr(QQBot, "_request", fake_request)
    monkeypatch.setattr(qq, "put_image", fake_put)
    monkeypatch.setattr(plugin.config, "galguess_selection_timeout", 1)
    return bot, messages, calls


def buttons(message):
    return [[button for button in row["buttons"]] for row in message["keyboard"]["content"]["rows"]]


async def test_qq_menu_single_markdown_two_images_creator_and_material_cache(qq_arena):
    bot, sent, calls = qq_arena
    start = qq_event("/猜角色")
    task = asyncio.create_task(handle_event(bot, start))
    await sent.until(lambda: len(sent) == 1)
    menu = sent[0]
    assert menu["markdown"]["content"].count("![会社选择 #10px #10px]") == 2
    assert buttons(menu)[0][0]["render_data"]["label"] == "选择会社id"
    assert buttons(menu)[0][0]["action"]["data"] == "/"
    assert buttons(menu)[0][0]["action"]["enter"] is False
    await handle_event(bot, qq_event("/1", user="someone-else"))
    assert len(sent) == 1
    selected = qq_event("/1")
    await handle_event(bot, selected)
    await sent.until(lambda: len(sent) == 2)
    assert sent[1]["msg_id"] == selected.id
    assert "#100px #120px" in sent[1]["markdown"]["content"]
    assert buttons(sent[1])[0][0]["render_data"]["label"] == "填角色"
    guessed = qq_event("/芳乃", user="winner")
    await handle_event(bot, guessed)
    await asyncio.wait_for(task, 2)
    assert sent[-1]["msg_id"] == guessed.id
    assert "# 朝武芳乃" in sent[-1]["markdown"]["content"]
    assert "> 这是一段作品简介。" in sent[-1]["markdown"]["content"]
    assert "查看作品详情" not in sent[-1]["markdown"]["content"]
    assert "https://vndb.org/v1" not in sent[-1]["markdown"]["content"]
    end = buttons(sent[-1])
    assert [len(row) for row in end] == [2, 2]
    details = end[0][1]
    assert details["render_data"]["label"] == "查看作品详情"
    assert details["action"]["type"] == 0
    assert details["action"]["data"] == "https://vndb.org/v1"
    assert "enter" not in details["action"]
    assert [
        (x["render_data"]["label"], x["action"]["data"], x["action"]["enter"])
        for row in end
        for x in row
        if x["action"]["type"] == 2
    ] == [
        ("再来一次", "/猜角色1", True),
        ("猜其他会社", "/猜角色", False),
        ("猜小众角色", "/猜小众角色", False),
    ]
    for message in sent:
        for row in buttons(message):
            for item in row:
                assert item["render_data"]["style"] == 1
                assert item["action"]["permission"] == {"type": 2}
    prepared_before = sum(path.endswith("/prepare") for _, path, _ in calls)
    assert prepared_before == 4
    assert len([1 for method, _, _ in calls if method == "DELETE"]) == 2
    second = asyncio.create_task(handle_event(bot, qq_event("/猜角色")))
    await sent.until(lambda: len(sent) == 4)
    assert sum(path.endswith("/prepare") for _, path, _ in calls) == prepared_before
    second.cancel()
    await asyncio.gather(second, return_exceptions=True)
    assert not plugin._active_sessions


async def test_qq_five_mistakes_use_each_incoming_message_and_cleanup(qq_arena):
    bot, sent, calls = qq_arena
    task = asyncio.create_task(handle_event(bot, qq_event("/猜小众角色1")))
    await sent.until(lambda: len(sent) == 1)
    guesses = [qq_event(f"/错误{i}", user=f"user{i}") for i in range(5)]
    for guess in guesses:
        await handle_event(bot, guess)
    await asyncio.wait_for(task, 2)
    hints = sent[1:6]
    assert [x["msg_id"] for x in hints] == [x.id for x in guesses]
    assert all(x["msg_seq"] == 1 for x in hints)
    assert all(buttons(x)[0][0]["render_data"]["label"] == "再猜一次" for x in hints)
    assert sent[-1]["msg_id"] == guesses[-1].id and sent[-1]["msg_seq"] == 2
    assert "已累计猜错 5 次" in sent[-1]["markdown"]["content"]
    assert buttons(sent[-1])[0][0]["action"]["data"] == "/猜小众角色1"
    assert buttons(sent[-1])[0][1]["action"]["type"] == 0
    assert buttons(sent[-1])[0][1]["action"]["data"] == "https://vndb.org/v2"
    assert buttons(sent[-1])[1][1]["action"]["data"] == "/猜角色"
    assert len([1 for method, _, _ in calls if method == "DELETE"]) == 7
    assert not qq.materials(bot).pending


async def test_qq_c2c_timeout_and_separate_private_users(qq_arena, monkeypatch):
    bot, sent, _ = qq_arena
    monkeypatch.setattr(plugin.config, "galguess_timeout", 0.05)
    tasks = [
        asyncio.create_task(handle_event(bot, qq_event("/猜角色1", user=u, group=None)))
        for u in ("private-a", "private-b")
    ]
    await asyncio.wait_for(asyncio.gather(*tasks), 2)
    assert sum("时间到" in x["markdown"]["content"] for x in sent) == 2
    assert not plugin._active_sessions


async def test_telegram_and_onebot_same_numeric_group_play_independently(arena, monkeypatch):
    ob_bot, ob_sent, _ = arena
    tg_bot = TGBot(TGAdapter(nonebot.get_driver()), "123456", config=BotConfig(token="123456:test"))
    sent = Messages()

    async def fake_send(self, event, message, **kwargs):
        sent.append(message)
        return None

    monkeypatch.setattr(TGBot, "send", fake_send)
    onebot = await begin(ob_bot, ob_sent)
    telegram = asyncio.create_task(handle_event(tg_bot, tg_event("/猜小众角色 Studio Beta")))
    await sent.until(lambda: len(sent) == 1)
    assert "猜猜这是谁" in str(sent[0])
    assert len(plugin._active_sessions) == 2
    await handle_event(tg_bot, tg_event("/小众角色", user=2))
    await asyncio.wait_for(telegram, 2)
    assert "角色：小众角色" in str(sent[-1])
    assert "https://vndb.org/v2" in str(sent[-1])
    assert "小众作品简介" not in str(sent[-1])
    assert not onebot.done()
    await handle_event(ob_bot, event("/芳乃", user=3))
    await asyncio.wait_for(onebot, 2)
    assert not plugin._active_sessions


async def test_qq_put_is_separate_unauthenticated_binary_request(monkeypatch):
    import httpx

    seen = []

    def handle(request):
        seen.append(request)
        return httpx.Response(200, headers={"ETag": '"deadbeef"'})

    client_class = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: client_class(
            **kwargs,
            transport=httpx.MockTransport(handle),
        ),
    )
    assert await qq.put_image("https://upload.example/test", b"binary", "image/png") == "deadbeef"
    assert seen[0].content == b"binary" and seen[0].headers["Content-Type"] == "image/png"
    assert "Authorization" not in seen[0].headers and "Cookie" not in seen[0].headers


async def test_menu_cache_survives_restart(qq_arena, storage_dirs):
    bot, sent, calls = qq_arena
    root, cache_dir = storage_dirs
    image = (root / "menu-first.png").read_bytes()
    first = qq.materials(bot)
    assert first.path.parent == cache_dir / "qq-materials"
    await first.send(bot, qq_event("start"), [image], "", qq.keyboard("选择会社id"), menu=True)
    count_before = len(calls)
    restored = qq.Materials(root, cache_dir, bot.self_id)
    await restored.send(bot, qq_event("start"), [image], "", qq.keyboard("选择会社id"), menu=True)
    assert len(calls) == count_before + 1
    assert len(sent) == 2
    assert json.loads(restored.path.read_text("utf-8"))["menus"]
    assert not restored.cleanup_path.exists()


async def test_pending_qq_cleanup_survives_cache_loss(qq_arena, storage_dirs, monkeypatch):
    bot, _, calls = qq_arena
    root, _ = storage_dirs
    image = (root / "menu-first.png").read_bytes()
    store = qq.materials(bot)
    original_api = qq.api

    async def fail_delete(bot, method, path, payload=None):
        if method == "DELETE":
            raise TimeoutError
        return await original_api(bot, method, path, payload)

    with monkeypatch.context() as patch:
        patch.setattr(qq, "api", fail_delete)
        await store.send(bot, qq_event("start"), [image], "", qq.keyboard("填角色"))
    assert store.cleanup_path.is_relative_to(root) and store.cleanup_path.is_file()
    restored = qq.Materials(root, root.parent / "new-cache", bot.self_id)
    await restored.clean(bot)
    assert calls[-1][:2] == ("DELETE", "/v2/media-images/1/delete")
    assert not restored.pending and not restored.cleanup_path.exists()
