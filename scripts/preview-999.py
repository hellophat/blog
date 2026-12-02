"""Build a private, linked reading copy from the 999 transcript."""

import argparse
import asyncio
from collections import Counter, deque
from dataclasses import dataclass, field
from html import escape
import json
from pathlib import Path
import re
import sqlite3
import string
from textwrap import wrap
from urllib.parse import quote

from googletrans import Translator

CREDIT = "Bản chép kịch bản do NorseFTX biên soạn (2011, phiên bản 0.81)."
OUTPUT = Path(__file__).resolve().parents[1] / "private" / "999-preview"
BOOKMARK = r"(?:[a-z]+\d+[a-z0-9]*(?:\.[a-z0-9]+)*|[ab]bad)"
MARKER = re.compile(rf"^\s*\{{({BOOKMARK})\}}", re.I)
CHOICE = re.compile(rf'^\s*<(.*?)>\s*[-–]\s*["{{]({BOOKMARK}|&{{3}}[\w.]*)["}}]', re.I)
PROMPT = re.compile(r"^\s*\*?\s*<<(.+?)>>\s*$")
JUMP = re.compile(rf'"({BOOKMARK})"', re.I)
CONDITION = re.compile(r'\b(?:if|else|unless|otherwise)\b', re.I)
JUMP_CUE = re.compile(r"\b(?:if|to|return|continued|continue|quotation|braces)\b", re.I)
UNCONDITIONAL_JUMP = re.compile(r'(?:go\s+)?to\s+"|continued\s+in\s+"', re.I)
SEPARATOR = "ZXQ999QXZ"
SEPARATOR_PATTERN = re.compile(rf"\s*{SEPARATOR}\s*", re.I)
MAX_ENCODED_LENGTH = 5800
ENDINGS = {"bbad", "ced1", "abad", "aed0", "bed3", "aed1"}
# These destinations are printed with different IDs at their scene headings.
BOOKMARK_CORRECTIONS = {"m20a.e": "m20d.e", "a12d.b1f": "a21d.b1f", "a21b.a1": "a21b"}
OPERATING_ROOM_EXITS = {"a21d.b1a", "a21d.b1c"}
MARKDOWN_PUNCTUATION = re.compile(f"[{re.escape(string.punctuation)}]")
QUARTZ_CONTENT = OUTPUT / "quartz" / "content"
QUARTZ_GAME = QUARTZ_CONTENT / "game" / "Nine Hours, Nine Persons, Nine Doors"
TITLE_CATALOG = Path(__file__).with_name("999-scene-titles.tsv")


@dataclass
class Block:
    text: str
    target: str = ""


@dataclass
class Scene:
    id: str
    blocks: list[Block] = field(default_factory=list)
    next_id: str = ""


def read_title_catalog(scene_ids):
    titles = {}
    contents = set()
    for line in TITLE_CATALOG.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        scene_id, title, *markers = line.split("\t")
        titles[scene_id] = title
        if markers == ["*"]:
            contents.add(scene_id)
    untitled = set(scene_ids) - titles.keys()
    if untitled:
        raise ValueError("Thiếu tiêu đề cho các cảnh " + ", ".join(sorted(untitled)))
    return titles, contents


def transcript_blocks(lines):
    """Convert soft-wrapped text, choice menus and author cross-references."""
    paragraph = []

    def flush():
        if paragraph:
            block = Block(" ".join(paragraph))
            paragraph.clear()
            return block
        return None

    i = 0
    while i < len(lines):
        line = lines[i].strip()
        i += 1
        choice = CHOICE.match(line)
        prompt = PROMPT.match(line)
        jump = None
        bare_target = JUMP.fullmatch(line)
        if bare_target:
            bookmark = bare_target[1].lower()
            jump = Block("Tiếp tục", BOOKMARK_CORRECTIONS.get(bookmark, bookmark))
        elif line.startswith("(") or re.match(r"^\[If\b", line, re.I):
            statement = line
            while ")" not in statement and i < len(lines) and lines[i].strip() and not MARKER.match(lines[i]):
                statement += " " + lines[i].strip()
                i += 1
            target = JUMP.search(statement)
            if target and JUMP_CUE.search(statement):
                caption = re.sub(r"\s*,?\s*replac(?:e|ing)\b.*$", "", statement[1:], flags=re.I)
                caption = caption.strip(" )]")
                if not CONDITION.search(caption) and UNCONDITIONAL_JUMP.match(caption):
                    caption = "Tiếp tục"
                else:
                    caption = caption.replace(target[0], "").rstrip(" ,-)")
                bookmark = target[1].lower()
                jump = Block(caption or "Tiếp tục", BOOKMARK_CORRECTIONS.get(bookmark, bookmark))
            else:
                line = statement

        is_divider = bool(re.fullmatch(r"[=\-~&]{3,}", line))
        if not line or choice or prompt or jump or is_divider:
            block = flush()
            if block:
                yield block
            if choice:
                bookmark = choice[2].lower()
                yield Block(choice[1], BOOKMARK_CORRECTIONS.get(bookmark, bookmark))
                alternate = JUMP.search(line, choice.end())
                if alternate:
                    condition = line[choice.end():alternate.start()].strip(" ;-")
                    bookmark = alternate[1].lower()
                    yield Block(f"{choice[1]} ({condition})", BOOKMARK_CORRECTIONS.get(bookmark, bookmark))
            elif prompt:
                yield Block(prompt[1])
            elif jump:
                yield jump
        else:
            if paragraph and (line.startswith(("* ", "<")) or re.match(r"^[\w?][\w .?'’-]{0,32}:", line)):
                yield flush()
            paragraph.append(line)
    block = flush()
    if block:
        yield block


def read_scenes(path):
    source = path.read_text(encoding="utf-8-sig")
    body = source.split("\nGAME SCRIPT:\n", 1)[1].split("\n{End of script}", 1)[0]
    raw_scenes = []
    counts = Counter()
    for line in body.splitlines():
        marker = MARKER.match(line)
        if marker:
            bookmark = marker[1].lower()
            counts[bookmark] += 1
            scene_id = bookmark if counts[bookmark] == 1 else f"{bookmark}-lan-{counts[bookmark]}"
            raw_scenes.append((scene_id, []))
        elif raw_scenes:
            raw_scenes[-1][1].append(line)

    positions = {scene_id: index for index, (scene_id, _) in enumerate(raw_scenes)}
    scenes = []
    for scene_id, lines in raw_scenes:
        blocks = list(transcript_blocks(lines))
        if len(blocks) > 1 and blocks[-2].target and re.fullmatch(r"DOOR \d+", blocks[-1].text):
            blocks.pop()
        scene = Scene(scene_id)
        scenes.append(scene)
        # Put inline continuations after a conditional choice on a separate page.
        for i, block in enumerate(blocks):
            if block.target == "a12e" and scene_id in OPERATING_ROOM_EXITS:
                block.target = "a21e"
            if counts[block.target] > 1:
                occurrences = [block.target] + [
                    f"{block.target}-lan-{n}" for n in range(2, counts[block.target] + 1)
                ]
                block.target = min(
                    occurrences, key=lambda occurrence: abs(positions[occurrence] - positions[scene_id])
                )
            if i and blocks[i - 1].target and not block.target:
                previous = blocks[i - 1]
                if "continue below" in block.text.lower() or CONDITION.search(previous.text):
                    continuation = Scene(f"{scene_id}-tiep-{i}")
                    scene.next_id = continuation.id
                    scene = continuation
                    scenes.append(scene)
            scene.blocks.append(block)

    for scene, following in zip(scenes, scenes[1:]):
        game_over = any(block.text.upper() in {"BAD END", "END", "GAME OVER"} for block in scene.blocks[-4:])
        if (
            not scene.next_id
            and (not scene.blocks or not scene.blocks[-1].target)
            and following.id not in ENDINGS
            and not game_over
        ):
            scene.next_id = following.id
    return scenes, counts


def unique_text(scenes):
    # Translate in reading order first, including all targets of an offered choice.
    by_id = {scene.id: scene for scene in scenes}
    queue = deque([scenes[0].id])
    seen = set()
    text = {}
    while queue or len(seen) != len(scenes):
        scene_id = queue.popleft() if queue else next(key for key in by_id if key not in seen)
        if scene_id in seen or scene_id not in by_id:
            continue
        seen.add(scene_id)
        scene = by_id[scene_id]
        for block in scene.blocks:
            if block.text != "Tiếp tục":
                text[block.text] = None
        queue.extend(block.target for block in scene.blocks if block.target)
        if scene.next_id:
            queue.append(scene.next_id)
    return text


def batches(texts):
    batch = []
    length = 0
    for text in texts:
        size = len(quote(text)) + 22
        if batch and (length + size > MAX_ENCODED_LENGTH or len(batch) >= 35):
            yield batch
            batch = []
            length = 0
        batch.append(text)
        length += size
    if batch:
        yield batch


async def translate_batch(translator, batch):
    payload = f"\n\n{SEPARATOR}\n\n".join(batch)
    if len(batch) == 1 and len(quote(payload)) > MAX_ENCODED_LENGTH:
        chunks = wrap(payload, width=min(1500, len(payload) // 2))
        translated = []
        for chunk in chunks:
            translated.extend(await translate_batch(translator, [chunk]))
        return [(payload, " ".join(translation for _, translation in translated))]
    try:
        result = await translator.translate(payload, src="en", dest="vi")
    except Exception as error:
        if len(batch) == 1 or 'Unexpected status code "400"' not in str(error):
            raise
        translated = []
    else:
        translated = SEPARATOR_PATTERN.split(result.text.strip())
    if len(translated) == len(batch) and all(translated):
        return list(zip(batch, translated))
    if len(batch) == 1:
        raise RuntimeError("Google Translate trả về bản dịch trống.")
    middle = len(batch) // 2
    first = await translate_batch(translator, batch[:middle])
    second = await translate_batch(translator, batch[middle:])
    return first + second


async def translate_missing(db, missing, limit):
    pending = list(batches(missing))
    if limit is not None:
        pending = pending[:limit]
    async with Translator(raise_exception=True) as translator:
        for offset in range(0, len(pending), 3):
            window = pending[offset:offset + 3]
            results = await asyncio.gather(
                *(translate_batch(translator, batch) for batch in window), return_exceptions=True
            )
            for result in results:
                if not isinstance(result, BaseException):
                    db.executemany("INSERT OR REPLACE INTO translations VALUES (?, ?)", result)
            db.commit()
            for result in results:
                if isinstance(result, BaseException):
                    raise result
            completed = offset + len(window)
            if completed % 30 == 0 or completed == len(pending):
                print(f"Đã lưu {completed}/{len(pending)} lượt dịch.", flush=True)


def html_page(title, body):
    return f"""<!doctype html>
<html lang="vi">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<style>
body {{ font: 1.05rem/1.55 system-ui,sans-serif; max-width: 45rem; padding: 0 1.15rem; margin: 2rem auto; }}
small,.en {{ color: #555; }} .pair {{ margin: 1em 0; }} a {{ color: #27597a; }} li {{ margin: .5rem 0; }}
</style>
<main><h1>{escape(title)}</h1>
<small>{escape(CREDIT)}</small>
{body}
</main></html>
"""


def markdown_text(text):
    return MARKDOWN_PUNCTUATION.sub(lambda match: "\\" + match[0], text)


def write_markdown(path, title, parts, *, unlisted=False):
    frontmatter = f"title: {json.dumps(title, ensure_ascii=False)}\n"
    if unlisted:
        frontmatter += "unlisted: true\n"
    path.write_text(
        f"---\n{frontmatter}---\n\n"
        + "\n\n".join([CREDIT, *parts])
        + "\n",
        encoding="utf-8",
    )


def write_preview(scenes, translated, titles, listed):
    ids = {scene.id for scene in scenes}
    missing_targets = Counter()
    QUARTZ_GAME.mkdir(parents=True, exist_ok=True)
    for scene in scenes:
        title = titles[scene.id]
        parts = []
        markdown = []
        for block in scene.blocks:
            english = escape(block.text)
            translation = translated.get(block.text, "")
            vietnamese = escape(translation)
            pair = markdown_text(block.text)
            if translation:
                pair += "\\\n" + markdown_text(translation)
            if block.target:
                label = english
                if vietnamese and vietnamese != english:
                    label = f'<span lang="en">{english}</span><br>{vietnamese}'
                if block.target in ids:
                    parts.append(f'<p><a href="{block.target}.html">{label}</a></p>')
                    if translation and translation != block.text:
                        label = markdown_text(translation)
                        markdown.append(f"{markdown_text(block.text)}\\\n[{label}](./{block.target})")
                    else:
                        markdown.append(f"[{markdown_text(block.text)}](./{block.target})")
                else:
                    missing_targets[block.target] += 1
                    note = f"Tệp nguồn thiếu mốc {escape(block.target)}"
                    parts.append(f"<p>{label} <small>({note})</small></p>")
                    markdown.append(f"{pair} (Tệp nguồn thiếu mốc `{block.target}`)")
            else:
                vietnamese_line = f"<br>{vietnamese}" if vietnamese else ""
                parts.append(
                    f'<p class="pair"><span class="en" lang="en">{english}</span>{vietnamese_line}</p>'
                )
                markdown.append(pair)
        if scene.next_id:
            parts.append(f'<p><a href="{scene.next_id}.html">Tiếp tục</a></p>')
            markdown.append(f"[Tiếp tục](./{scene.next_id})")
        parts.append('<p><a href="index.html">Về trang giới thiệu</a></p>')
        markdown.append("[Về trang giới thiệu](./index)")
        (OUTPUT / f"{scene.id}.html").write_text(html_page(title, "\n".join(parts)), encoding="utf-8")
        write_markdown(
            QUARTZ_GAME / f"{scene.id}.md", title, markdown, unlisted=scene.id not in listed
        )

    start = scenes[0].id
    contents = {
        scene.id: f'<li><a href="{scene.id}.html">{escape(titles[scene.id])}</a></li>'
        for scene in scenes
    }
    main_contents = "".join(
        entry for scene_id, entry in contents.items() if scene_id in listed
    )
    full_contents = "".join(contents.values())
    full_markdown = "\n".join(
        f"1. [{markdown_text(titles[scene.id])}](./{scene.id})" for scene in scenes
    )
    full_label = f"Mục lục đầy đủ · {len(scenes)} cảnh (có tiết lộ nội dung)"
    start_link = f'<p><a href="{start}.html">Bắt đầu đọc</a></p>'
    introduction = "Khi có điều kiện, chọn dòng khớp với các lựa chọn bạn đã thực hiện."
    (OUTPUT / "index.html").write_text(
        html_page(
            "Nine Hours, Nine Persons, Nine Doors",
            f"<p>{introduction}</p>{start_link}"
            "<details><summary>Mục lục cảnh chính</summary>"
            f"<ol>{main_contents}</ol></details>"
            f"<details><summary>{full_label}</summary><ol>{full_contents}</ol></details>",
        ),
        encoding="utf-8",
    )
    write_markdown(
        QUARTZ_GAME / "index.md",
        "Nine Hours, Nine Persons, Nine Doors",
        [
            introduction,
            f"[Bắt đầu đọc](./{start})",
            f"<details>\n<summary>{full_label}</summary>\n\n{full_markdown}\n\n</details>",
        ],
    )
    write_markdown(
        QUARTZ_CONTENT / "index.md",
        "Bản đọc 999 cục bộ",
        ["[[game/Nine Hours, Nine Persons, Nine Doors/index|Nine Hours, Nine Persons, Nine Doors]]"],
    )
    if missing_targets:
        print("Mốc đích còn thiếu trong nguồn:", ", ".join(sorted(missing_targets)))
    print(f"Đã tạo {len(scenes)} trang cảnh ở {OUTPUT}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--max-batches", type=int)
    args = parser.parse_args()
    scenes, counts = read_scenes(args.source)
    if not scenes:
        parser.error("Không thấy mốc cảnh nào.")
    titles, listed = read_title_catalog(scene.id for scene in scenes)
    repeated = [marker for marker, count in counts.items() if count > 1]
    if repeated:
        print("Mốc lặp trong nguồn, đã tách thành các trang riêng:", ", ".join(repeated))
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(OUTPUT / "translations.sqlite3", timeout=30) as db:
        db.execute("CREATE TABLE IF NOT EXISTS translations (source TEXT PRIMARY KEY, text TEXT NOT NULL)")
        texts = unique_text(scenes)
        translated = dict(db.execute("SELECT source, text FROM translations"))
        missing = [text for text in texts if text not in translated]
        try:
            if missing and not args.prepare_only:
                asyncio.run(translate_missing(db, missing, args.max_batches))
        finally:
            translated = dict(db.execute("SELECT source, text FROM translations"))
            write_preview(scenes, translated, titles, listed)
            count = sum(text in translated for text in texts)
            print(f"Đã dịch {count}/{len(texts)} đoạn duy nhất.")


if __name__ == "__main__":
    main()
