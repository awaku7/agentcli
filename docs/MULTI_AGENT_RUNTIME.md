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

### Several changes at the same time

The model has a tool, `parallel_edits`, for requests that hold two to four independent changes. It notices them by itself: the tool is loaded from the start, and one line of the system prompt says when to use it. Users ask as usual, for example "fix the login error and add a search box", and read what is done at the same time and what has ended. It is the same in the CLI, GUI, Web and A2A.

1. The files as they are now, with uncommitted changes and new files, become a commit that no branch points to. The user's index, branch and files are not touched.
1. Each change gets a Git worktree of that commit and an agent of its own. The agent has the read-only tools except `code_map` (it writes result files), and `create_file`, `replace_in_file` and `apply_patch`. It has no shell. Every path has to be inside its worktree, also after links are followed, and Git's own data is refused. The usual policies, hooks and confirmations apply.
1. When all have ended, their changes are put into the user's files one after another, uncommitted, and the worktrees are removed. Each change is merged by Git with the files at the start as the common base, as a whole or not at all.
1. A change that overlaps with an earlier one, or with what the user changed meanwhile, and a change that an agent did not finish are not applied. The main agent gets their diffs and makes them itself. It also runs the tests, which the agents cannot.

- **Not possible** without a Git repository that has a commit, with submodules, in a sandboxed session, or with more than 100 MB of files that Git does not track. The model is then told to make the changes one after another. Embedded mode does not offer the tool.
- **Stop** (F12) ends the turn at once and changes nothing.
- **Taking a change back:** the result names a patch per change; `git apply -R <patch>` in the root of the repository. Patches stay in the state directory for 14 days.
- Ignored files, such as `node_modules` or `.env`, are missing in the worktrees.
- Several agents need more tokens than one that works through the same changes. To switch it off, write into your `AGENTS.md` that `parallel_edits` is not to be used.

Providers without native tool calls (Claude, Gemini, Vertex AI, Grok and the Messages and Converse transports) get the tool schemas in the prompt and answer with JSON between `<tool_call>` tags, because the older `tool(arg="value")` form cannot carry source code.

`runtime/worktree_task.py` makes the snapshot and the worktrees; `tests/test_parallel_edits_entry_points.py` runs one turn per entry point.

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
