import argparse
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from PIL import Image

from .store import Store


def verify(root: Path) -> dict:
    results = {}
    for name in ("catalog.sqlite3", "questions.sqlite3"):
        with closing(
            sqlite3.connect(f"{(root / name).resolve().as_uri()}?mode=ro", uri=True)
        ) as db:
            integrity = db.execute("PRAGMA integrity_check").fetchall()
            if integrity != [("ok",)]:
                raise ValueError(f"SQLite 完整性检查失败：{name}")
            if db.execute("PRAGMA foreign_key_check").fetchall():
                raise ValueError(f"角色/作品关联检查失败：{name}")
        results[name] = "ok"
    with closing(sqlite3.connect(root / "catalog.sqlite3")) as db:
        dimensions = {
            row[0][2:] + ".jpg": (int(row[1]), int(row[2]))
            for row in db.execute("SELECT id,width,height FROM vndb_images WHERE id LIKE 'ch%'")
        }
        referenced = {
            row[0]
            for row in db.execute(
                "SELECT DISTINCT image FROM vndb_chars WHERE image IS NOT NULL",
            )
        }
    files = list((root / "images/vndb/ch").rglob("*.jpg"))
    available = {"ch" + path.stem for path in files}
    missing = sorted(referenced - available)
    errors, checked = [], 0

    def inspect(path: Path):
        try:
            with Image.open(path) as image:
                image.load()
                expected = dimensions.get(path.name)
                if expected and image.size != expected:
                    return [str(path.relative_to(root)), f"尺寸 {image.size} != {expected}"]
        except (OSError, ValueError) as exc:
            return [str(path.relative_to(root)), str(exc)]
        return None

    with ThreadPoolExecutor(max_workers=8) as workers:
        for error in workers.map(inspect, files):
            checked += 1
            if error:
                errors.append(error)
            if checked % 20000 == 0:
                print(f"图片解码校验 {checked:,}/{len(files):,}，异常 {len(errors)}", flush=True)
    store = Store(root)
    samples = store.candidates(30)
    for question in samples:
        if not store.image_path(question).is_file() or not question.character.aliases:
            raise ValueError("抽题检查发现图片或角色别名缺失")
    results.update(
        image_files_checked=checked,
        image_decode_errors=errors,
        missing_referenced_images=missing,
        local_draw_samples=len(samples),
    )
    (root / "verification.json").write_text(
        json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    if errors or missing:
        raise ValueError(f"图片校验异常：{len(errors)} 张解码异常，{len(missing)} 张缺失")
    print("全量校验完成：" + json.dumps(results, ensure_ascii=False), flush=True)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="校验完整离线角色题库与全部角色图片")
    parser.add_argument("--data-dir", type=Path, default=Path("data/galguess"))
    verify(parser.parse_args().data_dir.resolve())
