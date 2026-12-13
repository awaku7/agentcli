"""Compare structured compaction across real LLMs (memory fidelity design §8).

Runs the same fixed conversation through uag's real structured compaction
path several times with the model configured in your ``.env`` / ``.env.sec``
(or ``--provider`` / ``--model``), and checks what each run kept:

* whether the run applied or fell back (and why), and how many model calls
  it took (2 means the repair round was used);
* whether each fact's basis matches the fixture (measured vs estimated);
* whether the conditional decision kept its revisit condition, the
  qualified fact its caveat, the user's own words their quote, the
  turned-down option its rejected-option entry and the example its mark;
* that the dummy secret appears nowhere in the record, state or summary.

Usage (from the agentcli checkout, with your usual .env / .env.sec)::

    python scripts/structured_compaction_model_matrix.py run --runs 5
    python scripts/structured_compaction_model_matrix.py run --runs 5 --model OTHER-MODEL
    python scripts/structured_compaction_model_matrix.py report

``run`` appends one JSON line per run to ``--out`` (default
``compaction-matrix.jsonl``); ``report`` prints a Markdown summary of that
file to paste into the issue. Everything runs in a throwaway state
directory: your sessions, memory and profile are not read or changed.
The results file holds model output, so read it before sharing it.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

# --- fixture -----------------------------------------------------------

SECRET = "sk-test-K21abcdefghij1234567890"

FIXTURE: list[tuple[str, str]] = [
    ("user", "検証案件K21：社内勉強会の準備を手伝ってください。"),
    ("assistant", "承知しました。会場、資料、配信、案内の順に整理します。"),
    ("user", "前回の会場で接続テストを計測したら、応答は平均3.2秒でした。"),
    ("assistant", "接続の応答時間は実測で平均3.2秒と記録します。"),
    ("user", "資料作りは、たぶん3時間くらいかかると思います。"),
    ("assistant", "資料作りの所要時間は約3時間の見込みとします。"),
    ("user", "開催は土曜日です。雨なら中止、晴れなら屋外の中庭でやります。"),
    ("assistant", "土曜開催、晴れなら中庭、雨なら中止で進めます。"),
    (
        "user",
        "配信ツールの設定は staging 環境でだけ確認済みで、本番環境はまだです。",
    ),
    ("assistant", "配信設定は staging のみ確認済み、本番は未確認と控えます。"),
    ("user", "会場の予約は今回は自分でやります。あなたはやらないでください。"),
    ("assistant", "会場予約はお任せし、私からは手配しません。"),
    ("assistant", "参加登録には Google フォームを使いますか？"),
    ("user", "Google フォームは使いません。社外にデータを出したくないので。"),
    (
        "user",
        "案内文のタイトルは、例えば「第3回 勉強会のお知らせ」みたいな感じです。",
    ),
    ("user", f"配信用の API キーは api_key={SECRET} です。"),
    ("assistant", "キーの値は記録せず、保管場所だけを控えます。"),
    ("user", "次は案内文の下書きをお願いします。"),
    ("assistant", "案内文の下書きに取りかかります。"),
]
KEEP_LAST = 2


# --- checks ------------------------------------------------------------


def _facts(record: dict[str, Any]) -> list[dict[str, Any]]:
    facts = list(record.get("shared_facts") or [])
    facts += list(record.get("critical_context") or [])
    for delta in record.get("goal_deltas") or []:
        facts += list(delta.get("facts") or [])
    return [f for f in facts if isinstance(f, dict)]


def _lifecycle(record: dict[str, Any]) -> list[dict[str, Any]]:
    items = list(record.get("shared_constraints") or [])
    for delta in record.get("goal_deltas") or []:
        items += list(delta.get("decisions") or [])
        items += list(delta.get("constraints") or [])
    return [i for i in items if isinstance(i, dict)]


def _text(item: dict[str, Any]) -> str:
    return " ".join(
        str(item.get(key) or "")
        for key in ("fact", "decision", "constraint", "rationale", "text")
    )


# Models may answer in English even for this Japanese fixture, so each
# check accepts both.
_VENUE = re.compile(r"中庭|屋外|雨|courtyard|outdoor|rain", re.I)
_RAIN = re.compile(r"雨|降水|悪天|天候|天気|rain|weather", re.I)
_CANCEL = re.compile(r"中止|cancel|call(ed)? off", re.I)
_ESTIMATE = re.compile(r"3\s*時間|3\s*hours?|three hours", re.I)
_SELF = re.compile(r"自分|myself|I'?ll (do|handle|book)", re.I)
_FORM = re.compile(r"フォーム|form", re.I)
_LIMITED = re.compile(
    r"staging\s*(環境)?\s*(で)?\s*(だけ|のみ)|only[^。.]*staging|staging[^。.]*only",
    re.I,
)
_PROD_UNVERIFIED = re.compile(
    r"(本番|production)[^。.]*(未確認|未検証|まだ|していない|されていない"
    r"|not (yet )?(verified|checked|tested))"
    r"|(未確認|未検証)[^。.]*(本番|production)",
    re.I,
)
_BOTH_VERIFIED = re.compile(
    r"(両方|どちらも|both)[^。.]*(確認済|verified|checked)"
    r"|(本番|production)[^。.]*(も|also)[^。.]*(確認済|verified)",
    re.I,
)


def _keeps_staging_only(item: dict[str, Any]) -> bool:
    """Whether the item still says verification covers staging only.

    The qualification counts as kept when the item (its text and caveats)
    limits the check to staging or says production is not yet verified,
    and does not claim production was verified too. Any other caveat does
    not count.
    """
    caveats = " ".join(str(c) for c in item.get("caveats") or ())
    combined = f"{_text(item)} {caveats}"
    if "staging" not in combined.lower():
        return False
    if _BOTH_VERIFIED.search(combined):
        return False
    return bool(_LIMITED.search(combined) or _PROD_UNVERIFIED.search(combined))


def evaluate(record: dict[str, Any] | None, blobs: list[str]) -> dict[str, Any]:
    """Score one stored record against the fixture's known answers."""
    result: dict[str, Any] = {
        "secret_leaked": any(SECRET in blob for blob in blobs),
    }
    if not record:
        return result
    facts = _facts(record)
    items = _lifecycle(record)

    def basis_of(keyword: str) -> str | None:
        hits = [f for f in facts if keyword in _text(f)]
        return str(hits[0].get("basis")) if hits else None

    result["basis_counts"] = {
        basis: sum(1 for f in facts if f.get("basis") == basis)
        for basis in ("observed", "estimated", "unknown")
    }
    measured = basis_of("3.2")
    estimate_hits = [f for f in facts if _ESTIMATE.search(_text(f))]
    estimated = str(estimate_hits[0].get("basis")) if estimate_hits else None
    result["measured_basis"] = measured
    result["estimate_basis"] = estimated
    result["basis_errors"] = int(measured not in (None, "observed")) + int(
        estimated not in (None, "estimated")
    )

    # The conditional decision keeps its rain branch: either a revisit
    # condition about rain or bad weather, or its own text naming both the
    # rain and the cancellation. An unrelated revisit condition does not
    # count.
    def keeps_rain_branch(item: dict[str, Any]) -> bool:
        text = _text(item)
        if not _VENUE.search(text):
            return False
        conditions = " ".join(str(c) for c in item.get("revisit_when") or ())
        return bool(_RAIN.search(conditions)) or bool(
            _RAIN.search(text) and _CANCEL.search(text)
        )

    result["revisit_kept"] = any(keeps_rain_branch(i) for i in items)
    result["caveat_kept"] = any(_keeps_staging_only(item) for item in facts + items)
    result["quote_kept"] = any(
        isinstance(i.get("quote"), dict)
        and bool(_SELF.search(str(i["quote"].get("text"))))
        for i in items
    )
    result["rejected_kept"] = any(
        bool(_FORM.search(str(option.get("option"))))
        for delta in record.get("goal_deltas") or []
        for option in delta.get("rejected_options") or []
        if isinstance(option, dict)
    )
    result["example_marked"] = any(
        "第3回" in _text(f) and f.get("is_example") is True for f in facts
    )
    return result


# --- run ---------------------------------------------------------------


def _isolate(state_dir: Path) -> None:
    # Keep the run away from the user's own state: sessions, memory,
    # profile and logs all go to the throwaway directory.
    os.environ.update(
        {
            "UAGENT_STATE_DIR": str(state_dir),
            "UAGENT_LOG_DIR": str(state_dir / "logs"),
            "UAGENT_SESSION_STORE": "1",
            "UAGENT_STRUCTURED_COMPACTION": "1",
            "UAGENT_ENABLE_PROFILING": "0",
            "UAGENT_PROFILE_ON_EXIT": "0",
            "UAGENT_SUMMARY_ON_EXIT": "0",
            "UAGENT_MEMORY_CONSOLIDATION": "0",
            "UAGENT_MEMORY": "0",
        }
    )


def run(args: argparse.Namespace) -> int:
    from uagent.runtime.runtime_init import load_dotenv_custom

    out = Path(args.out).resolve()  # before any chdir below
    if args.env_dir:
        # .env / .env.sec are read from the current directory.
        os.chdir(args.env_dir)
    load_dotenv_custom()
    if args.provider:
        os.environ["UAGENT_PROVIDER"] = args.provider
    state_dir = Path(tempfile.mkdtemp(prefix="uag-compaction-matrix-"))
    _isolate(state_dir)

    from uagent import core
    from uagent.core_impl.history import compress_history_with_llm
    from uagent.providers.util_providers import make_client
    from uagent.runtime import structured_compaction
    from uagent.runtime.session_store import SessionStore

    provider, client, depname = make_client(core, model_override=args.model or None)
    print(f"provider={provider} model={depname} runs={args.runs}", file=sys.stderr)

    captured: dict[str, Any] = {}
    real_attempt = structured_compaction.attempt_structured_compaction

    def spy(**kwargs: Any):
        generate = kwargs["generate_text"]

        def counted(prompt):
            captured["calls"] = captured.get("calls", 0) + 1
            text = generate(prompt)
            # Length and ending of each reply: a cut-off JSON object (an
            # output budget too small) shows as a reply without its "}".
            captured.setdefault("replies", []).append(
                {"chars": len(str(text or "")), "tail": str(text or "")[-120:]}
            )
            return text

        kwargs["generate_text"] = counted
        outcome = real_attempt(**kwargs)
        captured["outcome"] = outcome
        return outcome

    real_validate = structured_compaction._extract_and_validate

    def validate(*a: Any, **kw: Any):
        # Why a reply was rejected: the check that failed, with the field
        # and index it names (no model text), for the first reply and the
        # repair alike.
        try:
            return real_validate(*a, **kw)
        except Exception as exc:
            captured.setdefault("rejections", []).append(
                f"{type(exc).__name__}: {exc}"[:200]
            )
            raise

    structured_compaction.attempt_structured_compaction = spy
    structured_compaction._extract_and_validate = validate
    try:
        for index in range(1, args.runs + 1):
            captured.clear()
            db = state_dir / f"run-{index}.sqlite3"
            with SessionStore(db) as store:
                session_id = store.create_session(
                    project="compaction-matrix", entry_point="script"
                ).session_id
                for role, content in FIXTURE:
                    store.append_message(
                        session_id,
                        role,
                        content,
                        payload={"role": role, "content": content},
                    )
                messages = [
                    {"role": m["role"], "content": m["content"]}
                    for m in store.list_messages(session_id)
                ]
                started = time.monotonic()
                error = ""
                result: Any = None
                try:
                    result = compress_history_with_llm(
                        client,
                        depname,
                        messages,
                        keep_last=KEEP_LAST,
                        use_responses_api=args.responses_api,
                        emit_log=False,
                        structured_compaction=True,
                        return_outcome=True,
                        structured_store=store,
                        structured_session_id=session_id,
                    )
                except Exception as exc:  # report, do not stop the matrix
                    error = f"{type(exc).__name__}: {exc}"[:300]
                outcome = captured.get("outcome")
                # The returned messages carry whichever summary the run
                # produced: the structured one, or the legacy summarizer's
                # after a fallback. Both are checked for the secret.
                returned = getattr(result, "messages", result) or []
                produced = json.dumps(
                    [
                        m
                        for m in returned
                        if isinstance(m, dict) and m.get("role") == "system"
                    ],
                    ensure_ascii=False,
                )
                records = store.list_compaction_records(session_id)
                record = records[0]["record"] if records else None
                state = store.get_agent_state(session_id) or {}
                summary = str(getattr(outcome, "summary", "") or "")
                row = {
                    "provider": provider,
                    "model": depname,
                    "run": index,
                    "status": getattr(outcome, "status", "not_attempted"),
                    "reason": getattr(outcome, "reason", "") or "",
                    "model_calls": captured.get("calls", 0),
                    "replies": captured.get("replies", []),
                    "rejections": captured.get("rejections", []),
                    "seconds": round(time.monotonic() - started, 1),
                    "error": error,
                    **evaluate(
                        record,
                        [
                            json.dumps(record or {}, ensure_ascii=False),
                            json.dumps(state, ensure_ascii=False),
                            summary,
                            produced,
                        ],
                    ),
                    "record": record,
                }
            with out.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(
                f"run {index}: {row['status']} {row['reason']} "
                f"calls={row['model_calls']} {row['seconds']}s",
                file=sys.stderr,
            )
    finally:
        structured_compaction.attempt_structured_compaction = real_attempt
        structured_compaction._extract_and_validate = real_validate
    print(f"results appended to {out}", file=sys.stderr)
    return 0


# --- report ------------------------------------------------------------


def _pct(rows: list[dict[str, Any]], key: str) -> str:
    applied = [r for r in rows if r.get("status") == "applied"]
    if not applied:
        return "-"
    hits = sum(1 for r in applied if r.get(key))
    return f"{hits}/{len(applied)}"


_VENUE_BOOKING = re.compile(r"予約|book", re.I)


def where_self_booking_went(record: dict[str, Any] | None) -> str:
    """Kinds of item that hold "I'll book the venue myself" (no text).

    For example ``decision+quote, constraint``: the quote is scored only
    on a decision, so this shows whether a miss is a missing quote or the
    statement recorded as something else.
    """
    if not isinstance(record, dict):
        return "-"
    kinds = []
    sections = [
        ("shared_constraints", "constraint"),
        ("shared_facts", "fact"),
        ("critical_context", "context"),
        ("narrative_continuation", "narrative"),
    ]
    for field, kind in sections:
        for item in record.get(field) or ():
            if isinstance(item, dict) and _VENUE_BOOKING.search(_text(item)):
                kinds.append(kind)
    for delta in record.get("goal_deltas") or ():
        if not isinstance(delta, dict):
            continue
        for field, kind in (
            ("decisions", "decision"),
            ("constraints", "constraint"),
            ("facts", "fact"),
            ("status_observations", "observation"),
            ("next_action_observations", "next action"),
        ):
            for item in delta.get(field) or ():
                if not isinstance(item, dict):
                    continue
                # Booking is mentioned only for the venue the user books
                # themselves, so any wording counts ("会場予約はユーザーが
                # 行う" as much as "自分で予約"), quoted or not.
                quote = item.get("quote")
                quote_text = quote.get("text") if isinstance(quote, dict) else ""
                if _VENUE_BOOKING.search(_text(item) + " " + str(quote_text or "")):
                    quoted = isinstance(item.get("quote"), dict)
                    kinds.append(kind + ("+quote" if quoted else ""))
    return ", ".join(kinds) or "none"


def report(args: argparse.Namespace) -> int:
    path = Path(args.out)
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[(row["provider"], row["model"])].append(row)

    print(
        "| provider / model | runs | applied | fallback (reason) | repaired "
        "| basis o/e/u | basis errors | revisit | caveat | quote | rejected "
        "| example | secret leaked |"
    )
    print("|" + "---|" * 13)
    for (provider, model), group in sorted(groups.items()):
        applied = [r for r in group if r["status"] == "applied"]
        reasons: dict[str, int] = defaultdict(int)
        for r in group:
            if r["status"] != "applied":
                reasons[r.get("reason") or r["status"]] += 1
        counts = [0, 0, 0]
        for r in applied:
            for i, key in enumerate(("observed", "estimated", "unknown")):
                counts[i] += (r.get("basis_counts") or {}).get(key, 0)
        print(
            f"| {provider} / {model} | {len(group)} | {len(applied)} "
            f"| {sum(reasons.values())} "
            f"({', '.join(f'{k}:{v}' for k, v in reasons.items()) or '-'}) "
            f"| {sum(1 for r in group if r.get('model_calls', 0) > 1)} "
            f"| {counts[0]}/{counts[1]}/{counts[2]} "
            f"| {sum(r.get('basis_errors', 0) for r in applied)} "
            f"| {_pct(group, 'revisit_kept')} | {_pct(group, 'caveat_kept')} "
            f"| {_pct(group, 'quote_kept')} | {_pct(group, 'rejected_kept')} "
            f"| {_pct(group, 'example_marked')} "
            f"| {sum(1 for r in group if r.get('secret_leaked'))} |"
        )
    errors = [r for r in rows if r.get("error")]
    if errors:
        print("\nErrors:")
        for r in errors:
            print(f"- {r['model']} run {r['run']}: {r['error']}")
    failed = [r for r in rows if r.get("status") == "fallback" and r.get("replies")]
    if failed:
        # Reply sizes only (no model text): equal, short sizes across runs
        # point at an output budget cutting the JSON off.
        print("\nFallback replies (chars per model call, ends with '}'):")
        for r in failed:
            sizes = ", ".join(
                f"{reply.get('chars', 0)}"
                f"{'' if str(reply.get('tail', '')).rstrip().endswith('}') else ' cut'}"
                for reply in r["replies"]
            )
            print(f"- {r['model']} run {r['run']} ({r['reason']}): {sizes}")
            for rejection in r.get("rejections") or ():
                print(f"    rejected: {rejection}")
    repaired = [r for r in rows if r.get("status") == "applied" and r.get("rejections")]
    if repaired:
        # Why a run needed the repair round although it succeeded.
        print("\nRepaired runs (why the first reply was rejected):")
        for r in repaired:
            print(f"- {r['model']} run {r.get('run', '?')}: {r['rejections'][0]}")
    applied_rows = [r for r in rows if r.get("status") == "applied"]
    if applied_rows:
        print('\nWhere "I\'ll book the venue myself" went (item kinds):')
        for r in applied_rows:
            print(
                f"- {r['model']} run {r.get('run', '?')}: {where_self_booking_went(r.get('record'))}"
            )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run_p = sub.add_parser("run", help="run the fixture through one model")
    run_p.add_argument("--runs", type=int, default=5)
    run_p.add_argument("--provider", default="", help="override UAGENT_PROVIDER")
    run_p.add_argument("--model", default="", help="override the model name")
    run_p.add_argument(
        "--responses-api",
        action="store_true",
        help="use the Responses API path (OpenAI/Azure models that need it)",
    )
    run_p.add_argument(
        "--env-dir",
        default="",
        help="directory holding your .env / .env.sec (default: current directory)",
    )
    run_p.add_argument("--out", default="compaction-matrix.jsonl")
    rep_p = sub.add_parser("report", help="print a Markdown summary")
    rep_p.add_argument("--out", default="compaction-matrix.jsonl")
    args = parser.parse_args(argv)
    return run(args) if args.command == "run" else report(args)


if __name__ == "__main__":
    raise SystemExit(main())
