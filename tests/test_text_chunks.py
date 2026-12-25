"""uagent.text_chunks: sentences in English and Japanese stay whole."""

from __future__ import annotations

import re

import pytest

from uagent.text_chunks import OversizeTextError, chunk_text, default_size


def _sentences(text):
    """Every sentence as a chunk of its own."""
    return [
        c.text for c in chunk_text(text, size=1, max_size=1000, overlap_sentences=0)
    ]


def _texts(text, **options):
    return [chunk.text for chunk in chunk_text(text, **options)]


@pytest.mark.parametrize(
    "sentences",
    [
        ["He left.", "Why?", "No idea!", "The end."],
        ["Dr. Smith met J. R. Jones at 3.5 p.m. in the U.S. Army base.", "He left."],
        ["See Fig. 2 and No. 5, e.g. this one.", "It works."],
        ['"No idea," she said.', '"Really?" he asked.', '"Yes."', "Then he left."],
        ["It was I.", "It grew in 2020.", "Then it fell."],
        ["Visit example.com today.", "Use v1.2.3 now."],
    ],
)
def test_english_sentences(sentences):
    assert _sentences(" ".join(sentences)) == sentences


@pytest.mark.parametrize(
    "sentences",
    [
        ["一文目です。", "二文目ですか？", "三文目！", "終わり"],
        ["彼は「はい。」と答えた。", "次の文です。"],
        ["すごい！と思った。", "本当？って聞いた。", "次です。"],
        ["値は３．５です。", "Python 3.12を使います。", "次です。"],
        ["「終わりです。」", "次へ進みます。"],
        ["空白のない英語混じりOK!", "次の文です。"],
    ],
)
def test_japanese_sentences(sentences):
    assert _sentences("".join(sentences)) == sentences


def test_a_bracketed_passage_stays_in_its_sentence_when_it_fits():
    text = "彼は「はい。わかりました。」と答えた。次です。"
    assert _texts(text, size=20, overlap_sentences=0) == [
        "彼は「はい。わかりました。」と答えた。",
        "次です。",
    ]


def test_a_wrapped_line_is_not_a_boundary():
    text = "This line is\nwrapped here. Next one.\n\n本文は折り返し\nています。次です。"
    assert _texts(text, size=30, overlap_sentences=0) == [
        "This line is\nwrapped here.",
        "Next one.\n\n本文は折り返し\nています。次です。",
    ]


def test_list_items_and_lines_without_punctuation_are_boundaries():
    assert _sentences("- one\n- two\n1. Three\n・四") == [
        "- one",
        "- two",
        "1. Three",
        "・四",
    ]
    log = "\n".join(f"line {i} ok" for i in range(6))
    assert _texts(log, size=22, overlap_sentences=0) == [
        "line 0 ok\nline 1 ok",
        "line 2 ok\nline 3 ok",
        "line 4 ok\nline 5 ok",
    ]


def test_a_heading_stays_with_what_follows():
    text = "一文目です。\n\n# 見出し\n\n二文目です。三文目です。"
    chunks = _texts(text, size=16, overlap_sentences=0)
    assert chunks == ["一文目です。", "# 見出し\n\n二文目です。", "三文目です。"]


def test_a_heading_does_not_push_a_chunk_over_the_limit():
    text = "# 見出し\n" + "あ" * 40
    assert _texts(text, size=40, max_size=40) == ["# 見出し", "あ" * 40]


def test_cutting_leaves_no_blank_chunk():
    text = "a" + " " * 400 + "b"
    chunks = _texts(text, size=50, max_size=100, split_oversize=True)
    assert chunks == ["a", "b"]


def test_overlap_repeats_whole_sentences_that_fit():
    text = "一文目です。二文目です。三文目です。"
    assert _texts(text, size=12) == [
        "一文目です。二文目です。",
        "二文目です。三文目です。",
    ]
    long = "短い文。" + "長" * 9 + "。次の文。"
    assert _texts(long, size=12) == ["短い文。", "長" * 9 + "。", "次の文。"]


def test_a_sentence_over_the_target_is_kept_whole():
    sentence = "あ" * 30 + "。"
    chunks = chunk_text("前。" + sentence + "後。", size=10, max_size=40)
    assert [c.text for c in chunks] == ["前。", sentence, "後。"]
    assert not any(c.cut for c in chunks)


def test_a_passage_over_the_limit_is_an_error_with_its_line():
    with pytest.raises(
        OversizeTextError, match="line 3 runs for 50 characters"
    ) as info:
        chunk_text("一。\n\n" + "あ" * 50, size=10, max_size=40)
    assert info.value.line == 3


def test_a_passage_over_the_limit_can_be_cut_and_is_marked():
    chunks = chunk_text(
        "一文目。" + "あ" * 50 + "。", size=20, max_size=40, split_oversize=True
    )
    assert "".join(c.text for c in chunks) == "一文目。" + "あ" * 50 + "。"
    assert all(len(c.text) <= 20 for c in chunks)
    assert chunks[-1].cut


def test_the_default_size_follows_the_language():
    assert default_size("これは日本語の文章です。APIも出ます。") == 500
    assert default_size("This is English text about 東京.") == 1500


def test_nothing_is_lost_and_chunks_are_slices():
    text = (
        "# Guide\r\n\r\nDr. Lee wrote this. It is short!\r\n- a\r\n- b\r\n\r\n"
        "彼は「はい。」と答えた。次です。（注。）\r\n終わり"
    ) * 5
    normal = text.replace("\r\n", "\n")
    for size in (5, 20, 60, 200):
        chunks = _texts(text, size=size, max_size=500, overlap_sentences=0)
        assert all(chunk in normal for chunk in chunks)
        assert re.sub(r"\s", "", "".join(chunks)) == re.sub(r"\s", "", normal)
