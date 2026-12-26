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

### A sub-agent that writes in its own worktree

`run_sub_agent` with `permission_level="worktree_write"` creates and edits files in a new Git worktree, so the user's checkout stays as it is. It is the same in the CLI, GUI, Web and A2A, because all of them run the tool through the same dispatcher. Users ask for it in words, for example "try that fix in a separate worktree".

- **Tools:** the read-only ones except `code_map` (it writes result files), `create_file`, `replace_in_file` and `apply_patch`. No shell, so it cannot run tests. A role's tool list narrows this further.
- **Limits:** every path has to be inside the worktree, also after links are followed, and Git's own data is refused. The usual policies, hooks and confirmations apply too; a run in plan mode refuses the call.
- **Start:** the repository needs a commit and no uncommitted changes, otherwise the call is refused before anything is created. Submodules and sandboxed sessions are not supported.
- **End:** the user sees the folder, the branch, the changed files, and how to merge or discard them. The tool result has the same in `d.worktree`. The changes are not committed, and nothing is merged or deleted automatically, also after a failure or a stop. Only a worktree in which nothing was changed is removed, with its branch.
- **Turns:** 20 per round and 300 seconds per request by default, instead of 3 and 120.
- `run_sub_agent_chain` and background jobs refuse this level.

Providers without native tool calls (Claude, Gemini, Vertex AI, Grok and the Messages and Converse transports) get the tool schemas in the prompt and answer with JSON between `<tool_call>` tags, because the older `tool(arg="value")` form cannot carry source code.

`runtime/worktree_task.py` makes and binds the worktree; `tests/test_worktree_entry_points.py` runs one turn per entry point.

### Tasks with their own worktree

`AgentTask(..., workspace_mode="worktree")` runs a task in a Git worktree of its own, made by the `WorkspaceManager` passed as `workspace_manager`. This is for code that calls `run_agents()`; the section above is for users.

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
