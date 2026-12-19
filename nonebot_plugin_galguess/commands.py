from dataclasses import dataclass

from .galguess_data.companies import Mode


@dataclass(frozen=True)
class StartCommand:
    mode: Mode
    target: str


def parse_start(text: str) -> StartCommand | None:
    text = text.strip()
    for prefix, mode in (("/猜小众角色", "niche"), ("/猜角色", "normal")):
        if text.startswith(prefix):
            return StartCommand(mode, text[len(prefix) :].strip())
    return None


def selection_target(text: str, mode: Mode) -> str | None:
    text = text.strip()
    command = parse_start(text)
    if command:
        return command.target if command.mode == mode and command.target else None
    if text.startswith("/") and text[1:].strip():
        return text[1:].strip()
    return None
