import asyncio
import sqlite3
from contextlib import suppress
from functools import lru_cache
from pathlib import Path

import httpx
from nonebot import get_driver, get_plugin_config, logger, require
from nonebot.adapters import Bot, Event
from nonebot.exception import ActionFailed, NetworkError
from nonebot.matcher import Matcher
from nonebot.plugin import PluginMetadata

require("nonebot_plugin_alconna")
require("nonebot_plugin_waiter")
from arclet.alconna import Alconna, AllParam, Args, CommandMeta  # noqa: E402
from nonebot_plugin_alconna import UniMessage, on_alconna  # noqa: E402
from nonebot_plugin_alconna.uniseg import SerializeFailed  # noqa: E402
from nonebot_plugin_waiter import waiter  # noqa: E402

from galguess_data.companies import (  # noqa: E402
    AmbiguousCompany,
    Company,
    CompanyCache,
    CompanyIndex,
    CompanyNotFound,
    Mode,
)
from galguess_data.resources import ResourceManager  # noqa: E402
from galguess_data.store import EmptyBank, Store  # noqa: E402
from galguess_data.text import parse_guess  # noqa: E402

from .commands import parse_start, selection_target  # noqa: E402
from .config import Config  # noqa: E402
from .context import is_private, is_qq_official, same_place, session_key  # noqa: E402
from .forward import reveal  # noqa: E402
from .game import Guess, Outcome, play_round  # noqa: E402
from .images import blurred, load_question, random_crop  # noqa: E402
from .menu import ensure_menu_images  # noqa: E402

__plugin_meta__ = PluginMetadata(
    name="猜 GalGame 角色",
    description="选择会社后，从本地 VNDB/Bangumi 题库进行多人抢答",
    usage="/猜角色 或 /猜小众角色 查看会社；也可直接发送 /猜角色ID、/猜角色会社名。",
    homepage="https://github.com/tianyisama/nonebot-plugin-galguess",
    type="application",
    config=Config,
    supported_adapters=None,
)

config = get_plugin_config(Config)
_active_sessions: set[tuple] = set()
_resources: ResourceManager | None = None
SEND_ERRORS = (ActionFailed, NetworkError, SerializeFailed, httpx.HTTPError, asyncio.TimeoutError)


@get_driver().on_startup
async def prepare_resources() -> None:
    global _resources
    _resources = ResourceManager(config.galguess_data_dir, config.galguess_resource_manifest_url)
    _resources.start()


@get_driver().on_shutdown
async def stop_resources() -> None:
    if _resources and _resources.task and not _resources.task.done():
        _resources.task.cancel()
        with suppress(asyncio.CancelledError):
            await _resources.task


async def is_start(event: Event) -> bool:
    return event.get_type() == "message" and parse_start(event.get_plaintext()) is not None


def command(name: str):
    # 命令名称包含 /；compact 同时接收 /猜角色1 与 /猜角色 1。
    return on_alconna(
        Alconna(name, Args["company?", AllParam], meta=CommandMeta(compact=True)),
        rule=is_start,
        use_cmd_start=False,
        auto_send_output=False,
        priority=10,
        block=True,
    )


guess_character = command("/猜角色")
guess_obscure = command("/猜小众角色")


@lru_cache(maxsize=16)
def company_cache(root: Path) -> CompanyCache:
    return CompanyCache(root)


async def send(bot: Bot, event: Event, message: UniMessage | str) -> None:
    await asyncio.wait_for(
        UniMessage(message).send(event, bot, fallback=False),
        config.galguess_send_timeout,
    )


async def send_images(
    bot: Bot,
    event: Event,
    images: list[bytes],
    text: str = "",
    *,
    label: str,
    menu: bool = False,
) -> None:
    if is_qq_official(bot, event):
        from .qq import keyboard, materials

        await asyncio.wait_for(
            materials(config.galguess_data_dir, bot).send(
                bot,
                event,
                images,
                text,
                keyboard(label),
                menu=menu,
            ),
            config.galguess_send_timeout,
        )
    else:
        message = UniMessage()
        for image in images:
            message += UniMessage.image(raw=image)
        if text:
            message += "\n" + text
        await send(bot, event, message)


async def choose_company(
    bot: Bot,
    event: Event,
    index: CompanyIndex,
    mode: Mode,
    directory: Path,
) -> tuple[Company, Event] | None:
    images = await asyncio.to_thread(
        ensure_menu_images,
        index,
        directory,
        config.galguess_selection_timeout,
    )
    queue: asyncio.Queue[tuple[Company, Event]] = asyncio.Queue(maxsize=1)
    closed = False
    deadline: float | None = None
    loop = asyncio.get_running_loop()

    @waiter(waits=["message"], keep_session=False, block=False)
    async def receive(incoming_bot: Bot, incoming: Event, matcher: Matcher) -> None:
        if (
            closed
            or (deadline is not None and loop.time() >= deadline)
            or incoming_bot.adapter.get_name() != bot.adapter.get_name()
            or incoming_bot.self_id != bot.self_id
            or incoming.get_user_id() != event.get_user_id()
            or not same_place(event, incoming, bot)
        ):
            return
        target = selection_target(incoming.get_plaintext(), mode)
        if target is None:
            return
        matcher.stop_propagation()
        if queue.full():
            return
        try:
            company = index.resolve(mode, target)
        except (CompanyNotFound, AmbiguousCompany) as exc:
            await send(bot, incoming, str(exc))
            return
        queue.put_nowait((company, incoming))

    listener = asyncio.create_task(
        receive.wait(
            timeout=config.galguess_selection_timeout + config.galguess_send_timeout + 1,
        )
    )
    try:
        await asyncio.sleep(0)
        pictures = await asyncio.gather(*(asyncio.to_thread(p.read_bytes) for p in images[mode]))
        await send_images(bot, event, list(pictures), label="选择会社id", menu=True)
        deadline = loop.time() + config.galguess_selection_timeout
        try:
            selected = await asyncio.wait_for(queue.get(), config.galguess_selection_timeout)
        except asyncio.TimeoutError:
            selected = None
    finally:
        closed = True
        listener.cancel()
        with suppress(asyncio.CancelledError):
            await listener
    if selected is None:
        await send(bot, event, "选择会社超时，本次会话已结束。")
    return selected


async def run_game(bot: Bot, event: Event, company: Company, mode: Mode) -> None:
    question, original, image = await asyncio.to_thread(
        load_question,
        Store(config.galguess_data_dir),
        company.work_ids,
    )
    first_image = await asyncio.to_thread(blurred, image, config.galguess_blur_radius)
    queue: asyncio.Queue[Guess] = asyncio.Queue(maxsize=config.galguess_max_guesses)
    deadline: float | None = None
    closed = False
    reply_event = event
    loop = asyncio.get_running_loop()

    @waiter(waits=["message"], keep_session=False, block=False)
    async def receive(incoming_bot: Bot, incoming: Event, matcher: Matcher) -> None:
        if (
            closed
            or (deadline is not None and loop.time() >= deadline)
            or incoming_bot.adapter.get_name() != bot.adapter.get_name()
            or incoming_bot.self_id != bot.self_id
            or incoming.get_user_id() == bot.self_id
            or not same_place(event, incoming, bot)
        ):
            return
        answer = parse_guess(incoming.get_plaintext())
        if answer is None:
            return
        if not queue.full():
            queue.put_nowait(Guess(incoming.get_user_id(), answer, incoming))
        matcher.stop_propagation()

    listener = asyncio.create_task(
        receive.wait(
            timeout=config.galguess_timeout + config.galguess_send_timeout + 1,
        )
    )
    try:
        await asyncio.sleep(0)
        await send_images(
            bot,
            event,
            [first_image],
            f"会社：{company.title}\n猜猜这是谁？用 /角色名 作答，所有人均可参与。\n"
            f"整局 {config.galguess_timeout:g} 秒，"
            f"累计猜错 {config.galguess_max_guesses} 次公布谜底。",
            label="填角色",
        )
        deadline = loop.time() + config.galguess_timeout

        def on_guess(guess: Guess) -> None:
            nonlocal reply_event
            if isinstance(guess.context, Event):
                reply_event = guess.context

        async def send_hint(count: int) -> None:
            crop = await asyncio.to_thread(random_crop, image)
            await send_images(
                bot,
                reply_event,
                [crop],
                f"猜错了！({count}/{config.galguess_max_guesses})",
                label="再猜一次",
            )

        outcome = await play_round(
            question,
            queue,
            send_hint,
            deadline=deadline,
            max_guesses=config.galguess_max_guesses,
            on_guess=on_guess,
        )
    except SEND_ERRORS:
        logger.warning("猜角色图片发送失败，尝试公布谜底")
        outcome = Outcome("error", 0)
    finally:
        closed = True
        listener.cancel()
        with suppress(asyncio.CancelledError):
            await listener
    await reveal(
        bot,
        reply_event,
        question,
        original,
        outcome,
        max_guesses=config.galguess_max_guesses,
        summary_length=config.galguess_summary_length,
        send_timeout=config.galguess_send_timeout,
        mode=mode,
        company_number=company.number,
        data_dir=config.galguess_data_dir,
    )


@guess_character.handle()
@guess_obscure.handle()
async def start_game(bot: Bot, event: Event) -> None:
    command = parse_start(event.get_plaintext())
    if command is None:
        return
    if (
        _resources
        and _resources.root == config.galguess_data_dir.resolve()
        and not _resources.ready
    ):
        await send(
            bot,
            event,
            "题库尚未就绪，资源准备失败，请查看日志。"
            if _resources.error
            else "资源正在后台检查或下载，请稍后再试。",
        )
        return
    key = session_key(event, bot)
    if key in _active_sessions:
        place = "当前私聊" if is_private(event, bot) else "本群"
        await send(bot, event, f"{place}已有一局猜角色正在进行，请等本局结束。")
        return
    # 检查与占用之间不挂起，避免同一会话的并发指令同时开局。
    _active_sessions.add(key)
    try:
        cache = company_cache(config.galguess_data_dir.resolve())
        index = await asyncio.to_thread(cache.get)
        if not index.group(command.mode):
            await send(bot, event, "当前分组没有可用会社，请先同步本地题库。")
            return
        if command.target:
            try:
                company = index.resolve(command.mode, command.target)
            except (CompanyNotFound, AmbiguousCompany) as exc:
                await send(bot, event, str(exc))
                return
        else:
            selection = await choose_company(bot, event, index, command.mode, cache.directory)
            if selection is None:
                return
            company, event = selection
        await run_game(bot, event, company, command.mode)
    except (EmptyBank, OSError, ValueError, sqlite3.Error) as exc:
        logger.warning(f"猜角色题库不可用：{exc}")
        await send(bot, event, "本地题库尚未就绪，请查看资源下载日志和数据目录。")
    except SEND_ERRORS:
        logger.warning("猜角色消息发送失败")
        with suppress(*SEND_ERRORS):
            await send(bot, event, "消息发送失败，本次会话已结束。")
    finally:
        _active_sessions.discard(key)
