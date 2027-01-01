# 現在の応答を停止する（Stop / F12）

停止操作はフロントエンドごとに異なります。**旧案の「`c` キーで停止」は廃止済み**です。`c` は通常の入力であり、割り込み操作ではありません。

## フロントエンド別の操作

| フロントエンド | 操作 | 経路 |
|---|---|---|
| CLI（CUI） | 処理中に **F12** を押す。POSIX では TTY が必要。 | CLI の入力監視が共有割り込みフラグを立てる。F12 は Auto-Pilot の停止も要求する。 |
| GUI | 応答中に **Stop** ボタンを押す。 | ボタンが共有割り込みフラグを立てる。Auto-Pilot には別の停止操作がある。 |
| Web | 実行中のルームで **Stop** を押す。 | WebSocket handler がアクティブルームを検証し、worker に割り込みを送る（process-worker モードでは IPC）。ブラウザー上の F12 は停止操作ではない。 |

## 割り込み時の動作

- 実行中の応答へ停止を要求する。キャンセルに対応した provider のストリームは速やかに閉じる／抜けるが、非ストリーミング呼び出しや割り込み不能な処理は次の確認地点まで動く場合がある。
- 途中まで届いていた応答の文は、中断されたことを示す注記を付けて履歴に残す。次のターンでモデルが参照できる。この注記はモデル向けの英語の固定文なので、Web の画面や自動返信では、表示言語の「ユーザーが停止しました。」に置き換える（`runtime/interrupted_reply.py`）。それ以外のメッセージは足さず、中断された応答の tool call は実行しない。必要に応じて provider の継続状態をクリアまたは更新する。
- 中断後に残った provider 呼び出しからの遅延出力は抑止し、次のターンへ漏れないようにする。
- これは停止要求であり、任意の同期 tool や第三者呼び出しを即時に強制終了できる保証ではない。

## 止めずに指示を足す（CLI の全画面表示、GUI、Web）

処理中に送った文は、既定では応答を止めずに次の区切りで加わります。共通のラウンドループが、そのラウンドの tool call の結果がすべて履歴に入った後、次のリクエストの前に受け取ります（`runtime/steering.py`）。停止が要求されているときは受け取らず、次のターンに回します。CLI の操作は [KEYBOARD.ja.md](KEYBOARD.ja.md) を参照してください。

GUI では、応答中に送った文が使われるまで入力欄の上に表示されます。**止めて今すぐ送る**、**次のターン**、**編集**（最後に送った文を入力欄へ戻す）を選べます。文は、応答に加わった位置、または次のターンが始まる位置に表示されます。添付ファイル付きの文と、順番待ちのコマンドより後に送った文は、次のターンに回します。

受け取るのは、その端末の利用者自身のターンだけです。Web では、そのターンを始めた人の文だけを受け取ります。ほかの人の文は、その人の次のターンとして実行します。Web の表示と操作は GUI と同じです。詳細は [WEB_ROOM_CONCURRENCY.md](WEB_ROOM_CONCURRENCY.md) を参照してください。

## Web のストリーミングと停止

Web は端末 stdout ではなく `core.log_message` のストリームイベント橋渡しを使います。registry 経路も各テキスト差分をこの経路へ送り、応答の完了／中断時に終端イベントを送信します。Web worker がアクティブルームへ中継し、process-worker モードでは再接続・復旧用に途中テキストも保持します。

## 関連テスト

- `tests/test_auto_pilot_f12_interrupt.py`: Windows / POSIX の F12 検出。通常キーでは割り込まないこと。
- `tests/test_gui_pending_messages.py`: GUI で応答中に送った文の順番と取り消し。
- `tests/test_web_pending_messages.py`: Web で応答中に送った文と、別プロセスのターンへの受け渡し。
- `tests/test_steering.py`: 実行中のターンに加わる文と、中断した応答の文の保存。
- `tests/test_interrupt_stream_output.py`: provider stream のキャンセルと遅延出力の抑止。
- `tests/test_registry_round_parity.py`: registry stream 表示と終端イベント、Web への橋渡し。
- `tests/test_web_process_workers.py`、`tests/test_web_loaded_session_runtime.py`: Web worker の割り込み経路とアクティブルームの所有権。

registry 経路の調査履歴は[割り込みレビューの記録](archive/UAG_INTERRUPT_REVIEW_20261125.md)を参照してください。
