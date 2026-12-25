"""Split a long text into chunks without cutting a sentence.

For English and Japanese.  Sentences are packed into chunks up to a
target size; one that is longer than the target becomes a chunk of its
own.  When it is unclear whether a sentence has ended ("Dr. Smith",
``「はい。」と答えた``), the text is kept together: a longer chunk does
less harm than half a sentence.

A chunk is always an exact slice of the input, except that surrounding
white space is dropped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Roughly the same number of tokens in either language.
DEFAULT_SIZE_JAPANESE = 500
DEFAULT_SIZE_OTHER = 1500
# The default hard limit: a multiple of the target size, up to what one
# embedding input may carry.
DEFAULT_MAX_FACTOR = 4
DEFAULT_MAX_SIZE = 32_000

_KANA_KANJI = re.compile(r"[\u3041-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uff66-\uff9f]")
_LETTER = re.compile(r"[^\W\d_]")

# A sentence end: the marks, then any closing quotes or brackets.
_CLOSERS = "」』）】〉》〕］｝”’\"')\\]}"
_END = re.compile(rf"([。．！？｡.!?]+)([{_CLOSERS}]*)")
_BRACKETS = {"「": "」", "『": "』", "（": "）", "(": ")", "【": "】", "〈": "〉"}
_CLOSING = {close: open_ for open_, close in _BRACKETS.items()}

# Words whose final period does not end a sentence.
_ABBREVIATIONS = frozenset(
    "mr mrs ms dr prof rev gen col sgt capt sr jr st mt vs etc cf al e.g i.e "
    "approx dept est fig figs eq eqs sec ch vol pp ed eds ref refs inc ltd co "
    "corp bros a.m p.m ph.d jan feb mar apr jun jul aug sep sept oct nov dec".split()
)
_NOT_SPACE = re.compile(r"\S")
_LAST_WORD = re.compile(r"[^\s(\[\"'“‘]+$")

_HEADING = re.compile(r"[ \t]*#{1,6}[ \t]")
# A line that starts a list item, a quotation, a table row or a code fence.
_ITEM = re.compile(
    r"[ \t]*(?:[-*+•・●○■□◆◇▪※>|]|```|~~~"
    r"|\d{1,3}[.)．）、][ \t]?|[(（]\d{1,3}[)）]|[①-⑳]|第\d+[条章節項])"
)
_BLANK_LINES = re.compile(r"\n[ \t\u3000]*(?:\n[ \t\u3000]*)+")


class OversizeTextError(ValueError):
    """A passage without a sentence end is longer than the hard limit."""

    def __init__(self, line: int, length: int, limit: int) -> None:
        super().__init__(
            f"The passage at line {line} runs for {length} characters without "
            f"a sentence end or a line break; the limit is {limit}."
        )
        self.line = line
        self.length = length


@dataclass(frozen=True)
class Chunk:
    text: str
    # True when the chunk begins or ends inside a sentence.  Only
    # possible with ``split_oversize``.
    cut: bool = False


@dataclass(frozen=True)
class _Unit:
    start: int
    end: int
    heading: bool = False
    cut: bool = False


def default_size(text: str) -> int:
    """The target size for ``text``, by its main script."""
    japanese = len(_KANA_KANJI.findall(text))
    letters = len(_LETTER.findall(text))
    return DEFAULT_SIZE_JAPANESE if japanese * 3 >= letters else DEFAULT_SIZE_OTHER


def _blocks(text: str) -> list[tuple[int, int, bool]]:
    """(start, end, heading) of each paragraph, heading and list item.

    A single line break inside a paragraph is only a wrapped line.
    """
    blocks: list[tuple[int, int, bool]] = []

    def add(start: int, end: int, heading: bool = False) -> None:
        if text[start:end].strip():
            blocks.append((start, end, heading))

    position = 0
    gaps = [(m.start(), m.end()) for m in _BLANK_LINES.finditer(text)]
    for gap_start, gap_end in [*gaps, (len(text), len(text))]:
        block = line = position
        while line < gap_start:
            newline = text.find("\n", line, gap_start)
            line_end = gap_start if newline < 0 else newline + 1
            if _HEADING.match(text, line, line_end):
                add(block, line)
                add(line, line_end, True)
                block = line_end
            elif _ITEM.match(text, line, line_end):
                add(block, line)
                block = line
            line = line_end
        add(block, gap_start)
        position = gap_end
    return blocks


def _ends_sentence(text: str, start: int, match: re.Match[str], end: int) -> bool:
    marks, closers = match.group(1), match.group(2)
    after = match.end()
    if after >= end:
        return True
    following = text[after]
    next_match = _NOT_SPACE.search(text, after, end)
    if next_match is None:
        return True
    rest = text[next_match.start() : next_match.start() + 2]

    if marks[-1] in "。．！？｡" or (marks[-1] in "!?" and _KANA_KANJI.match(following)):
        if marks[-1] == "．" and following.isdigit():
            return False
        if following in "、，,":
            return False
        # 「はい。」と答えた / すごい！と思った: the sentence goes on.
        if closers and re.match(r"[ぁ-ん]", following):
            return False
        return not (marks[-1] in "！？!?" and re.match(r"と|って", rest))

    if not following.isspace():
        return False
    if rest[0].islower():
        return False
    if marks == ".":
        word_match = _LAST_WORD.search(
            text, max(start, match.start() - 40), match.start()
        )
        word = word_match.group(0) if word_match else ""
        # Initials ("J. Smith", "U.S. Army") and abbreviations.
        if re.fullmatch(r"(?:[A-Za-z]\.)*[A-Za-z]", word):
            return word == "I"
        if word.lower() in _ABBREVIATIONS:
            return False
        if word.lower() in {"no", "nos", "p", "art"} and rest[0].isdigit():
            return False
        # "1. Introduction"
        if word.isdigit() and not text[start : match.start() - len(word)].strip():
            return False
    return True


def _sentences(
    text: str, start: int, end: int, *, inside_brackets: bool = False
) -> list[tuple[int, int]]:
    """The sentences of one block.

    A bracketed passage stays with the sentence around it unless
    ``inside_brackets``.
    """
    spans: list[tuple[int, int]] = []
    open_brackets: list[str] = []
    sentence = scanned = start
    for match in _END.finditer(text, start, end):
        if match.start() < sentence:
            continue
        if not inside_brackets:
            for char in text[scanned : match.end()]:
                if char in _BRACKETS:
                    open_brackets.append(char)
                elif char in _CLOSING and _CLOSING[char] in open_brackets:
                    while open_brackets.pop() != _CLOSING[char]:
                        pass
            scanned = match.end()
            if open_brackets:
                continue
        if _ends_sentence(text, sentence, match, end):
            spans.append((sentence, match.end()))
            sentence = match.end()
    if text[sentence:end].strip():
        spans.append((sentence, end))
    return spans


def _lines(text: str, start: int, end: int) -> list[tuple[int, int]]:
    spans = []
    while start < end:
        newline = text.find("\n", start, end)
        stop = end if newline < 0 else newline + 1
        if text[start:stop].strip():
            spans.append((start, stop))
        start = stop
    return spans


def _trim(text: str, start: int, end: int) -> tuple[int, int]:
    piece = text[start:end]
    return end - len(piece.lstrip()), start + len(piece.rstrip())


def _cut(text: str, start: int, end: int, size: int) -> list[_Unit]:
    """Cut a passage that has no sentence end, at a comma or space if any."""
    units = []
    while end - start > size:
        window = text[start : start + size]
        at = max(window.rfind(mark) for mark in ("、", "，", ", ", " ", "\u3000"))
        stop = start + (at + 1 if at >= size // 2 else size)
        if text[start:stop].strip():
            units.append(_Unit(*_trim(text, start, stop), cut=True))
        start = stop
    if text[start:end].strip():
        units.append(_Unit(*_trim(text, start, end), cut=True))
    return units


def _units(text: str, size: int, max_size: int, split_oversize: bool) -> list[_Unit]:
    units: list[_Unit] = []
    for block_start, block_end, heading in _blocks(text):
        spans = _sentences(text, block_start, block_end)
        # A passage over the target may be a long quotation or lines
        # without punctuation (a log, a table): look closer.
        for finer in (
            lambda s, e: _sentences(text, s, e, inside_brackets=True),
            lambda s, e: _lines(text, s, e),
        ):
            spans = [
                part
                for s, e in spans
                for part in (finer(s, e) if e - s > size else [(s, e)])
            ]
        for span_start, span_end in spans:
            start, end = _trim(text, span_start, span_end)
            if end - start <= max_size:
                units.append(_Unit(start, end, heading))
            elif split_oversize:
                units.extend(_cut(text, start, end, size))
            else:
                line = text.count("\n", 0, start) + 1
                raise OversizeTextError(line, end - start, max_size)
    return units


def chunk_text(
    text: str,
    *,
    size: int | None = None,
    max_size: int | None = None,
    overlap_sentences: int = 1,
    split_oversize: bool = False,
) -> list[Chunk]:
    """Split ``text`` into chunks of about ``size`` characters.

    ``size`` is a target: a sentence longer than it is kept whole, up to
    ``max_size``.  A longer passage raises :class:`OversizeTextError`, or
    is cut when ``split_oversize`` is set.  Each chunk repeats up to
    ``overlap_sentences`` sentences of the one before, as far as they fit.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if size is None:
        size = min(default_size(text), max_size or DEFAULT_MAX_SIZE)
    if max_size is None:
        max_size = max(size, min(size * DEFAULT_MAX_FACTOR, DEFAULT_MAX_SIZE))
    if size < 1 or max_size < size or overlap_sentences < 0:
        raise ValueError("size must be positive and not above max_size")

    chunks: list[Chunk] = []
    current: list[_Unit] = []

    def close() -> None:
        chunks.append(
            Chunk(
                text[current[0].start : current[-1].end],
                any(unit.cut for unit in current),
            )
        )

    for unit in _units(text, size, max_size, split_oversize):
        if current and unit.end - current[0].start > size:
            # A heading belongs with what follows it.
            carried: list[_Unit] = []
            while len(current) > 1 and current[-1].heading:
                carried.insert(0, current.pop())
            if not all(item.heading for item in current):
                close()
                if not carried:
                    for item in reversed(current[-overlap_sentences or len(current) :]):
                        if (
                            item.heading
                            or item.cut
                            or unit.cut
                            or len(carried) + 1 == len(current)
                            or unit.end - item.start > size
                        ):
                            break
                        carried.insert(0, item)
                current = carried
            else:
                current += carried
            if current and unit.end - current[0].start > max_size:
                # Even a heading may not push a chunk over the limit.
                close()
                current = []
        current.append(unit)
    if current:
        close()
    return chunks
