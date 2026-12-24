from __future__ import annotations

import io

import pytest

from uagent.runtime.session_store import SessionStore
from uagent.scheckgui_impl import session_data, state
from uagent.scheckgui_impl.fonts import is_italic_only, text_font_families
from uagent.scheckgui_impl.line_style import LineStyler
from uagent.scheckgui_impl.session_data import (
    list_commands,
    list_session_items,
    pdf_file_name,
    recent_conversation,
)


@pytest.fixture
def store(tmp_path):
    db = SessionStore(tmp_path / "sessions.sqlite3")
    yield db
    db.close()


def _session(store, folder, *texts: str) -> str:
    folder.mkdir(exist_ok=True)
    session = store.create_session(
        project=folder.name, entry_point="gui", project_path=str(folder)
    )
    for index, text in enumerate(texts):
        role = "assistant" if index % 2 else "user"
        store.append_message(session.session_id, role, text)
    return session.session_id


def test_list_is_scoped_to_the_folder_and_skips_empty_sessions(store, tmp_path) -> None:
    here = _session(store, tmp_path / "here", "first\nquestion", "answer")
    other = _session(store, tmp_path / "other", "elsewhere")
    _session(store, tmp_path / "here")

    items = list_session_items(store, workdir=str(tmp_path / "here"))
    assert [item.session_id for item in items] == [here]
    assert items[0].title == "first question"
    assert items[0].meta.startswith("here · 20")
    assert {item.session_id for item in list_session_items(store)} == {here, other}


def test_search_finds_text_beyond_the_title(store, tmp_path) -> None:
    here = _session(store, tmp_path / "here", "question", "the zebra answer")
    other = _session(store, tmp_path / "other", "zebra title")

    found = list_session_items(store, query="zebra")
    assert {item.session_id for item in found} == {here, other}
    scoped = list_session_items(store, query="zebra", workdir=str(tmp_path / "here"))
    assert [item.session_id for item in scoped] == [here]
    assert list_session_items(store, query="giraffe") == []
    assert list_session_items(store, query="none") == []  # no summary is not text


def test_matches_in_other_folders_do_not_crowd_out_this_one(
    store, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(session_data, "LIST_LIMIT", 2)
    here = _session(store, tmp_path / "here", "question", "the zebra answer")
    for _ in range(5):
        _session(store, tmp_path / "other", "question", "another zebra")

    scoped = list_session_items(store, query="zebra", workdir=str(tmp_path / "here"))
    assert [item.session_id for item in scoped] == [here]


def test_recent_conversation_keeps_order_and_skips_other_roles(store, tmp_path) -> None:
    session_id = _session(store, tmp_path / "here", "q1", "a1", "q2", "a2")
    store.append_message(session_id, "system", "hidden")

    assert recent_conversation(store, session_id, limit=3) == [
        ("assistant", "a1"),
        ("user", "q2"),
        ("assistant", "a2"),
    ]


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ('a/b: "c"?\n', "a b c.pdf"),
        ("...", "session.pdf"),
        ("x" * 100, "x" * 60 + ".pdf"),
    ],
)
def test_pdf_file_name(title, expected) -> None:
    assert pdf_file_name(title) == expected


def test_commands_include_builtin_help() -> None:
    commands = {name: usage for name, _summary, usage in list_commands()}
    assert commands["sessions"].startswith(":sessions")


def test_prose_and_fixed_width_lines_are_told_apart() -> None:
    text = "Hello\n[INFO] x\n[link](http://a)\n| a | b |\n```\ncode\n```\nbye\n"
    fixed = "".join(part for part, is_fixed in LineStyler().feed(text) if is_fixed)
    assert fixed == "[INFO] x\n| a | b |\n```\ncode\n```\n"


def test_streamed_pieces_of_a_line_keep_its_type() -> None:
    styler = LineStyler()
    parts = [
        styler.feed(piece) for piece in ("Use ", "[INFO] tags", "\n", "[WARN]", " y\n")
    ]
    assert [part[0][1] for part in parts] == [False, False, False, True, True]


@pytest.mark.parametrize(
    ("lang", "expected"),
    [
        ("ja", ["Noto Sans JP", "Noto Sans CJK JP", "Noto Sans"]),
        ("zh_CN", ["Noto Sans SC", "Noto Sans CJK SC", "Noto Sans"]),
        ("zh-TW", ["Noto Sans TC", "Noto Sans CJK TC", "Noto Sans"]),
        ("ko", ["Noto Sans KR", "Noto Sans CJK KR", "Noto Sans"]),
        ("en", ["Noto Sans", "Noto Sans JP", "Noto Sans CJK JP"]),
    ],
)
def test_noto_font_of_the_language_comes_first(lang, expected) -> None:
    families = text_font_families(lang, "win32")
    assert families[:3] == expected
    assert "Segoe UI" in families


def test_new_session_mark_points_behind_everything_written(monkeypatch) -> None:
    buffer = io.StringIO()
    monkeypatch.setattr(state, "_log_buffer", buffer)
    buffer.write("old output")
    buffer.seek(3)  # where the window last stopped reading
    state.mark_new_session_output()
    buffer.write("new output")

    start = state.take_session_log_start()
    buffer.seek(start)
    assert buffer.read() == "new output"
    assert state.take_session_log_start() is None


def test_messages_stored_as_parts_are_listed_as_text(store, tmp_path) -> None:
    # Messages with images are lists of parts, and older GUI versions stored
    # every message that way. The store keeps the list as its repr.
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}
    here = tmp_path / "here"
    here.mkdir()

    def add(*messages) -> str:
        session = store.create_session(
            project="here", entry_point="gui", project_path=str(here)
        )
        for content in messages:
            store.append_message(
                session.session_id,
                "user",
                str(content),
                payload={"role": "user", "content": content},
            )
        return session.session_id

    text = add([{"type": "text", "text": 'it\'s a\n"test" 確認'}])
    pictures = add([image], [{"type": "text", "text": "what is this?"}, image])
    literal = add("[{'type': broken}]")
    data_url = add([{"type": "text", "text": "data:text/plain;base64,SGVsbG8="}])

    titles = {item.session_id: item.title for item in list_session_items(store)}
    assert titles == {
        text: 'it\'s a "test" 確認',
        pictures: "[Image]",
        literal: "[{'type': broken}]",
        data_url: "data:text/plain;base64,SGVsbG8=",
    }
    assert recent_conversation(store, pictures) == [
        ("user", "[Image]"),
        ("user", "what is this?\n\n[Image]"),
    ]
    rows = {row["session_id"]: row for row in store.list_sessions()}
    assert rows[pictures]["last_message"] == "what is this?\n\n[Image]"


@pytest.mark.parametrize(
    ("styles", "expected"),
    [
        ({"Italic": True}, True),
        ({"Regular": False, "Italic": True}, False),
        ({"Regular": False}, False),
        ({}, False),  # not installed
    ],
)
def test_family_without_an_upright_style_is_recognized(styles, expected) -> None:
    class Database:
        @staticmethod
        def styles(_family):
            return list(styles)

        @staticmethod
        def italic(_family, style):
            return styles[style]

    assert is_italic_only(Database, "Noto Sans") is expected
