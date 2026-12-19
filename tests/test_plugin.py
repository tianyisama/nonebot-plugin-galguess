import asyncio
import sqlite3
from contextlib import closing
from itertools import count

import nonebot
import nonebot_plugin_localstore as localstore
import pytest
from nonebot.adapters.onebot.v11 import (
    ActionFailed,
    Adapter,
    Bot,
    GroupMessageEvent,
    Message,
    MessageSegment,
    PrivateMessageEvent,
)
from nonebot.internal.matcher import matchers
from nonebot.message import handle_event
from PIL import Image

from nonebot_plugin_galguess import runtime as plugin
from nonebot_plugin_galguess.galguess_data.models import Character, Work
from nonebot_plugin_galguess.galguess_data.store import Store

_ids = count(1)


def test_plugin_inherits_the_adapters_supported_by_alconna():
    metadata = nonebot.get_plugin("nonebot_plugin_galguess").metadata
    supported = nonebot.get_plugin("nonebot_plugin_alconna").metadata.supported_adapters
    assert metadata.supported_adapters and metadata.supported_adapters == supported
    assert "galguess_data_dir" not in metadata.config.model_fields


def event(text, *, user=1, group=123, self_id=10000):
    values = {
        "time": 0,
        "self_id": self_id,
        "post_type": "message",
        "sub_type": "normal",
        "user_id": user,
        "message_type": "group" if group else "private",
        "message_id": next(_ids),
        "message": Message(text),
        "original_message": Message(text),
        "raw_message": text,
        "font": 0,
        "sender": {"user_id": user, "nickname": str(user)},
    }
    if group:
        return GroupMessageEvent(**values, group_id=group)
    return PrivateMessageEvent(**values)


class Messages(list):
    def __init__(self):
        super().__init__()
        self.changed = asyncio.Event()
        self.forward_calls = []

    def append(self, value):
        super().append(value)
        self.changed.set()

    async def until(self, predicate):
        async def wait():
            while not predicate():
                self.changed.clear()
                await self.changed.wait()

        await asyncio.wait_for(wait(), 2)


@pytest.fixture
def arena(storage_dirs, monkeypatch):
    data_dir, _ = storage_dirs
    store = Store(data_dir)
    store.initialize()
    image = data_dir / "images/c1.png"
    Image.effect_noise((100, 120), 50).save(image)
    store.save_work(
        Work("v1", "测试作品", "这是一段作品简介。"),
        [Character("c1", "朝武芳乃", ("芳乃", "Yoshino Asatake"), "images/c1.png")],
    )
    store.save_work(
        Work("v2", "小众作品", "小众作品简介。"),
        [Character("c2", "小众角色", ("小众角色",), "images/c1.png")],
    )
    with closing(sqlite3.connect(data_dir / "catalog.sqlite3")) as catalog:
        catalog.executescript("""
            CREATE TABLE vndb_vn (id TEXT, olang TEXT, devstatus TEXT, c_votecount TEXT);
            INSERT INTO vndb_vn VALUES ('v1','ja','0','1500'),('v2','ja','0','700');
            CREATE TABLE vndb_releases (id TEXT, olang TEXT, patch TEXT);
            INSERT INTO vndb_releases VALUES ('r1','ja','f'),('r2','ja','f');
            CREATE TABLE vndb_releases_vn (id TEXT, vid TEXT, rtype TEXT);
            INSERT INTO vndb_releases_vn VALUES ('r1','v1','complete'),('r2','v2','complete');
            CREATE TABLE vndb_producers (
                id TEXT,type TEXT,lang TEXT,name TEXT,latin TEXT,alias TEXT);
            INSERT INTO vndb_producers VALUES ('p1','co','ja','会社甲','Studio Alpha','甲社');
            INSERT INTO vndb_producers VALUES ('p2','co','ja','会社乙','Studio Beta','乙社');
            CREATE TABLE vndb_releases_producers (id TEXT,pid TEXT,developer TEXT,publisher TEXT);
            INSERT INTO vndb_releases_producers VALUES ('r1','p1','t','t'),('r2','p2','t','t');
        """)
    monkeypatch.setattr(plugin.config, "galguess_timeout", 2)
    monkeypatch.setattr(plugin.config, "galguess_send_timeout", 0.5)
    monkeypatch.setattr(plugin.config, "galguess_selection_timeout", 0.2)
    sent = Messages()

    async def fake_send(self, origin, message, **kwargs):
        sent.append((origin, Message(message)))
        return {"message_id": len(sent)}

    monkeypatch.setattr(Bot, "send", fake_send)

    async def fake_call_api(self, api, **data):
        assert api in {"send_group_forward_msg", "send_private_forward_msg"}
        sent.forward_calls.append((api, data))
        sent.append(
            (None, Message(MessageSegment(node["type"], node["data"]) for node in data["messages"]))
        )
        return {"message_id": len(sent), "forward_id": "test-forward"}

    monkeypatch.setattr(Bot, "call_api", fake_call_api)
    first = data_dir / "menu-first.png"
    second = data_dir / "menu-second.png"
    Image.new("RGB", (10, 10), "blue").save(first)
    Image.new("RGB", (10, 10), "green").save(second)
    monkeypatch.setattr(
        plugin,
        "ensure_menu_images",
        lambda *args: {
            "normal": (first, second),
            "niche": (first, second),
        },
    )
    bot = Bot(Adapter(nonebot.get_driver()), "10000")
    return bot, sent, image.read_bytes()


async def begin(bot, sent, command="/猜角色1", **kwargs):
    start = len(sent)
    key = plugin.session_key(event("", **kwargs), bot)
    task = asyncio.create_task(handle_event(bot, event(command, **kwargs)))
    await sent.until(
        lambda: any(
            origin is not None
            and plugin.session_key(origin, bot) == key
            and "猜猜这是谁" in str(message)
            for origin, message in sent[start:]
        )
    )
    return task


def reveal_contents(sent):
    contents = Message()
    for node in sent[-1][1]:
        contents += Message(
            MessageSegment(segment["type"], segment["data"]) for segment in node.data["content"]
        )
    return contents


async def test_five_wrong_then_original_and_cleanup(arena):
    bot, sent, original = arena
    before = len(matchers[0])
    task = await begin(bot, sent)
    for i in range(5):
        await handle_event(bot, event(f"/错误{i}", user=i + 2))
    await asyncio.wait_for(task, 2)
    assert sum("猜错了！" in str(m) for _, m in sent) == 5
    assert len(sent) == 7
    reveal = reveal_contents(sent)
    assert "已累计猜错 5 次" in str(reveal)
    assert "角色：朝武芳乃" in str(reveal)
    assert "出自作品：测试作品" in str(reveal)
    assert "作品简介：这是一段作品简介。" in str(reveal)
    assert reveal["image"][0].data["file"] == MessageSegment.image(original).data["file"]
    assert sent.forward_calls[-1][0] == "send_group_forward_msg"
    assert sent.forward_calls[-1][1]["group_id"] == 123
    assert len(sent.forward_calls[-1][1]["messages"]) == 2
    assert len(matchers[0]) == before
    assert not plugin._active_sessions


async def test_any_member_can_win_and_other_places_are_ignored(arena):
    bot, sent, _ = arena
    task = await begin(bot, sent)
    for incoming in (
        event("普通聊天", user=2),
        event("朝武芳乃", user=2),
        event("/", user=2),
        event("/朝武芳乃", user=2, group=456),
        event("/朝武芳乃", user=2, group=None),
    ):
        await handle_event(bot, incoming)
    other_bot = Bot(bot.adapter, "20000")
    await handle_event(other_bot, event("/朝武芳乃", user=2, self_id=20000))
    assert len(sent) == 1
    await handle_event(bot, event("/芳乃", user=3))
    await asyncio.wait_for(task, 2)
    assert "猜对了！" in str(sent[-1][1])
    assert reveal_contents(sent)["at"][0].data["qq"] == "3"


async def test_same_group_single_round_and_restart_after_timeout(arena, monkeypatch):
    bot, sent, _ = arena
    monkeypatch.setattr(plugin.config, "galguess_timeout", 0.1)
    task = await begin(bot, sent)
    await handle_event(bot, event("/猜小众角色", user=2))
    await handle_event(bot, event("/猜角色", user=2))
    assert sum("已有一局" in str(m) for _, m in sent) == 2
    await asyncio.wait_for(task, 1)
    assert "时间到" in str(sent[-1][1])
    assert sum("猜错了！" in str(m) for _, m in sent) == 0
    sent.clear()
    task = await begin(bot, sent)
    await handle_event(bot, event("/朝武芳乃", user=2))
    await asyncio.wait_for(task, 1)
    assert "猜对了！" in str(sent[-1][1])


async def test_private_only_same_user(arena):
    bot, sent, _ = arena
    task = await begin(bot, sent, group=None)
    await handle_event(bot, event("/朝武芳乃", user=2, group=None))
    assert len(sent) == 1
    await handle_event(bot, event("/朝武芳乃", group=None))
    await asyncio.wait_for(task, 1)
    assert "猜对了！" in str(sent[-1][1])
    assert sent.forward_calls[-1][0] == "send_private_forward_msg"
    assert sent.forward_calls[-1][1]["user_id"] == 1


async def test_answers_are_received_while_hint_is_sending(arena, monkeypatch):
    bot, sent, _ = arena
    hint_started = asyncio.Event()
    release_hint = asyncio.Event()
    original_send = Bot.send

    async def slow_send(self, origin, message, **kwargs):
        if "猜错了！" in str(message):
            hint_started.set()
            await release_hint.wait()
        return await original_send(self, origin, message, **kwargs)

    monkeypatch.setattr(Bot, "send", slow_send)
    task = await begin(bot, sent)
    await handle_event(bot, event("/错误", user=2))
    await asyncio.wait_for(hint_started.wait(), 1)
    await handle_event(bot, event("/朝武芳乃", user=3))
    release_hint.set()
    await asyncio.wait_for(task, 1)
    assert "猜对了！" in str(sent[-1][1])


async def test_first_image_failure_still_reveals_and_releases_lock(arena, monkeypatch):
    bot, sent, _ = arena
    before = len(matchers[0])
    original_send = Bot.send

    async def fail_images(self, origin, message, **kwargs):
        if Message(message)["image"]:
            raise ActionFailed(retcode=100, data=None, echo=None)
        return await original_send(self, origin, message, **kwargs)

    monkeypatch.setattr(Bot, "send", fail_images)
    await handle_event(bot, event("/猜角色1"))
    assert "角色：朝武芳乃" in str(sent[-1][1])
    assert len(matchers[0]) == before
    assert not plugin._active_sessions


async def test_empty_bank_responds_without_session(arena, tmp_path, monkeypatch):
    bot, sent, _ = arena
    monkeypatch.setitem(
        localstore.plugin_config.localstore_plugin_data_dir,
        "nonebot_plugin_galguess",
        tmp_path / "missing",
    )
    await handle_event(bot, event("/猜角色"))
    assert "题库尚未就绪" in str(sent[-1][1])
    assert not plugin._active_sessions


async def test_single_slash_command_only(arena):
    bot, sent, _ = arena
    for text in ("猜角色", "//猜角色", "/1", "/会社甲", "会社甲"):
        await handle_event(bot, event(text))
    assert sent == []
    task = await begin(bot, sent)
    await handle_event(bot, event("/朝武芳乃", user=2))
    await asyncio.wait_for(task, 1)
    assert "猜对了！" in str(sent[-1][1])


async def test_listener_ready_before_prompt_send_finishes(arena, monkeypatch):
    bot, sent, _ = arena
    prompt_started = asyncio.Event()
    release_prompt = asyncio.Event()
    original_send = Bot.send

    async def slow_prompt(self, origin, message, **kwargs):
        if "猜猜这是谁" in str(message):
            prompt_started.set()
            await release_prompt.wait()
        return await original_send(self, origin, message, **kwargs)

    monkeypatch.setattr(Bot, "send", slow_prompt)
    task = asyncio.create_task(handle_event(bot, event("/猜角色1")))
    await asyncio.wait_for(prompt_started.wait(), 1)
    await handle_event(bot, event("/朝武芳乃", user=3))
    release_prompt.set()
    await asyncio.wait_for(task, 1)
    assert "猜对了！" in str(sent[-1][1])


@pytest.mark.parametrize(
    "command", ["/猜角色1", "/猜角色 1", "/猜角色甲社", "/猜角色 Studio Alpha"]
)
async def test_direct_company_commands(arena, command):
    bot, sent, _ = arena
    task = await begin(bot, sent, command=command)
    assert len(sent) == 1
    await handle_event(bot, event("/朝武芳乃", user=2))
    await asyncio.wait_for(task, 1)
    assert "角色：朝武芳乃" in str(reveal_contents(sent))


async def test_menu_combines_two_images_in_one_message_and_only_starter_can_select(
    arena, storage_dirs
):
    bot, sent, _ = arena
    before = len(matchers[0])
    task = asyncio.create_task(handle_event(bot, event("/猜角色")))
    await sent.until(lambda: len(sent) == 1)
    pictures = sent[0][1]["image"]
    assert len(pictures) == 2
    root, cache_dir = storage_dirs
    assert (cache_dir / "companies/companies.json").is_file()
    assert not (root / "cache").exists()
    assert (
        pictures[0].data["file"]
        == MessageSegment.image((root / "menu-first.png").read_bytes()).data["file"]
    )
    assert (
        pictures[1].data["file"]
        == MessageSegment.image((root / "menu-second.png").read_bytes()).data["file"]
    )
    await handle_event(bot, event("/1", user=2))
    await handle_event(bot, event("/1", group=456))
    assert len(sent) == 1
    await handle_event(bot, event("/甲社"))
    await sent.until(lambda: len(sent) == 2)
    assert "猜猜这是谁" in str(sent[-1][1])
    await handle_event(bot, event("/朝武芳乃", user=3))
    await asyncio.wait_for(task, 1)
    assert "猜对了" in str(reveal_contents(sent))
    assert len(matchers[0]) == before


@pytest.mark.parametrize("selection", ["/1", "/会社乙", "/猜小众角色1"])
async def test_niche_menu_has_separate_ids_and_roles(arena, selection):
    bot, sent, _ = arena
    task = asyncio.create_task(handle_event(bot, event("/猜小众角色")))
    await sent.until(lambda: len(sent) == 1)
    assert len(sent[0][1]["image"]) == 2
    await handle_event(bot, event(selection))
    await sent.until(lambda: len(sent) == 2)
    assert "Studio Beta" in str(sent[-1][1])
    await handle_event(bot, event("/小众角色", user=2))
    await asyncio.wait_for(task, 1)
    assert "角色：小众角色" in str(reveal_contents(sent))
    assert "出自作品：小众作品" in str(reveal_contents(sent))


async def test_niche_direct_company_name(arena):
    bot, sent, _ = arena
    task = await begin(bot, sent, command="/猜小众角色乙社")
    await handle_event(bot, event("/小众角色", user=2))
    await asyncio.wait_for(task, 1)
    assert "角色：小众角色" in str(reveal_contents(sent))


async def test_menu_timeout_releases_group_session(arena, monkeypatch):
    bot, sent, _ = arena
    monkeypatch.setattr(plugin.config, "galguess_selection_timeout", 0.05)
    before = len(matchers[0])
    task = asyncio.create_task(handle_event(bot, event("/猜角色")))
    await sent.until(lambda: len(sent) == 1)
    await handle_event(bot, event("/猜小众角色", user=2))
    assert "已有一局" in str(sent[-1][1])
    await asyncio.wait_for(task, 1)
    assert "选择会社超时" in str(sent[-1][1])
    assert len(matchers[0]) == before
    assert not plugin._active_sessions


async def test_wrong_menu_company_does_not_start_game(arena):
    bot, sent, _ = arena
    task = asyncio.create_task(handle_event(bot, event("/猜角色")))
    await sent.until(lambda: len(sent) == 1)
    await handle_event(bot, event("/会社乙"))
    assert "不在当前菜单" in str(sent[-1][1])
    assert not any("猜猜这是谁" in str(message) for _, message in sent)
    await handle_event(bot, event("/1"))
    await sent.until(lambda: any("猜猜这是谁" in str(message) for _, message in sent))
    await handle_event(bot, event("/朝武芳乃", user=2))
    await asyncio.wait_for(task, 1)


async def test_forward_failure_only_falls_back_to_short_answer(arena, monkeypatch):
    bot, sent, _ = arena

    async def fail_forward(self, api, **data):
        raise ActionFailed(retcode=100, data=None, echo=None)

    monkeypatch.setattr(Bot, "call_api", fail_forward)
    task = await begin(bot, sent)
    await handle_event(bot, event("/朝武芳乃", user=2))
    await asyncio.wait_for(task, 1)
    assert "合并转发未能发送" in str(sent[-1][1])
    assert "角色：朝武芳乃" in str(sent[-1][1])
    assert "作品简介" not in str(sent[-1][1])


async def test_role_name_fragment_is_accepted_by_live_waiter(arena):
    bot, sent, _ = arena
    task = await begin(bot, sent)
    await handle_event(bot, event("/朝武", user=2))
    await asyncio.wait_for(task, 1)
    assert "猜对了" in str(reveal_contents(sent))


async def test_menu_send_failure_cleans_listener_and_session(arena, monkeypatch):
    bot, sent, _ = arena
    original_send = Bot.send
    before = len(matchers[0])

    async def fail_menu_images(self, origin, message, **kwargs):
        if Message(message)["image"]:
            raise ActionFailed(retcode=100, data=None, echo=None)
        return await original_send(self, origin, message, **kwargs)

    monkeypatch.setattr(Bot, "send", fail_menu_images)
    await handle_event(bot, event("/猜角色"))
    assert "消息发送失败" in str(sent[-1][1])
    assert len(matchers[0]) == before
    assert not plugin._active_sessions


async def test_different_groups_play_independently_and_do_not_share_guesses(arena):
    bot, sent, _ = arena
    first = await begin(bot, sent, group=123)
    second = await begin(bot, sent, command="/猜小众角色1", group=456)
    assert plugin._active_sessions == {
        plugin.session_key(event("", group=123), bot),
        plugin.session_key(event("", group=456), bot),
    }
    await handle_event(bot, event("/朝武芳乃", user=2, group=123))
    await asyncio.wait_for(first, 1)
    assert (
        not second.done()
        and plugin.session_key(event("", group=456), bot) in plugin._active_sessions
    )
    assert len(sent.forward_calls) == 1
    assert sent.forward_calls[0][1]["group_id"] == 123
    await handle_event(bot, event("/小众角色", user=3, group=456))
    await asyncio.wait_for(second, 1)
    assert {data["group_id"] for _, data in sent.forward_calls} == {123, 456}
    assert not plugin._active_sessions


async def test_different_groups_can_select_companies_at_the_same_time(arena):
    bot, sent, _ = arena
    first = asyncio.create_task(handle_event(bot, event("/猜角色", group=123)))
    second = asyncio.create_task(handle_event(bot, event("/猜小众角色", group=456)))
    await sent.until(lambda: len(sent) == 2)
    assert {origin.group_id for origin, _ in sent} == {123, 456}
    assert all(len(message["image"]) == 2 for _, message in sent)
    await handle_event(bot, event("/1", group=123))
    await sent.until(
        lambda: any(
            origin is not None and origin.group_id == 123 and "猜猜这是谁" in str(message)
            for origin, message in sent
        )
    )
    assert not any(
        origin is not None and origin.group_id == 456 and "猜猜这是谁" in str(message)
        for origin, message in sent
    )
    await handle_event(bot, event("/1", group=456))
    await sent.until(
        lambda: any(
            origin is not None and origin.group_id == 456 and "猜猜这是谁" in str(message)
            for origin, message in sent
        )
    )
    await handle_event(bot, event("/朝武芳乃", user=2, group=123))
    await handle_event(bot, event("/小众角色", user=2, group=456))
    await asyncio.wait_for(asyncio.gather(first, second), 1)
    assert len(sent.forward_calls) == 2 and not plugin._active_sessions


async def test_different_private_users_have_independent_sessions(arena):
    bot, sent, _ = arena
    first = await begin(bot, sent, user=1, group=None)
    second = await begin(bot, sent, command="/猜小众角色1", user=2, group=None)
    await handle_event(bot, event("/猜小众角色", user=1, group=None))
    assert "当前私聊已有一局" in str(sent[-1][1])
    await handle_event(bot, event("/朝武芳乃", user=1, group=None))
    await asyncio.wait_for(first, 1)
    assert (
        not second.done()
        and plugin.session_key(event("", user=2, group=None), bot) in plugin._active_sessions
    )
    await handle_event(bot, event("/小众角色", user=2, group=None))
    await asyncio.wait_for(second, 1)
    assert {data["user_id"] for _, data in sent.forward_calls} == {1, 2}
    assert all(api == "send_private_forward_msg" for api, _ in sent.forward_calls)
    assert not plugin._active_sessions


async def test_group_and_private_with_same_numeric_id_do_not_conflict(arena):
    bot, sent, _ = arena
    group = await begin(bot, sent, group=123)
    private = await begin(bot, sent, command="/猜小众角色1", user=123, group=None)
    assert plugin._active_sessions == {
        plugin.session_key(event("", group=123), bot),
        plugin.session_key(event("", user=123, group=None), bot),
    }
    await handle_event(bot, event("/朝武芳乃", user=2, group=123))
    await handle_event(bot, event("/小众角色", user=123, group=None))
    await asyncio.wait_for(asyncio.gather(group, private), 1)
    assert not plugin._active_sessions


async def test_same_group_is_exclusive_even_across_bot_accounts(arena):
    bot, sent, _ = arena
    task = await begin(bot, sent)
    other_bot = Bot(bot.adapter, "20000")
    await handle_event(other_bot, event("/猜小众角色1", user=2, self_id=20000))
    assert "本群已有一局" in str(sent[-1][1])
    assert sum("猜猜这是谁" in str(message) for _, message in sent) == 1
    await handle_event(bot, event("/朝武芳乃", user=2))
    await asyncio.wait_for(task, 1)
    assert not plugin._active_sessions


async def test_simultaneous_same_group_commands_start_only_one_round(arena):
    bot, sent, _ = arena
    tasks = [
        asyncio.create_task(handle_event(bot, event("/猜角色1", user=1))),
        asyncio.create_task(handle_event(bot, event("/猜小众角色1", user=2))),
    ]
    await sent.until(
        lambda: (
            any("猜猜这是谁" in str(message) for _, message in sent)
            and any("本群已有一局" in str(message) for _, message in sent)
        )
    )
    await handle_event(bot, event("/朝武芳乃", user=3))
    await handle_event(bot, event("/小众角色", user=3))
    await asyncio.wait_for(asyncio.gather(*tasks), 1)
    assert sum("猜猜这是谁" in str(message) for _, message in sent) == 1
    assert len(sent.forward_calls) == 1 and not plugin._active_sessions


async def test_one_group_menu_timeout_does_not_release_another_group(arena, monkeypatch):
    bot, sent, _ = arena
    monkeypatch.setattr(plugin.config, "galguess_selection_timeout", 0.05)
    playing = await begin(bot, sent, group=456)
    selecting = asyncio.create_task(handle_event(bot, event("/猜角色", group=123)))
    await asyncio.wait_for(selecting, 1)
    assert plugin.session_key(event("", group=123), bot) not in plugin._active_sessions
    assert (
        plugin.session_key(event("", group=456), bot) in plugin._active_sessions
        and not playing.done()
    )
    restarted = await begin(bot, sent, group=123)
    await handle_event(bot, event("/朝武芳乃", user=2, group=123))
    await asyncio.wait_for(restarted, 1)
    assert plugin.session_key(event("", group=456), bot) in plugin._active_sessions
    await handle_event(bot, event("/朝武芳乃", user=2, group=456))
    await asyncio.wait_for(playing, 1)
    assert not plugin._active_sessions


async def test_cancelling_one_group_does_not_end_other_group(arena, monkeypatch):
    bot, sent, _ = arena
    monkeypatch.setattr(plugin.config, "galguess_selection_timeout", 2)
    choosing_tasks = {}
    original_choose = plugin.choose_company

    async def choose(bot, origin, *args):
        choosing_tasks[origin.group_id] = asyncio.current_task()
        return await original_choose(bot, origin, *args)

    monkeypatch.setattr(plugin, "choose_company", choose)
    selecting = asyncio.create_task(handle_event(bot, event("/猜角色", group=123)))
    await sent.until(lambda: len(sent) == 1)
    playing = await begin(bot, sent, group=456)
    assert not selecting.done()
    choosing_tasks[123].cancel()
    await asyncio.gather(selecting, return_exceptions=True)
    assert plugin.session_key(event("", group=123), bot) not in plugin._active_sessions
    assert (
        plugin.session_key(event("", group=456), bot) in plugin._active_sessions
        and not playing.done()
    )
    await handle_event(bot, event("/朝武芳乃", user=2, group=456))
    await asyncio.wait_for(playing, 1)
    assert not plugin._active_sessions
