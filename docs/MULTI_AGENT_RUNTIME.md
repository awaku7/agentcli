# Multi-Agent and Remote Runtime

## Local orchestration

`uagent.runtime.multi_agent.run_agents()` runs independent agent tasks concurrently and returns results keyed by stable agent names.

```python
result = await run_agents([
    AgentTask("research", research_agent),
    AgentTask("review", review_agent),
])
```

Set `fail_fast=False` to collect exceptions as result values for reporting. Duplicate agent names are rejected.

### Tasks with their own worktree

`AgentTask(..., workspace_mode="worktree")` runs a task in a Git worktree of its own, made by the `WorkspaceManager` passed as `workspace_manager`. No CLI, GUI, Web or A2A command starts such a task yet; the mode is for code that calls `run_agents()`.

The process has one working directory, which stays that of the parent. Inside the task:

- Relative paths in tool arguments mean the worktree. The tool dispatcher makes them absolute (`path_alias_shared.resolve_workspace_args`), so a new tool needs nothing special for the argument names listed there. A tool that starts from the working directory without an argument has to use `current_workdir()`, `current_workdir_root()` or `resolve_workspace_path()` from `runtime/workspace_context.py` instead of `os.getcwd()`.
- Absolute paths and paths that start with `~` are used as they are, also when they lead to the parent. Files under the user's home, such as plugins, skills and settings, are shared.
- Instruction files (`AGENTS.md` and others) are those of the worktree.
- These keep using the parent on purpose: saved results (`artifact_read`, `artifact_info`; `artifact_export` writes its copy to the worktree), project skills and plugins, which the process loaded at startup, and `set_timer`, which runs later, when the worktree may be gone. `tests/test_workspace_tool_paths.py` lists every tool that may read the process directory.
- Do not give such a task the `change_workdir` tool: it moves the whole process, not the task.

A finished, failed or cancelled task keeps its worktree, marked `completed`; nothing deletes it automatically. To clean up, look at `list_workspaces()` and `status(workspace_id)`, take over what you need, then call `remove(workspace_id, confirmed=True)`. It refuses a worktree with uncommitted changes or with commits of its own, and it always keeps the branch. `retain(workspace_id)` marks one to keep, and `reconcile()` compares the records with Git after a crash without deleting anything.

## Remote A2A runtime

`RemoteAgentRuntime` wraps the A2A client for a remote agent endpoint:

```python
runtime = RemoteAgentRuntime(base_url="https://agent.example.com", token=token)
try:
    task = runtime.submit("summarize this", return_immediately=True)
finally:
    runtime.close()
```

Authentication uses the shared CredentialStore when supplied. Stable protocol values and error codes are not localized; user-facing clients should translate only their presentation.

`RemoteAgentRuntime` supports retry with bounded backoff, task polling via `wait()`, SSE task subscription via `subscribe()`, listing, cancellation, and remote checkpoint get/save. Remote execution remains subject to A2A authentication, ToolPolicy, Enterprise Policy, cancellation, and task-store behavior on the remote server.
