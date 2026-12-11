#!/usr/bin/env python3
"""Pick and run the pull-request tests, optionally as one of N shards.

Used by the ``pull-request-tests`` job in ``.github/workflows/ci.yml``.

- ``plan``: decide from the PR diff (``BASE_SHA``) whether the changed
  area maps to a reviewed set of tests (``selected``) or the full suite
  must run (``full``). Writes ``mode`` to ``$GITHUB_OUTPUT`` when set.
  Needs only git and the standard library (runs before installing).
- ``run --shard K --total N``: run this shard's part. A ``selected`` plan
  runs entirely on shard 1 (other shards do nothing). A ``full`` plan
  collects the whole suite (``pytest --collect-only .``) and gives each
  shard a share of the test files, balanced by test count; every file
  runs in exactly one shard. If collection fails, shard 1 runs the
  whole suite unsharded so the failure is reported.

Keep the maps explicit and conservative: a production change without a
reviewed mapping runs the full suite rather than silently skipping tests.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

# Tests that import the A2A server or its task store. task_store.py is
# only imported by server.py, so both map to the same set.
a2a_server_tests = [
    "tests/test_a2a_advertise.py",
    "tests/test_a2a_agui.py",
    "tests/test_a2a_agui_agents.py",
    "tests/test_a2a_agui_hook_events.py",
    "tests/test_a2a_agui_hooks.py",
    "tests/test_a2a_agui_permission_modes.py",
    "tests/test_a2a_agui_run_options.py",
    "tests/test_a2a_agui_schema.py",
    "tests/test_a2a_agui_sessions.py",
    "tests/test_a2a_agui_stop_hook.py",
    "tests/test_a2a_agui_tools.py",
    "tests/test_a2a_context_continuation.py",
    "tests/test_a2a_credential_store.py",
    "tests/test_a2a_discovery.py",
    "tests/test_a2a_observability_cli.py",
    "tests/test_a2a_pairing.py",
    "tests/test_a2a_servers_discovery.py",
    "tests/test_a2a_sub_agent_jobs.py",
    "tests/test_a2a_task_store.py",
    "tests/test_a2a_task_store_config.py",
    "tests/test_a2a_task_store_contexts.py",
    "tests/test_a2a_task_store_retention.py",
    "tests/test_a2a_task_store_retention_server.py",
    "tests/test_fastapi_telemetry_compat.py",
    "tests/test_local_messaging_tool.py",
    "tests/test_observability_phase3_a2a.py",
    "tests/test_secrets_lazy_backend.py",
    "tests/test_sqlite_task_store.py",
]

# Tests that read the gettext catalogs directly, assert translated
# (non-English) output, or check i18n structure. A change limited to
# .po/.mo/.pot files under src/uagent/locales/ runs these.
locale_tests = [
    "tests/forecast/test_forecast_tool.py",
    "tests/test_ble_i18n_invariants.py",
    "tests/test_computer_use_final_phase.py",
    "tests/test_computer_use_navigation_i18n.py",
    "tests/test_console_view.py",
    "tests/test_coverage_report_i18n.py",
    "tests/test_delete_system_prompt_i18n.py",
    "tests/test_general_tool_loop.py",
    "tests/test_gettext_placeholder_artifacts.py",
    "tests/test_i18n_command_syntax.py",
    "tests/test_i18n_structure_audit.py",
    "tests/test_i18n_validate.py",
    "tests/test_llmcapa_util.py",
    "tests/test_local_peer_i18n.py",
    "tests/test_model_auth_display.py",
    "tests/test_nostr_remote_readback.py",
    "tests/test_nostr_setup.py",
    "tests/test_otel_delivery_status.py",
    "tests/test_package_i18n_invariants.py",
    "tests/test_po_i18n_batch.py",
    "tests/test_po_translation_regressions.py",
    "tests/test_repair_tool_json_i18n.py",
    "tests/test_runtime_banner_audio_model.py",
    "tests/test_runtime_banner_decision.py",
    "tests/test_runtime_identifier_i18n_invariants.py",
    "tests/test_sandbox_cli_option.py",
    "tests/test_search_web_i18n_invariants.py",
    "tests/test_session_resume_time_ranges.py",
    "tests/test_session_resume_tool.py",
    "tests/test_session_search_command.py",
    "tests/test_session_term_index.py",
    "tests/test_shrink_llm.py",
    "tests/test_system_prompt_route_reconcile.py",
    "tests/test_tool_confirmation_unified.py",
    "tests/test_tool_i18n_helper.py",
    "tests/test_tool_json_i18n_batch.py",
    "tests/test_tool_json_specs_i18n.py",
    "tests/test_tool_result_display.py",
    "tests/test_tool_result_standard.py",
    "tests/test_tools_i18n_smoke.py",
    "tests/test_tools_impl_i18n.py",
    "tests/test_tools_utilities_i18n.py",
    "tests/test_translate_text_i18n_invariants.py",
    "tests/test_vision_i18n_invariants.py",
    "tests/test_web_human_ask_parallel.py",
]

# Tests that exercise the skill tools and their bookkeeping (skill
# history, skill objects, :skills / skills_* tools, finish_skill, hooks
# registered by skills) plus the tool-spec and tool-JSON checks every tool
# change must pass. Shared modules with a wider reach (util_message.py,
# util_cmd_session.py, hooks_engine.py) are deliberately not mapped.
skills_tests = [
    "tests/test_a2a_agui_agents.py",
    "tests/test_a2a_agui_hook_events.py",
    "tests/test_a2a_agui_hooks.py",
    "tests/test_a2a_agui_permission_modes.py",
    "tests/test_a2a_agui_run_options.py",
    "tests/test_a2a_agui_stop_hook.py",
    "tests/test_a2a_context_continuation.py",
    "tests/test_a2a_session_store.py",
    "tests/test_agent_skills_object.py",
    "tests/test_agent_skills_object_composition.py",
    "tests/test_agent_skills_object_execution.py",
    "tests/test_agent_skills_object_instances.py",
    "tests/test_agent_skills_shared.py",
    "tests/test_cli_completion.py",
    "tests/test_credential_cli.py",
    "tests/test_execution_broker.py",
    "tests/test_finish_skill_tool_smoke.py",
    "tests/test_hooks_all_events.py",
    "tests/test_hooks_engine.py",
    "tests/test_i18n_structure_audit.py",
    "tests/test_legacy_adapter_retry_coordinator.py",
    "tests/test_llmcapa_util.py",
    "tests/test_logs_load_count_consistency.py",
    "tests/test_memory_consolidation_session_end.py",
    "tests/test_memory_pr1_reliability.py",
    "tests/test_mxc_backend.py",
    "tests/test_otel_delivery_status.py",
    "tests/test_plugin_system.py",
    "tests/test_registry_generation_options.py",
    "tests/test_response_command.py",
    "tests/test_role_file.py",
    "tests/test_runtime_banner_audio_model.py",
    "tests/test_runtime_banner_decision.py",
    "tests/test_runtime_instructions_defer.py",
    "tests/test_sandbox_cli_option.py",
    "tests/test_session_command_dispatch.py",
    "tests/test_session_portability.py",
    "tests/test_session_search_command.py",
    "tests/test_session_sqlite_commands.py",
    "tests/test_short_log_clean.py",
    "tests/test_shrink_llm.py",
    "tests/test_skill_command_hint.py",
    "tests/test_skill_frontmatter_hooks.py",
    "tests/test_skill_history_reconcile.py",
    "tests/test_skill_lifecycle.py",
    "tests/test_skill_object_executor.py",
    "tests/test_skill_object_tool.py",
    "tests/test_skill_owner_tracking.py",
    "tests/test_skill_system_message.py",
    "tests/test_skills_apm_scan.py",
    "tests/test_skills_command_confirmation.py",
    "tests/test_skills_tools.py",
    "tests/test_tool_confirmation_unified.py",
    "tests/test_tool_coverage.py",
    "tests/test_tool_json_i18n_batch.py",
    "tests/test_tool_json_specs_i18n.py",
    "tests/test_tool_manifest.py",
    "tests/test_tool_result_standard.py",
    "tests/test_tools_i18n_smoke.py",
    "tests/test_tools_utilities_i18n.py",
    "tests/test_util_cmd_auto.py",
    "tests/test_util_tools_ls_glob.py",
    "tests/test_web_loaded_session_runtime.py",
    "tests/test_web_remote_command_policy.py",
    "tests/test_web_sandbox_lifecycle_hooks.py",
]

_SKILL_SOURCES = [
    "src/uagent/tools/agent_skills_object.py",
    "src/uagent/tools/agent_skills_shared.py",
    "src/uagent/tools/finish_skill_tool.py",
    "src/uagent/tools/skill_history.py",
    "src/uagent/tools/skill_object_tool.py",
    "src/uagent/tools/skills_apm_tool.py",
    "src/uagent/tools/skills_install_tool.py",
    "src/uagent/tools/skills_lifecycle_tool.py",
    "src/uagent/tools/skills_list_tool.py",
    "src/uagent/tools/skills_load_tool.py",
    "src/uagent/tools/skills_mp_search_tool.py",
    "src/uagent/tools/skills_read_file_tool.py",
    "src/uagent/tools/skills_uninstall_tool.py",
    "src/uagent/tools/skills_validate_tool.py",
]

source_tests = {
    "src/uagent/a2a/server.py": a2a_server_tests,
    "src/uagent/a2a/task_store.py": a2a_server_tests,
    "src/uagent/cli_impl/main.py": [
        "tests/test_nostr_remote_interrupt.py",
        "tests/test_nostr_remote_status.py",
    ],
    "src/uagent/nostr_remote_dispatch.py": [
        "tests/test_nostr_remote_dispatch.py",
    ],
    "src/uagent/nostr_remote_outbox.py": [
        "tests/test_nostr_remote_outbox.py",
        "tests/test_nostr_remote_reply.py",
    ],
    "src/uagent/nostr_remote_runtime.py": [
        "tests/test_nostr_remote_runtime.py",
        "tests/test_nostr_remote_outbox_runtime.py",
        "tests/test_nostr_remote_reply.py",
        "tests/test_nostr_remote_status.py",
    ],
    "src/uagent/runtime/memory_scope.py": [
        "tests/test_memory_scope_metadata.py",
        "tests/test_memory_projection.py",
        "tests/test_memory_v2_acceptance.py",
        "tests/test_memory_v3_projection.py",
        "tests/test_memory_v3_web_api.py",
    ],
    "src/uagent/web_impl/routes_api.py": [
        "tests/test_memory_v3_web_api.py",
        "tests/test_web_authorization_hardening.py",
        "tests/test_web_memory_store_lifetime.py",
        "tests/test_web_room_lifecycle.py",
        "tests/test_web_session_portability.py",
        "tests/test_observability_phase4_trace_query_final_revalidation.py",
        "tests/test_observability_phase4_trace_query_projection.py",
        "tests/test_observability_phase4_trace_query_route.py",
    ],
}
for _path in _SKILL_SOURCES:
    source_tests[_path] = skills_tests

# Translation-only JSON catalogs of the skill tools.
json_tests = {
    _path[: -len(".py")] + ".json": skills_tests + locale_tests
    for _path in _SKILL_SOURCES
}


def documentation(path: str) -> bool:
    return (
        path in {"AGENTS.md", "tests/README.md"}
        or (
            "/" not in path
            and path.startswith(("README", "CHANGELOG"))
            and path.endswith(".md")
        )
        or (path.startswith("docs/") and path.endswith(".md"))
        or (path.startswith("src/uagent/docs/") and path.endswith(".md"))
    )


def _all_exist(tests: list[str]) -> bool:
    return all(Path(test).is_file() for test in tests)


def plan(changed: list[str]) -> tuple[list[str] | None, str | None]:
    """Return ``(selected_tests, None)`` or ``(None, full_suite_reason)``."""
    selected: set[str] = set()
    for path in changed:
        if documentation(path):
            continue
        # A CI workflow change (or a refreshed durations record, which only
        # changes how the full suite is split) is exercised by GitHub
        # Actions itself. If it
        # is the only non-documentation change, the empty selection below
        # still falls back to the full suite. A change to this script is
        # unclassified on purpose: it changes the selection, so it runs
        # the full suite (sharded).
        if path in {".github/workflows/ci.yml", str(DURATIONS_PATH)}:
            continue
        if path.startswith("tests/test_") and path.endswith(".py"):
            if Path(path).is_file():
                selected.add(path)
                continue
            return None, f"changed test is absent from checkout: {path}"
        if path.startswith("src/uagent/locales/") and path.endswith(
            (".po", ".mo", ".pot")
        ):
            if _all_exist(locale_tests):
                selected.update(locale_tests)
                continue
            return None, "a locale test is absent from checkout"
        if path in json_tests:
            if _all_exist(json_tests[path]):
                selected.update(json_tests[path])
                continue
            return None, f"a mapped test is absent from checkout: {path}"
        if path.startswith("src/uagent/") and path.endswith(".py"):
            mapped = source_tests.get(path)
            if mapped and _all_exist(mapped):
                selected.update(mapped)
                continue
            return None, f"no reviewed test mapping for source file: {path}"
        return None, f"unclassified changed path: {path}"
    if not selected:
        return None, "no changed-area tests were selected"
    return sorted(selected), None


def changed_files() -> list[str]:
    base = subprocess.check_output(
        ["git", "merge-base", "HEAD", os.environ["BASE_SHA"]], text=True
    ).strip()
    return subprocess.check_output(
        ["git", "diff", "--name-only", "--no-renames", base, "HEAD"], text=True
    ).splitlines()


_COUNT_LINE = re.compile(r"^(?P<path>\S+\.py): (?P<count>\d+)$")


def parse_collection(output: str) -> dict[str, int]:
    """Test count per file from ``pytest --collect-only -q``/``-qq`` output."""
    counts: dict[str, int] = {}
    for raw in output.splitlines():
        line = raw.strip()
        if "::" in line:
            path = line.split("::", 1)[0]
            if path.endswith(".py"):
                counts[path] = counts.get(path, 0) + 1
            continue
        match = _COUNT_LINE.match(line)
        if match:
            path = match.group("path")
            counts[path] = counts.get(path, 0) + int(match.group("count"))
    return counts


DURATIONS_PATH = Path("scripts/ci_test_durations.json")
JUNIT_DIR = Path("test-results")


def load_durations(path: Path = DURATIONS_PATH) -> dict[str, float]:
    """Seconds per test file from the last recorded full run ({} if none)."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    files = raw.get("files") if isinstance(raw, dict) else None
    if not isinstance(files, dict):
        return {}
    return {
        str(name): float(seconds)
        for name, seconds in files.items()
        if isinstance(seconds, (int, float))
        and not isinstance(seconds, bool)
        and seconds >= 0
    }


def file_weights(
    counts: dict[str, int], durations: dict[str, float] | None = None
) -> dict[str, float]:
    """Expected cost per collected file.

    A file with a recorded duration weighs its seconds. A file without
    one (new, or renamed since the record) weighs its test count times
    the average seconds per test of the recorded files, so stale data
    degrades towards the plain count split instead of skewing it. With
    no usable record at all, the weight is the test count.
    """
    durations = durations or {}
    known = [path for path in counts if path in durations]
    known_tests = sum(counts[path] for path in known)
    if not known or known_tests <= 0:
        return {path: float(count) for path, count in counts.items()}
    per_test = sum(durations[path] for path in known) / known_tests
    return {
        path: (durations[path] if path in durations else count * per_test)
        for path, count in counts.items()
    }


def shard_files(
    counts: dict[str, int],
    total: int,
    durations: dict[str, float] | None = None,
) -> list[list[str]]:
    """Greedy split by expected cost (largest first, then by path).

    The cost is :func:`file_weights` (recorded seconds, else test count).
    """
    weights = file_weights(counts, durations)
    shards: list[list[str]] = [[] for _ in range(total)]
    loads = [0.0] * total
    for path, weight in sorted(weights.items(), key=lambda kv: (-kv[1], kv[0])):
        index = min(range(total), key=lambda i: (loads[i], i))
        shards[index].append(path)
        loads[index] += weight
    return [sorted(files) for files in shards]


def junit_file_seconds(xml_paths: list[Path]) -> dict[str, float]:
    """Sum testcase times per file from xunit1 JUnit reports.

    ``run`` writes the reports with ``junit_family=xunit1``, whose
    testcases carry a ``file`` attribute (relative to the rootdir).
    """
    import xml.etree.ElementTree as ElementTree

    seconds: dict[str, float] = {}
    for xml_path in xml_paths:
        try:
            tree = ElementTree.parse(xml_path)
        except (OSError, ElementTree.ParseError):
            continue
        for case in tree.iter("testcase"):
            name = case.get("file")
            if not name:
                continue
            try:
                value = float(case.get("time") or 0.0)
            except ValueError:
                continue
            seconds[name] = seconds.get(name, 0.0) + value
    return seconds


def _pytest(args: list[str]) -> int:
    command = [sys.executable, "-m", "pytest", "-q", *args, "--durations=30"]
    return subprocess.call(command)


def cmd_plan() -> int:
    tests, reason = plan(changed_files())
    mode = "full" if reason else "selected"
    if reason:
        print(f"Plan: full suite ({reason})", flush=True)
    else:
        print("Plan: changed-area tests:", *tests, sep="\n  ", flush=True)
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"mode={mode}\n")
    return 0


def cmd_run(shard: int, total: int) -> int:
    tests, reason = plan(changed_files())
    if not reason:
        if shard != 1:
            print(f"Shard {shard}/{total}: changed-area tests run on shard 1.")
            return 0
        print("Running changed-area tests:", *tests, sep="\n  ", flush=True)
        return _pytest(tests)

    print(f"Running full suite, shard {shard}/{total}: {reason}", flush=True)
    collected = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "."],
        capture_output=True,
        text=True,
    )
    counts = parse_collection(collected.stdout)
    if collected.returncode != 0 or not counts:
        if shard != 1:
            print("Collection failed; shard 1 runs the whole suite.")
            return 0
        print(collected.stdout[-4000:], collected.stderr[-4000:], sep="\n")
        return _pytest(["."])
    durations = load_durations()
    weights = file_weights(counts, durations)
    shards = shard_files(counts, total, durations)
    files = shards[shard - 1]
    tests_in_shard = sum(counts[path] for path in files)
    basis = "recorded durations" if durations else "test counts"
    estimates = ", ".join(f"{sum(weights[p] for p in part):.0f}" for part in shards)
    print(
        f"Shard {shard}/{total}: {len(files)} files, {tests_in_shard} of "
        f"{sum(counts.values())} tests (split by {basis}; estimated cost per "
        f"shard: {estimates})",
        flush=True,
    )
    if not files:
        return 0
    # Per-file timings for refreshing scripts/ci_test_durations.json
    # (``durations`` subcommand); uploaded as an artifact by the workflow.
    JUNIT_DIR.mkdir(exist_ok=True)
    report = JUNIT_DIR / f"shard-{shard}.xml"
    return _pytest([*files, f"--junitxml={report}", "-o", "junit_family=xunit1"])


def cmd_durations(reports: list[str], output: str) -> int:
    """Write per-file seconds from JUnit reports to the durations file."""
    paths: list[Path] = []
    for item in reports:
        path = Path(item)
        paths.extend(sorted(path.rglob("*.xml")) if path.is_dir() else [path])
    seconds = junit_file_seconds(paths)
    if not seconds:
        print("No testcase timings found.", file=sys.stderr)
        return 1
    payload = {
        "note": (
            "Seconds per test file from a full pull-request-tests run; "
            "used to balance the shards. Refresh with: python "
            "scripts/ci_pr_tests.py durations <junit reports>"
        ),
        "files": {name: round(seconds[name], 2) for name in sorted(seconds)},
    }
    Path(output).write_text(
        json.dumps(payload, indent=1, sort_keys=False) + "\n", encoding="utf-8"
    )
    print(f"Wrote {len(seconds)} files, {sum(seconds.values()):.0f}s total to {output}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("plan")
    run = sub.add_parser("run")
    run.add_argument("--shard", type=int, default=1)
    run.add_argument("--total", type=int, default=1)
    durations = sub.add_parser("durations")
    durations.add_argument("reports", nargs="+", help="JUnit XML files or folders")
    durations.add_argument("--output", default=str(DURATIONS_PATH))
    args = parser.parse_args(argv)
    if args.command == "plan":
        return cmd_plan()
    if args.command == "durations":
        return cmd_durations(args.reports, args.output)
    if not 1 <= args.shard <= args.total:
        parser.error("--shard must be between 1 and --total")
    return cmd_run(args.shard, args.total)


if __name__ == "__main__":
    raise SystemExit(main())
