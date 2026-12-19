import asyncio
from io import BytesIO
from random import Random

import pytest
from PIL import Image, ImageChops

from nonebot_plugin_galguess.galguess_data.models import Character, Question, Work
from nonebot_plugin_galguess.galguess_data.text import normalize_name, parse_guess
from nonebot_plugin_galguess.game import Guess, play_round
from nonebot_plugin_galguess.images import blurred, random_crop


@pytest.fixture
def question():
    return Question(
        Character("c1", "朝武芳乃", ("Yoshino Asatake", "芳乃"), "images/c1.png"),
        Work("v1", "千恋＊万花", "测试用作品简介"),
    )


@pytest.mark.parametrize("text", ["普通聊天", "朝武芳乃", " /朝武芳乃", "/", "/猜角色", "/   "])
def test_ignore_non_answers(text):
    assert parse_guess(text) is None


def test_exact_name_normalization():
    assert normalize_name("綾地 寧寧") == normalize_name("绫地宁宁")
    assert normalize_name("ＹＯＳＨＩＮＯ　ＡＳＡＴＡＫＥ") == normalize_name("Yoshino Asatake")
    assert parse_guess("/朝武芳乃") == "朝武芳乃"


async def test_total_deadline_does_not_reset(question):
    queue = asyncio.Queue()
    hints = []
    loop = asyncio.get_running_loop()

    async def hint(count):
        hints.append(count)

    start = loop.time()
    task = asyncio.create_task(play_round(question, queue, hint, deadline=start + 0.15))
    await asyncio.sleep(0.08)
    queue.put_nowait(Guess(2, "错误"))
    result = await asyncio.wait_for(task, 0.12)
    assert result.reason == "timeout"
    assert result.mistakes == 1
    assert hints == [1]


async def test_guesses_during_hint_are_queued(question):
    queue = asyncio.Queue()
    queue.put_nowait(Guess(2, "错误"))

    async def hint(count):
        queue.put_nowait(Guess(3, "朝武芳乃"))
        await asyncio.sleep(0.01)

    result = await play_round(
        question,
        queue,
        hint,
        deadline=asyncio.get_running_loop().time() + 1,
    )
    assert (result.reason, result.winner, result.mistakes) == ("correct", 3, 1)


def test_images_keep_real_crop_and_blur():
    original = Image.effect_noise((100, 120), 50).convert("RGB")
    changed = Image.open(BytesIO(blurred(original, 8)))
    assert changed.size == original.size
    assert ImageChops.difference(original, changed).getbbox()
    part = Image.open(BytesIO(random_crop(original, Random(3))))
    assert 25 <= part.width <= 50
    assert 30 <= part.height <= 60
    tiny = Image.new("RGB", (1, 1))
    assert Image.open(BytesIO(random_crop(tiny))).size == (1, 1)


@pytest.mark.parametrize(
    "name,answer,correct",
    [
        ("丛雨绫", "丛雨", True),
        ("丛雨绫", "雨绫", True),
        ("绫地宁宁", "宁宁", True),
        ("绫地宁宁", "地宁", True),
        ("绫地宁宁", "綾地", True),
        ("绫地宁宁", "绫", False),
        ("绫地宁宁", "绫地拧拧", False),
        ("丛雨绫", "从雨", False),
    ],
)
async def test_contiguous_name_fragments_need_two_characters_without_typos(name, answer, correct):
    question = Question(Character("c1", name, (), "image.png"), Work("v1", "作品", "简介"))
    queue = asyncio.Queue()
    queue.put_nowait(Guess(2, answer))

    async def hint(count):
        pass

    result = await play_round(
        question,
        queue,
        hint,
        deadline=asyncio.get_running_loop().time() + 1,
        max_guesses=1,
    )
    assert (result.reason == "correct") is correct


async def test_exact_single_character_alias_is_still_accepted():
    question = Question(Character("c1", "丛雨绫", ("绫",), "image.png"), Work("v1", "作品", "简介"))
    queue = asyncio.Queue()
    queue.put_nowait(Guess(2, "绫"))

    async def hint(count):
        raise AssertionError("精确别名不应判错")

    result = await play_round(question, queue, hint, deadline=asyncio.get_running_loop().time() + 1)
    assert result.reason == "correct"
