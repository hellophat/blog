import argparse
import asyncio
from pathlib import Path
import re
import string

from googletrans import Translator


MARKDOWN_PUNCTUATION = re.compile(f"[{re.escape(string.punctuation)}]")
MAX_PARAGRAPH_LENGTH = 15_000
SOURCE_CREDIT = "Bản chép kịch bản do **NorseFTX** biên soạn (2011, phiên bản 0.81)."


def markdown_text(text):
    escaped = MARKDOWN_PUNCTUATION.sub(lambda match: "\\" + match[0], text)
    return "\\\n".join(escaped.splitlines())


async def translate_scene(source):
    if not source.strip():
        raise ValueError("Tệp cảnh trống.")

    paragraphs = re.split(r"\n(?:[^\S\n]*\n)+", source.strip())
    unique_paragraphs = list(dict.fromkeys(paragraphs))
    if any(len(paragraph) > MAX_PARAGRAPH_LENGTH for paragraph in unique_paragraphs):
        raise ValueError("Hãy chia đoạn dài hơn 15.000 ký tự thành các đoạn ngắn hơn.")

    async with Translator(raise_exception=True) as translator:
        results = await translator.translate(unique_paragraphs, src="en", dest="vi")

    translations = [result.text.strip() for result in results]
    if len(translations) != len(unique_paragraphs) or not all(translations):
        raise ValueError("Google Translate trả về bản dịch thiếu hoặc trống.")

    translated = dict(zip(unique_paragraphs, translations))
    return "\n\n".join(
        markdown_text(paragraph) + "\\\n" + markdown_text(translated[paragraph])
        for paragraph in paragraphs
    )


def main():
    parser = argparse.ArgumentParser(description="Dịch một cảnh từ tiếng Anh sang tiếng Việt.")
    parser.add_argument("scene", type=Path, help="tệp văn bản UTF-8 của cảnh")
    args = parser.parse_args()
    try:
        source = args.scene.read_text(encoding="utf-8-sig")
        markdown = asyncio.run(translate_scene(source))
    except Exception as error:
        parser.exit(1, f"Không thể dịch cảnh ({type(error).__name__}): {error}\n")
    print(SOURCE_CREDIT, markdown, sep="\n\n")


if __name__ == "__main__":
    main()
