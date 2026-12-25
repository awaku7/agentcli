"""Which instruction files are found, in which order, and what they import."""

from __future__ import annotations

import os

import pytest

from uagent.runtime import instruction_files as files
from uagent.tools.agent_skills_shared import trust_project


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    path = tmp_path / "home"
    path.mkdir()
    monkeypatch.setenv("HOME", str(path))
    monkeypatch.setenv("USERPROFILE", str(path))
    for name in (
        "UAGENT_STATE_DIR",
        "UAGENT_EMBEDDED",
        "UAGENT_INSTRUCTION_FILES",
        "UAGENT_INSTRUCTION_EXCLUDES",
    ):
        monkeypatch.delenv(name, raising=False)
    return path


@pytest.fixture()
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    return path


def write(path, text="") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text or f"rules of {path.name} in {path.parent}\n", "utf-8")


def found(workdir, base) -> list[str]:
    return [
        os.path.relpath(item.path, base).replace(os.sep, "/")
        for item in files.find_instruction_files(str(workdir))
    ]


def text_of(workdir) -> str:
    return "\n".join(c.content for c in files.find_instruction_files(str(workdir)))


def test_order_is_user_then_top_folder_then_working_directory(
    tmp_path, repo, home
) -> None:
    app = repo / "app"
    for path in (
        home / ".uag" / "AGENTS.md",
        home / ".uag" / "rules" / "mine.md",
        repo / "AGENTS.md",
        repo / ".uag" / "AGENTS.md",
        repo / ".uag" / "rules" / "b" / "style.md",
        repo / ".claude" / "rules" / "tests.md",
        repo / "AGENTS.local.md",
        app / "AGENTS.md",
        app / "AGENTS.local.md",
    ):
        write(path)
    assert found(app, tmp_path) == [
        "home/.uag/AGENTS.md",
        "home/.uag/rules/mine.md",
        "repo/AGENTS.md",
        "repo/.uag/AGENTS.md",
        "repo/.claude/rules/tests.md",
        "repo/.uag/rules/b/style.md",
        "repo/AGENTS.local.md",
        "repo/app/AGENTS.md",
        "repo/app/AGENTS.local.md",
    ]


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("", ["AGENTS.md"]),
        ("nonsense", ["AGENTS.md"]),
        ("agents-md", ["AGENTS.md"]),
        ("claude-md", ["app/CLAUDE.md", "app/CLAUDE.local.md"]),
        (
            "agents-md-and-claude-md",
            ["AGENTS.md", "app/CLAUDE.md", "app/CLAUDE.local.md"],
        ),
    ],
)
def test_claude_files_are_read_where_there_is_no_agents_file(
    repo, monkeypatch, mode, expected
) -> None:
    app = repo / "app"
    write(repo / "AGENTS.md")
    write(app / "CLAUDE.md")
    write(app / "CLAUDE.local.md")
    monkeypatch.setenv("UAGENT_INSTRUCTION_FILES", mode)
    assert found(app, repo) == expected


def test_claude_files_alone(repo, home) -> None:
    # The user's own AGENTS.md does not make the project have one, also
    # when the project is under the home folder.
    project = home / "project"
    write(home / ".uag" / "AGENTS.md")
    write(home / ".claude" / "CLAUDE.md")
    write(project / "CLAUDE.md")
    write(project / ".claude" / "CLAUDE.md")
    assert found(project, home) == [
        ".uag/AGENTS.md",
        "project/CLAUDE.md",
        "project/.claude/CLAUDE.md",
    ]


def test_the_users_claude_file_stands_in_for_a_missing_agents_file(repo, home) -> None:
    write(home / ".claude" / "CLAUDE.md")
    assert found(repo, home) == [".claude/CLAUDE.md"]


def test_the_same_text_is_read_once(repo, monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_INSTRUCTION_FILES", "agents-md-and-claude-md")
    write(repo / "AGENTS.md", "IDENTICAL\n")
    write(repo / "CLAUDE.md", "IDENTICAL\n")
    assert found(repo, repo) == ["CLAUDE.md"]
    write(repo / "CLAUDE.md", "@AGENTS.md\nmore\n")
    assert found(repo, repo) == ["CLAUDE.md"]
    assert text_of(repo).count("IDENTICAL") == 1


def test_a_repeated_text_keeps_its_later_place(repo) -> None:
    write(repo / "AGENTS.md", "Use tabs.")
    write(repo / "app" / "AGENTS.md", "Use spaces.")
    write(repo / "app" / "AGENTS.local.md", "Use tabs.")
    assert found(repo / "app", repo) == [
        "AGENTS.md",
        "app/AGENTS.md",
        "app/AGENTS.local.md",
    ]


def test_an_imported_file_keeps_its_own_later_place(repo) -> None:
    write(repo / "AGENTS.md", "@app/AGENTS.md @AGENTS.local.md")
    write(repo / "AGENTS.local.md", "Use spaces.")
    write(repo / "app" / "AGENTS.md", "Use tabs.")
    assert found(repo / "app", repo) == [
        "AGENTS.md",
        "AGENTS.local.md",
        "app/AGENTS.md",
    ]


def test_imports_anywhere_in_a_line_up_to_four_deep(repo) -> None:
    write(
        repo / "AGENTS.md",
        "See @docs/one.md, and @Design\\ Docs/a.md.\n"
        "詳細は @docs/ja.md。\n"
        "Not these: `@docs/code.md` me@docs/mail.md @missing\n"
        "```\n@docs/fenced.md\n```\n",
    )
    write(repo / "docs" / "one.md", "ONE @two.md")
    write(repo / "docs" / "two.md", "TWO @three.md @one.md")
    write(repo / "docs" / "three.md", "THREE @four.md")
    write(repo / "docs" / "four.md", "FOUR @five.md")
    write(repo / "docs" / "five.md", "FIVE")
    write(repo / "Design Docs" / "a.md", "SPACED")
    write(repo / "docs" / "ja.md", "JAPANESE")
    for name in ("code", "mail", "fenced"):
        write(repo / "docs" / f"{name}.md", f"WRONG {name}")
    text = text_of(repo)
    for word in ("ONE", "TWO", "THREE", "FOUR", "SPACED", "JAPANESE"):
        assert text.count(word) == 1, word
    assert "FIVE" not in text and "WRONG" not in text


def test_imports_from_outside_need_a_trusted_project(tmp_path, repo, home) -> None:
    secret = tmp_path / "outside.md"
    write(secret, "OUTSIDE")
    write(repo / "AGENTS.md", "@../outside.md @inside.md")
    write(repo / "inside.md", "INSIDE")
    app = repo / "app"
    app.mkdir()

    (item,) = files.find_instruction_files(str(app))
    assert "OUTSIDE" not in item.content and "INSIDE" in item.content
    assert item.blocked_includes == [str(secret)]

    # The user's own file may import from anywhere.
    write(home / ".uag" / "AGENTS.md", f"@{secret}")
    assert "OUTSIDE" in text_of(app)
    (home / ".uag" / "AGENTS.md").unlink()

    trust_project(str(repo))
    assert "OUTSIDE" in text_of(app)


def test_a_link_out_of_the_project_counts_as_outside(tmp_path, repo) -> None:
    write(tmp_path / "outside.md", "OUTSIDE")
    write(repo / "AGENTS.md", "@link.md")
    rules = repo / ".uag" / "rules"
    rules.mkdir(parents=True)
    try:
        (repo / "link.md").symlink_to(tmp_path / "outside.md")
        (rules / "link.md").symlink_to(tmp_path / "outside.md")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    items = files.find_instruction_files(str(repo))
    assert "OUTSIDE" not in str([item.content for item in items])
    assert [len(item.blocked_includes) for item in items] == [1, 1]


def test_comments_are_dropped_outside_code(repo) -> None:
    write(
        repo / "AGENTS.md",
        "keep\n<!-- one\ntwo -->\n<!-- @x.md --> after\n"
        "```\n<!-- code -->\n```\ntext <!-- inline -->\n<!-- open\nlast\n",
    )
    write(repo / "x.md", "IMPORTED")
    assert text_of(repo) == (
        "keep\n after\n```\n<!-- code -->\n```\n"
        "text <!-- inline -->\n<!-- open\nlast\n"
    )


def test_rules_for_certain_files_are_not_read_at_startup(repo) -> None:
    rules = repo / ".uag" / "rules"
    write(rules / "api.md", '---\npaths:\n  - "src/**/*.ts"\n---\nAPI\n')
    write(rules / "all.md", "---\ntitle: x\n---\nALL\n")
    write(rules / "broken.md", "---\npaths: [\n---\nBROKEN\n")
    assert text_of(repo) == "ALL\n\nBROKEN\n"
    assert files.split_rule("---\npaths: a/*.py, b/*.py\n---\nX") == (
        ["a/*.py", "b/*.py"],
        "X",
    )


def test_excluded_files_are_left_out(repo, monkeypatch) -> None:
    app = repo / "app"
    write(repo / "AGENTS.md")
    write(app / "AGENTS.md")
    write(repo / ".uag" / "rules" / "a.md")
    write(app / "AGENTS.md", "@../AGENTS.md kept")
    monkeypatch.setenv(
        "UAGENT_INSTRUCTION_EXCLUDES",
        os.pathsep.join(["**/repo/AGENTS.md", f"{repo}/.uag/rules/**"]),
    )
    assert found(app, repo) == ["app/AGENTS.md"]
    # Not through an import either.
    assert text_of(app) == "@../AGENTS.md kept\n"


def test_binary_and_huge_files_are_not_read(repo, monkeypatch) -> None:
    write(repo / "AGENTS.md", "@picture.png @huge.md kept")
    (repo / "picture.png").write_bytes(b"\x89PNG\xff\xfe\x00")
    monkeypatch.setattr(files, "MAX_FILE_BYTES", 100)
    write(repo / "huge.md", "H" * 101)
    (item,) = files.find_instruction_files(str(repo))
    assert item.content == "@picture.png @huge.md kept\n"
    assert item.resolved_includes == []
