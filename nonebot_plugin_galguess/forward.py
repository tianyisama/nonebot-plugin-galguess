import asyncio

from nonebot import logger
from nonebot.adapters import Bot, Event
from nonebot.exception import ActionFailed, NetworkError
from nonebot_plugin_alconna import UniMessage
from nonebot_plugin_alconna.uniseg import CustomNode, Reference, SerializeFailed

from galguess_data.models import Question
from galguess_data.text import plain_summary

from .context import is_qq_official
from .game import Outcome


def forward_nodes(
    bot_id: int,
    question: Question,
    original: bytes,
    outcome: Outcome,
    max_guesses: int,
    summary_length: int,
) -> list[dict]:
    from nonebot.adapters.onebot.v11 import Message, MessageSegment

    if outcome.reason == "correct":
        prefix = MessageSegment.at(outcome.winner) + " 猜对了！\n"
    elif outcome.reason == "limit":
        prefix = Message(f"已累计猜错 {max_guesses} 次，公布谜底！\n")
    elif outcome.reason == "timeout":
        prefix = Message("本局时间到，公布谜底！\n")
    else:
        prefix = Message("本局已结束，公布谜底！\n")
    answer = (
        prefix
        + MessageSegment.text(
            f"角色：{question.character.name}\n出自作品：{question.work.title}\n",
        )
        + MessageSegment.image(original)
    )
    summary = plain_summary(question.work.summary) or "暂无作品简介。"
    if len(summary) > summary_length:
        summary = summary[:summary_length] + "…"
    introduction = Message(
        MessageSegment.text(
            f"作品简介：{summary}\nhttps://vndb.org/{question.work.id}",
        )
    )
    nodes = []
    for content in (answer, introduction):
        nodes.append(
            {
                "type": "node",
                "data": {
                    "user_id": str(bot_id),
                    "nickname": "猜角色谜底",
                    "uin": bot_id,
                    "name": "猜角色谜底",
                    "content": [
                        {
                            "type": segment.type,
                            "data": {
                                key: value
                                for key, value in segment.data.items()
                                if value is not None
                            },
                        }
                        for segment in content
                    ],
                },
            }
        )
    return nodes


async def reveal(
    bot: Bot,
    event: Event,
    question: Question,
    original: bytes,
    outcome: Outcome,
    *,
    max_guesses: int,
    summary_length: int,
    send_timeout: float,
    mode="normal",
    company_number: int = 1,
    data_dir=None,
) -> None:
    if is_qq_official(bot, event):
        from .qq import ending_keyboard, escape, materials

        summary = plain_summary(question.work.summary) or "暂无作品简介。"
        if len(summary) > summary_length:
            summary = summary[:summary_length] + "…"
        detail = "\n".join("> " + escape(line) for line in summary.splitlines())
        text = (
            f"# {escape(question.character.name)}\n\n{outcome_text(outcome, max_guesses)}\n\n"
            f"## 出自作品：{escape(question.work.title)}\n\n{detail}"
        )
        await asyncio.wait_for(
            materials(data_dir, bot).send(
                bot,
                event,
                [original],
                text,
                ending_keyboard(mode, company_number, question.work.id),
            ),
            send_timeout,
        )
        return
    if bot.adapter.get_name() != "OneBot V11":
        await reveal_universal(
            bot,
            event,
            question,
            original,
            outcome,
            max_guesses,
            summary_length,
            send_timeout,
        )
        return
    from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageSegment

    nodes = forward_nodes(
        int(bot.self_id), question, original, outcome, max_guesses, summary_length
    )
    if isinstance(event, GroupMessageEvent):
        action, target = "send_group_forward_msg", {"group_id": event.group_id}
    else:
        action, target = "send_private_forward_msg", {"user_id": event.user_id}
    try:
        await asyncio.wait_for(bot.call_api(action, messages=nodes, **target), send_timeout)
    except (ActionFailed, NetworkError, asyncio.TimeoutError):
        logger.exception("猜角色合并转发发送失败")
        brief = Message(
            MessageSegment.text(
                f"合并转发未能发送，公布谜底：\n角色：{question.character.name}\n"
                f"出自作品：{question.work.title}\nhttps://vndb.org/{question.work.id}",
            )
        )
        try:
            await asyncio.wait_for(
                bot.send(event, MessageSegment.image(original) + brief), send_timeout
            )
        except (ActionFailed, NetworkError, asyncio.TimeoutError):
            await asyncio.wait_for(bot.send(event, brief), send_timeout)


def outcome_text(outcome: Outcome, max_guesses: int) -> str:
    if outcome.reason == "correct":
        return "猜对了！"
    if outcome.reason == "limit":
        return f"已累计猜错 {max_guesses} 次，公布谜底！"
    if outcome.reason == "timeout":
        return "本局时间到，公布谜底！"
    return "本局已结束，公布谜底！"


async def reveal_universal(
    bot: Bot,
    event: Event,
    question: Question,
    original: bytes,
    outcome: Outcome,
    max_guesses: int,
    summary_length: int,
    send_timeout: float,
) -> None:
    prefix = UniMessage(outcome_text(outcome, max_guesses) + "\n")
    if outcome.winner is not None:
        prefix = UniMessage.at(str(outcome.winner)) + " " + prefix
    brief = (
        f"角色：{question.character.name}\n出自作品：{question.work.title}\n"
        f"https://vndb.org/{question.work.id}"
    )
    answer = prefix + brief + UniMessage.image(raw=original)
    summary = plain_summary(question.work.summary) or "暂无作品简介。"
    if len(summary) > summary_length:
        summary = summary[:summary_length] + "…"
    introduction = UniMessage(f"作品简介：{summary}\nhttps://vndb.org/{question.work.id}")
    nodes = [CustomNode(bot.self_id, "猜角色谜底", content) for content in (answer, introduction)]
    try:
        await asyncio.wait_for(
            UniMessage(Reference(nodes=nodes)).send(event, bot, fallback=False),
            send_timeout,
        )
        return
    except (SerializeFailed, NotImplementedError, ActionFailed, NetworkError, asyncio.TimeoutError):
        pass
    # 禁止通用消息把不支持的合并转发展开为长简介，回退只包含原图、简短谜底和链接。
    try:
        await asyncio.wait_for(answer.send(event, bot, fallback=False), send_timeout)
    except (SerializeFailed, ActionFailed, NetworkError, asyncio.TimeoutError):
        await asyncio.wait_for((prefix + brief).send(event, bot), send_timeout)
