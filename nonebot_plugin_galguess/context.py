from nonebot.adapters import Bot, Event
from nonebot_plugin_alconna.uniseg import get_target


def session_key(event: Event, bot: Bot) -> tuple:
    target = get_target(event, bot)
    adapter = str(target.adapter)
    # OpenID 在 QQ 应用间不同；普通平台的稳定群号允许多个机器人共同占用同一局。
    namespace = bot.self_id if bot and bot.adapter.get_name() == "QQ" else ""
    return (
        str(target.scope),
        adapter,
        namespace,
        "private" if target.private else "group",
        target.parent_id,
        target.id,
    )


def same_place(origin: Event, incoming: Event, bot: Bot) -> bool:
    return session_key(origin, bot) == session_key(incoming, bot)


def is_private(event: Event, bot: Bot) -> bool:
    return get_target(event, bot).private


def is_qq_official(bot: Bot, event: Event) -> bool:
    if bot.adapter.get_name() != "QQ":
        return False
    from nonebot.adapters.qq.event import C2CMessageCreateEvent, GroupMessageCreateEvent

    return isinstance(event, (C2CMessageCreateEvent, GroupMessageCreateEvent))
