from __future__ import annotations

from uagent.providers.provider_caps import (
    DEFAULT_PROVIDER_REGISTRY,
    supports_generate_image_continuation,
)
from uagent.tools.tool_policy import (
    SideEffect,
    default_confirmation_callback,
    policy_for,
)


def test_tool_policy_defaults_to_conservative_side_effects() -> None:
    assert policy_for("calculator").side_effect is SideEffect.READ_ONLY
    assert policy_for("gmail_send").requires_confirmation
    assert policy_for("delete_file").side_effect is SideEffect.DESTRUCTIVE
    assert policy_for("delete_files").side_effect is SideEffect.DESTRUCTIVE
    assert policy_for("unknown_future_tool").parallel_safe is False


def test_lint_format_fix_requires_common_confirmation() -> None:
    check_policy = policy_for("lint_format", {"tools": ["ruff"], "mode": "check"})
    fix_policy = policy_for("lint_format", {"tools": ["black"], "mode": "fix"})

    assert check_policy.side_effect is SideEffect.READ_ONLY
    assert check_policy.parallel_safe
    assert not check_policy.requires_confirmation
    assert fix_policy.side_effect is SideEffect.DESTRUCTIVE
    assert fix_policy.requires_confirmation


def test_parallel_policy_classifies_read_only_cloud_api_calls() -> None:
    read_only_calls = (
        ("aws_api", {"action": "list_services"}),
        ("aws_api", {"action": "list_operations", "include_write": True}),
        ("aws_api", {"action": "call", "operation": "DescribeInstances"}),
        ("azure_api", {"action": "list_providers"}),
        ("azure_api", {"action": "call", "method": "GET"}),
        ("gcp_api", {"action": "list_methods", "include_write": True}),
        ("gcp_api", {"action": "call", "method": "get"}),
    )
    for tool_name, args in read_only_calls:
        policy = policy_for(tool_name, args)
        assert policy.side_effect is SideEffect.READ_ONLY, (tool_name, args)
        assert policy.parallel_safe, (tool_name, args)

    writes = (
        ("aws_api", {"action": "call", "operation": "RunInstances"}),
        ("azure_api", {"action": "call", "method": "DELETE"}),
        ("gcp_api", {"action": "call", "method": "insert"}),
    )
    for tool_name, args in writes:
        assert not policy_for(tool_name, args).parallel_safe, (tool_name, args)


def test_parallel_policy_classifies_read_only_git_and_archive_actions() -> None:
    for command in ("status", "diff", "log", "rev-list"):
        policy = policy_for("git_ops", {"command": command})
        assert policy.side_effect is SideEffect.READ_ONLY
        assert policy.parallel_safe
    for command in ("add", "commit", "checkout", "push", "fetch"):
        assert not policy_for("git_ops", {"command": command}).parallel_safe

    for action in ("list", "view"):
        policy = policy_for("zip_ops", {"action": action})
        assert policy.side_effect is SideEffect.READ_ONLY
        assert policy.parallel_safe
    for action in ("create", "extract"):
        assert not policy_for("zip_ops", {"action": action}).parallel_safe


def test_generate_prompt_is_parallel_safe_read_only() -> None:
    policy = policy_for("generate_prompt", {"path": "notes.txt"})
    assert policy.side_effect is SideEffect.READ_ONLY
    assert policy.parallel_safe


def test_delete_file_preview_never_requires_destructive_confirmation() -> None:
    previews = (
        {"filename": "example.txt", "dry_run": True},
        {"filename": "*.org"},
        {"path": ["example.txt", "backup*.org"]},
        {"filenames": ["*.org"]},
    )
    for args in previews:
        for tool_name in ("delete_file", "delete_files"):
            policy = policy_for(tool_name, args)
            assert policy.side_effect is SideEffect.READ_ONLY
            assert not policy.requires_confirmation

    deletes = (
        {"filename": "example.txt", "dry_run": False},
        {"filename": "example.txt"},
        {"filename": "*.org", "dry_run": False},
        {"filename": "example.txt", "confirmed": True},
        {"filename": "example.txt", "dry_run": "true"},
    )
    for args in deletes:
        for tool_name in ("delete_file", "delete_files"):
            policy = policy_for(tool_name, args)
            assert policy.side_effect is SideEffect.DESTRUCTIVE
            assert policy.requires_confirmation


def test_apply_patch_deletion_requires_confirmation() -> None:
    deletion = "--- a/old.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-gone\n"
    modify = "--- a/f.txt\n+++ b/f.txt\n@@ -1 +1 @@\n-a\n+b\n"

    preview = policy_for("apply_patch", {"patch_text": deletion, "dry_run": True})
    assert preview.side_effect is SideEffect.IDEMPOTENT_WRITE
    assert not preview.requires_confirmation

    defaulted = policy_for("apply_patch", {"patch_text": deletion})
    assert not defaulted.requires_confirmation

    real = policy_for("apply_patch", {"patch_text": deletion, "dry_run": False})
    assert real.side_effect is SideEffect.DESTRUCTIVE
    assert real.requires_confirmation

    edit = policy_for("apply_patch", {"patch_text": modify, "dry_run": False})
    assert edit.side_effect is SideEffect.IDEMPOTENT_WRITE
    assert not edit.requires_confirmation


def test_delete_file_dispatcher_preserves_confirmation_gate(monkeypatch) -> None:
    from uagent import tools
    from uagent.runtime.policy_engine import PolicyDecision, UnifiedPolicy

    class _AllowPolicy:
        def decide(self, _name: str, _args: dict) -> PolicyDecision:
            return PolicyDecision.ALLOW

    calls = []
    monkeypatch.setattr(tools, "_ensure_loaded", lambda: None)
    monkeypatch.setitem(tools._RUNNERS, "delete_file", lambda _args: "ran")
    monkeypatch.setattr(tools, "_emit_tool_trace", lambda *_args: None)
    monkeypatch.setattr(
        UnifiedPolicy,
        "from_environment",
        classmethod(lambda cls: _AllowPolicy()),
    )
    monkeypatch.setattr(
        tools,
        "_CONFIRMATION_CALLBACK",
        lambda name, args, policy: calls.append((name, args, policy)) or False,
    )

    # Preview reaches the runner without an interactive confirmation.
    assert (
        tools.run_tool("delete_file", {"filename": "example.txt", "dry_run": True})
        == "ran"
    )
    assert calls == []

    # Execution must still stop if approval is refused, even when a model
    # provides confirmed=True in the tool arguments.
    assert (
        tools.run_tool("delete_file", {"filename": "example.txt", "dry_run": False})
        == "[tool policy] confirmation denied"
    )
    assert (
        tools.run_tool("delete_file", {"filename": "example.txt", "confirmed": True})
        == "[tool policy] confirmation denied"
    )
    assert len(calls) == 2


def test_provider_registry_distinguishes_unknown_capability() -> None:
    openai = DEFAULT_PROVIDER_REGISTRY.resolve("openai")
    llama_cpp = DEFAULT_PROVIDER_REGISTRY.resolve("llama_cpp")
    unknown = DEFAULT_PROVIDER_REGISTRY.resolve("future-provider")
    assert openai.supports_tools
    assert llama_cpp.supports_tools
    assert "tools" in llama_cpp.capabilities
    assert "unknown" not in openai.capabilities
    assert unknown.capabilities == frozenset({"unknown"})
    assert not unknown.supports_tools


def test_generate_image_continuation_is_provider_capability() -> None:
    assert supports_generate_image_continuation("meta")
    assert supports_generate_image_continuation("claude")
    assert not supports_generate_image_continuation("openai")
    assert not supports_generate_image_continuation("future-provider")


def test_provider_registry_classifies_auth_requirements() -> None:
    assert (
        DEFAULT_PROVIDER_REGISTRY.resolve("ollama").auth_requirement == "local_endpoint"
    )
    assert (
        DEFAULT_PROVIDER_REGISTRY.resolve("llama_cpp").auth_requirement
        == "local_endpoint"
    )
    assert (
        DEFAULT_PROVIDER_REGISTRY.resolve("lmstudio").auth_requirement
        == "local_endpoint"
    )
    assert (
        DEFAULT_PROVIDER_REGISTRY.resolve("vllm").auth_requirement == "local_endpoint"
    )
    assert (
        DEFAULT_PROVIDER_REGISTRY.resolve("bedrock").auth_requirement
        == "cloud_credentials"
    )
    assert DEFAULT_PROVIDER_REGISTRY.resolve("openai").auth_requirement == "api_key"
    assert (
        DEFAULT_PROVIDER_REGISTRY.resolve("future-provider").auth_requirement
        == "unknown"
    )


def test_provider_registry_exposes_deterministic_metadata() -> None:
    specs = DEFAULT_PROVIDER_REGISTRY.list()
    assert [spec.name for spec in specs] == sorted(spec.name for spec in specs)
    openai = DEFAULT_PROVIDER_REGISTRY.resolve("openai")
    assert openai.credential_sources == ("credential_store", "environment")
    assert openai.routing_policy == "default"
    assert openai.cost_hint is None
    assert openai.context_limit is None


def test_default_confirmation_uses_human_ask(monkeypatch) -> None:
    monkeypatch.delenv("UAGENT_CONFIRM_TOOLS", raising=False)
    monkeypatch.setattr(
        "uagent.tools.human_ask_tool.run_tool",
        lambda _args: '{"user_reply": "yes", "cancelled": false}',
    )
    assert default_confirmation_callback("delete_file", {}, policy_for("delete_file"))

    monkeypatch.setattr(
        "uagent.tools.human_ask_tool.run_tool",
        lambda _args: '{"user_reply": "no", "cancelled": false}',
    )
    assert not default_confirmation_callback(
        "delete_file", {}, policy_for("delete_file")
    )


def test_rename_dispatch_confirmation_suppresses_inner_duplicate(monkeypatch) -> None:
    from uagent import tools
    from uagent.runtime.policy_engine import PolicyDecision, UnifiedPolicy

    seen: dict[str, object] = {}

    class _AllowPolicy:
        def decide(self, _name: str, _args: dict) -> PolicyDecision:
            return PolicyDecision.ALLOW

    def _runner(args: dict) -> str:
        seen.update(args)
        return "runner called"

    monkeypatch.setattr(tools, "_ensure_loaded", lambda: None)
    monkeypatch.setitem(tools._RUNNERS, "rename_path", _runner)
    monkeypatch.setattr(tools, "_emit_tool_trace", lambda *_args: None)
    monkeypatch.setattr(
        UnifiedPolicy,
        "from_environment",
        classmethod(lambda cls: _AllowPolicy()),
    )
    monkeypatch.setattr(tools, "_CONFIRMATION_CALLBACK", lambda *_args: True)

    result = tools.run_tool(
        "rename_path",
        {
            "src": "source.txt",
            "dst": "destination.txt",
            # A caller-supplied value must not be treated as approval.
            "_uagent_policy_confirmation_granted": False,
        },
    )

    assert result == "runner called"
    from uagent.tools.tool_policy import CONFIRMATION_GRANTED_TOKEN

    assert seen["_uagent_policy_confirmation_granted"] is CONFIRMATION_GRANTED_TOKEN
