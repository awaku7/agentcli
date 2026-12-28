from __future__ import annotations

from pathlib import Path

from uagent.cli_impl import main as cli_main
from uagent.i18n import _, reset_contextvar_locale, set_contextvar_locale
from uagent.tools import local_messaging_tool


def test_no_online_local_peers_notice_is_translated_to_japanese(capsys) -> None:
    token = set_contextvar_locale("ja")
    try:
        cli_main._print_local_message_peers([])
    finally:
        reset_contextvar_locale(token)

    assert capsys.readouterr().out.strip() == (
        "[LOCAL] 現在オンラインの他のUAGピアはいません。"
    )


def test_other_cli_local_peer_notices_have_japanese_translations() -> None:
    token = set_contextvar_locale("ja")
    try:
        translated = [
            _("[LOCAL] Available UAG peers:"),
            _("[LOCAL] Status from %(sender)s: %(status)s")
            % {"sender": "peer", "status": "作業中"},
            _("[LOCAL] Local messaging could not start: %(error)s"),
            _("[LOCAL] Another UAG peer is online: %(endpoint)s (pid=%(pid)s)"),
            _("[LOCAL] Local messaging shutdown failed: %(error)s"),
            _("[LOCAL] Web messaging event failed: %(error_type)s."),
            _("[LOCAL] Another UAG peer is online: %(entrypoint)s (PID %(pid)s)."),
            _("[LOCAL] Request from %(sender)s: %(text)s")
            % {"sender": "peer", "text": "本文"},
            _("[LOCAL] The work request from %(sender)s could not be delivered.")
            % {"sender": "peer"},
            _("[LOCAL] Reply from %(sender)s: %(text)s")
            % {"sender": "peer", "text": "本文"},
            _("[LOCAL] %(sender)s did not finish the request (%(outcome)s).")
            % {"sender": "peer", "outcome": "peer_gone"},
            _("Idle"),
            _("Busy: %(label)s") % {"label": "LLM"},
            _("Waiting for user input"),
        ]
    finally:
        reset_contextvar_locale(token)

    assert translated == [
        "[LOCAL] 利用可能なUAGピア:",
        "[LOCAL] peer の作業状況: 作業中",
        "[LOCAL] ローカルメッセージングを開始できませんでした: %(error)s",
        "[LOCAL] 別のUAGピアがオンラインです: %(endpoint)s (pid=%(pid)s)",
        "[LOCAL] ローカルメッセージングの停止に失敗しました: %(error)s",
        "[LOCAL] Webメッセージングのイベントでエラーが発生しました: %(error_type)s。",
        "[LOCAL] 別のUAGピアがオンラインです: %(entrypoint)s (PID %(pid)s)。",
        "[LOCAL] peer からの依頼: 本文",
        "[LOCAL] peer からの作業依頼を届けられませんでした。",
        "[LOCAL] peer からの返信: 本文",
        "[LOCAL] peer は依頼を完了しませんでした（peer_gone）。",
        "待機中",
        "処理中: LLM",
        "ユーザーの入力待ち",
    ]


def test_local_peer_notices_are_translated_in_all_shipped_locales() -> None:
    locales_dir = Path(__file__).resolve().parents[1] / "src" / "uagent" / "locales"
    msgids = [
        "[LOCAL] No other participating UAG peers are currently online.",
        "[LOCAL] Available UAG peers:",
        "[LOCAL] Local messaging could not start: %(error)s",
        "[LOCAL] Another UAG peer is online: %(endpoint)s (pid=%(pid)s)",
        "[LOCAL] Local messaging shutdown failed: %(error)s",
        "[LOCAL] Web messaging event failed: %(error_type)s.",
        "[LOCAL] Another UAG peer is online: %(entrypoint)s (PID %(pid)s).",
        "Idle",
        "Busy",
        "Busy: %(label)s",
        "Waiting for user input",
        "[LOCAL] Request from %(sender)s: %(text)s",
        "[LOCAL] The work request from %(sender)s could not be delivered.",
    ]

    for locale_dir in locales_dir.iterdir():
        if not locale_dir.is_dir() or locale_dir.name == "en":
            continue
        token = set_contextvar_locale(locale_dir.name)
        try:
            translated = [_(msgid) for msgid in msgids]
        finally:
            reset_contextvar_locale(token)

        assert all(text != msgid for text, msgid in zip(translated, msgids)), (
            locale_dir.name,
            translated,
        )


def test_local_messaging_tool_a2a_errors_use_japanese_catalog(monkeypatch) -> None:
    monkeypatch.setenv("UAGENT_LANG", "ja")
    assert (
        local_messaging_tool._(
            "err.inbox_unavailable",
            default="Inbox retrieval is available only to explicitly enabled A2A tasks.",
        )
        == "inbox の取得は、有効化されたA2Aタスクでのみ利用できます。"
    )
    assert (
        local_messaging_tool._(
            "err.a2a_task_required",
            default="Inbox retrieval requires an authenticated A2A task context.",
        )
        == "inbox の取得には、認証済みのA2Aタスクコンテキストが必要です。"
    )
