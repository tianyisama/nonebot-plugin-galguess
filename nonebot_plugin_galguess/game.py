import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from .galguess_data.models import Question
from .galguess_data.text import normalize_name


@dataclass(frozen=True)
class Guess:
    user_id: str | int
    name: str
    context: object | None = None


@dataclass(frozen=True)
class Outcome:
    reason: Literal["correct", "limit", "timeout", "error"]
    mistakes: int
    winner: str | int | None = None


async def play_round(
    question: Question,
    queue: asyncio.Queue[Guess],
    send_hint: Callable[[int], Awaitable[None]],
    *,
    deadline: float,
    max_guesses: int = 5,
    on_guess: Callable[[Guess], None] | None = None,
) -> Outcome:
    names = {normalize_name(x) for x in (question.character.name, *question.character.aliases)}
    names.discard("")
    mistakes = 0
    loop = asyncio.get_running_loop()
    while mistakes < max_guesses:
        remaining = deadline - loop.time()
        if remaining <= 0:
            return Outcome("timeout", mistakes)
        try:
            guess = await asyncio.wait_for(queue.get(), remaining)
        except asyncio.TimeoutError:
            return Outcome("timeout", mistakes)
        if on_guess:
            on_guess(guess)
        answer = normalize_name(guess.name)
        # 一字名或别名可精确命中；模糊片段至少包含两个有效字符。
        if answer in names or (len(answer) >= 2 and any(answer in name for name in names)):
            return Outcome("correct", mistakes, guess.user_id)
        mistakes += 1
        remaining = deadline - loop.time()
        if remaining <= 0:
            return Outcome("timeout", mistakes)
        try:
            await asyncio.wait_for(send_hint(mistakes), remaining)
        except asyncio.TimeoutError:
            return Outcome("timeout", mistakes)
    return Outcome("limit", mistakes)
