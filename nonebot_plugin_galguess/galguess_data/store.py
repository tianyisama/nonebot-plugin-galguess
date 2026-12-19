import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .models import Character, Question, Work
from .names import merge_character_names

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS works (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    summary TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS characters (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    aliases TEXT NOT NULL,
    image_path TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS appearances (
    character_id TEXT NOT NULL REFERENCES characters(id),
    work_id TEXT NOT NULL REFERENCES works(id),
    PRIMARY KEY (character_id, work_id)
);
"""


class EmptyBank(Exception):
    pass


class Store:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.database = self.root / "questions.sqlite3"

    def initialize(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "images").mkdir(exist_ok=True)
        with closing(sqlite3.connect(self.database)) as db:
            db.executescript(SCHEMA)

    def save_work(
        self, work: Work, characters: list[Character], *, forced_names: dict[str, str] | None = None
    ) -> None:
        # 每部作品一次事务替换关联，更新中断时仍保留上一版可用题库。
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute(
                "INSERT INTO works VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                "title=excluded.title, summary=excluded.summary",
                (work.id, work.title, work.summary),
            )
            db.execute("DELETE FROM appearances WHERE work_id=?", (work.id,))
            for char in characters:
                old = db.execute(
                    "SELECT id,name,aliases,image_path FROM characters WHERE id=?", (char.id,)
                ).fetchone()
                previous = (
                    Character(old[0], old[1], tuple(json.loads(old[2])), old[3]) if old else None
                )
                char = merge_character_names(
                    char,
                    previous,
                    work_ids=(work.id,),
                    forced_name=(forced_names or {}).get(char.id),
                )
                db.execute(
                    "INSERT INTO characters VALUES (?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                    "name=excluded.name, aliases=excluded.aliases, image_path=excluded.image_path",
                    (
                        char.id,
                        char.name,
                        json.dumps(char.aliases, ensure_ascii=False),
                        char.image_path,
                    ),
                )
                db.execute("INSERT INTO appearances VALUES (?, ?)", (char.id, work.id))

    def candidates(
        self, limit: int = 30, work_ids: tuple[str, ...] | None = None
    ) -> list[Question]:
        if not self.database.is_file():
            raise EmptyBank("本地题库尚未同步")
        with closing(sqlite3.connect(f"{self.database.as_uri()}?mode=ro", uri=True)) as db:
            where = ""
            parameters = []
            if work_ids is not None:
                if not work_ids:
                    raise EmptyBank("该会社没有可用作品")
                where = "WHERE w.id IN (" + ",".join("?" for _ in work_ids) + ") "
                parameters.extend(work_ids)
            rows = db.execute(
                "SELECT c.id, c.name, c.aliases, c.image_path, w.id, w.title, w.summary "
                "FROM characters c JOIN appearances a ON a.character_id=c.id "
                "JOIN works w ON w.id=a.work_id " + where + "ORDER BY RANDOM() LIMIT ?",
                (*parameters, limit),
            ).fetchall()
        if not rows:
            raise EmptyBank("本地题库中没有可用角色")
        return [
            Question(
                merge_character_names(Character(a, b, tuple(json.loads(c)), d), work_ids=(e,)),
                Work(e, f, g),
            )
            for a, b, c, d, e, f, g in rows
        ]

    def image_path(self, question: Question) -> Path:
        path = (self.root / question.character.image_path).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError("题库图片路径超出数据目录")
        return path
