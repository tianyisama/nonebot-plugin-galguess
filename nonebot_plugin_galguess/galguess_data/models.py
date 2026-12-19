from dataclasses import dataclass


@dataclass(frozen=True)
class Work:
    id: str
    title: str
    summary: str


@dataclass(frozen=True)
class Character:
    id: str
    name: str
    aliases: tuple[str, ...]
    image_path: str


@dataclass(frozen=True)
class Question:
    character: Character
    work: Work
