# UAG Workspace Manager 設計

- 状態: 設計提案。Phase 1基盤とPhase 2のexecution-context試作を実装済み
- 対象: ローカルGitリポジトリで実行するUAGセッション、サブエージェント、ファイル変更
- 関連: `docs/design/NEW_ARCHITECTURE.md` の Artifact & Workspace Manager

Phase 1ではWorkspaceManagerのruntime APIとGit worktreeのregistry管理を実装した。Phase 2では`AgentTask`/`run_agents()`の明示的なworktree割当、task-scoped workspace context、主要なファイル編集・コマンド実行toolへのroot伝播を試作した。`run_sub_agent` の `permission_level="worktree_write"` で既存のSub-Agentに接続した（`docs/MULTI_AGENT_RUNTIME.md`）。ユーザー向けworkspaceコマンド、WorkspaceCheckpoint/rewindは未実装。managed worktree内への書き込みではUAGが自動生成する`.org`バックアップを抑止し、明示的にworktree外を指定した書き込みと`shared`では既存動作を維持する。既存の`.org*`ファイルは自動削除しない。

## 1. 目的

Git worktreeによるタスク間の作業分離と、作業ファイルを安全に戻せるチェックポイントを提供する。既存の会話・コンテキストcheckpointとは区別し、ファイル状態を扱うcheckpointを **WorkspaceCheckpoint** と呼ぶ。

この設計は、次の二つを一つのWorkspace管理境界にまとめる。

1. 並列エージェントが同じ作業ツリーを編集することによる衝突を避ける。
1. Gitコミットやブランチ履歴を変更せず、ユーザーの確認を経てファイル状態を復元する。

## 2. 現状との接続

- `src/uagent/tools/git_ops_tool.py` はGit操作を許可リスト方式で提供し、引数制限と危険なオプションのガードを持つ。
- `src/uagent/tools/git_review_tool.py` はリポジトリを変更せず、変更ファイルや秘密情報の可能性を検査する。
- `uagent.runtime.multi_agent.run_agents()` は独立したagent taskを並行実行できる。
- SessionStoreと構造化compactionのcheckpointは会話・agent stateの永続化用であり、作業ファイルの巻き戻し機能ではない。
- `docs/design/NEW_ARCHITECTURE.md` はWorkspace Managerと後期フェーズのworktree連携を想定している。

Workspace Managerはこれらを置き換えない。Git操作は引き続き既存Gitツールを使い、Workspace Managerは作業場所のライフサイクルと復元点を管理する。

## 3. 設計原則

1. **既存動作を変えない**: 既定は `shared` workspace。分離は明示指定または設定によるopt-inとする。
1. **Git履歴を破壊しない**: 自動でcommit、reset、merge、force pushを行わない。
1. **作業を暗黙に捨てない**: dirtyまたは未統合のworktreeを自動削除しない。
1. **タスク単位のコンテキスト**: workspace pathはagent taskに紐づける。プロセス全体のworkdirを一時変更して代用しない。
1. **復元は確認制**: 巻き戻し対象を先に表示し、明示確認後に変更する。
1. **秘密情報は送信しない**: snapshotの内容をLLM、ログ、通常のtool resultに含めない。
1. **worktreeはsandboxではない**: 絶対パスやネットワーク、他のツールへのアクセス制限は別途sandbox/policyで行う。

## 4. 用語と状態

### 4.1 Workspace

agent taskの作業ルート。次のモードを持つ。

- `shared`: 現在の作業ディレクトリを使う。後方互換の既定値。
- `worktree`: 専用のGit linked worktreeを割り当てる。

### 4.2 Workspace状態

- `preparing`: Git検査・worktree作成中
- `active`: taskが利用中
- `completed`: taskは終了したがworkspaceは保持中
- `retained`: ユーザーが残すことを選択
- `cleanup_pending`: 削除要求はあるが、dirty等のため保留
- `failed`: 作成または復旧に失敗。実状態の確認が必要

dirty/clean、未統合commitの有無は状態値に固定せず、Gitの実状態から都度導出する。

### 4.3 WorkspaceCheckpoint

特定workspaceの特定時点における、復元可能なファイル状態とindex状態の記録。会話履歴の巻き戻しは含まない。

## 5. 構成

実装コンポーネント案:

- `src/uagent/runtime/workspace_manager.py`
  - Git root/common dirの解決、workspaceの作成・一覧・検査・保持・削除。
  - Gitを `subprocess` のargvで起動し、shell文字列を組み立てない。
  - canonical path検証と、同一Git common dir単位の排他制御を行う。
- `src/uagent/runtime/workspace_snapshot.py`
  - checkpoint取得、差分生成、競合検査、確認済み復元。
- SessionStoreまたは同じ永続化境界にWorkspace metadataを保存。
- task実行コンテキストに `workspace_id` と `workspace_root` を追加し、子agentやtool dispatchへ明示的に伝播する。
- ユーザー向けのworkspace管理コマンド／toolを追加する。任意のGit引数を受ける汎用コマンドにはしない。

workspace rootは相対パス解決や対応ツールの作業場所として使う。Workspace Manager単独では、全toolがroot外を読書きできないことを保証しない。厳密な隔離が必要なremote実行には既存sandbox/policyを併用する。

## 6. 永続データ

SessionStoreに以下に相当するレコードを保存する。実テーブル名・migration方法は既存Store規約に合わせる。

### 6.1 WorkspaceRecord

- `workspace_id`
- `session_id`, `task_id`, `agent_name`
- `mode`
- `repo_root`（canonical path）および `git_common_dir`
- `workspace_path`
- `branch_name`, `base_commit`
- `state`
- `created_at`, `updated_at`, `completed_at`
- `last_error_code`（秘密値や任意のtool出力は格納しない）

### 6.2 WorkspaceCheckpointRecord

- `checkpoint_id`, `workspace_id`, `session_id`, `task_id`
- `created_at`, `completed_at`
- `pre_manifest_ref`, `post_manifest_ref`
- `saved_index_ref`（復元対象とする場合）
- `included_paths`, `excluded_paths`, `total_bytes`
- `status`: `captured` / `partial` / `restored` / `conflict` / `expired`

snapshot payloadはmetadata DBへ平文で格納しない。ローカル専用のsnapshot storeに保存し、利用可能なUAGローカル鍵で暗号化する。暗号化鍵が利用できない場合、file rewindを無効にして理由を表示し、平文保存へ自動fallbackしない。

## 7. worktreeの作成・実行

### 7.1 作成前検査

1. 対象ディレクトリがGit working treeであることを確認し、canonical rootとcommon dirを取得する。
1. bare repository、Gitを利用できない環境、未対応のsubmodule状態は明示的に拒否する。
1. `HEAD` をbase commitとして固定する。
1. `git status --porcelain` でstaged、unstaged、未追跡ファイルを検査する。
1. **MVPではdirtyな元worktreeからのworktree作成を拒否する。** stash、commit、dirty変更のコピーを自動で行わない。
1. workspace pathが既存ファイル、別worktree、repo rootと衝突しないことを検証する。

Git worktree作成先は設定可能な外部ディレクトリとし、リポジトリ内に未追跡ファイルを増やさない。既定値は利用環境のパス長制約を確認して実装時に決定する。

### 7.2 作成と割当

- taskごとに一意な `uag/<session-id>/<task-id>` ブランチを作る。
- repository単位のlockを取得し、同時作成・cleanup競合を防ぐ。
- すべてのGit引数は固定したargv項目として渡す。ブランチ名やパスは検証し、shell展開させない。
- taskには `workspace_root` を渡す。複数task間でグローバルworkdirを書き換えない。
- `shared` が既定であり、worktree割当はtask定義で明示する。コード変更を伴う並列taskへの自動適用は、初期リリースではしない。

### 7.3 完了・統合・削除

- task終了時にworkspaceを検査し、変更ファイル、差分統計、未統合commitの有無を返す。
- 自動merge、rebase、cherry-pickはしない。
- merge/apply機能を後で追加する場合も、baseとtargetを表示した上で確認を求める。
- cleanなworkspaceの削除もユーザー操作を基本とする。dirtyまたは未統合commitがある場合は削除を拒否し、状態を表示する。
- `git worktree remove --force`、`git clean -fd` は通常フローで使用しない。
- 再起動時にはregistryと `git worktree list --porcelain` を照合する。不一致は `failed` または `cleanup_pending` として通知し、自動削除しない。

## 8. WorkspaceCheckpointとrewind

### 8.1 記録単位

- 通常のuser turn開始時にpre-checkpointを作成し、turn完了後にpost-manifestを作成する。
- `:auto` のような長時間作業では、最初の境界と必要な安全なtask境界を記録する。各内部LLM roundごとのsnapshotは初期対象外。
- checkpointを作れない、または容量上限を超える場合、rewind保証付き実行としては処理を開始しない。ユーザーが明示的にsnapshotなしで続ける選択肢を提供する。

### 8.2 対象ファイルと保存

- root配下の通常ファイル、シンボリックリンクのリンク先文字列、およびindex状態を対象とする。
- `.git`、ignored files、workspace外のパス、既定のsecret/credentialパターンは除外する。
- symlinkは辿らず、対象root外へ解決するパスは復元拒否。
- excluded pathsは隠さず一覧にし、checkpointが`partial`であることを示す。
- file count、単一file、合計byteに上限を設ける。上限値は設定可能にする。
- blobをcontent-addressedにして重複保存を避け、保持期限・容量上限を設定する。
- snapshotの内容はtool結果、会話、通常ログへ出力しない。

### 8.3 rewindの手順

1. checkpointとpost-manifestから変更対象の一覧を作る。
1. 現在の各対象pathのhash/存在状態をpost-manifestと照合する。
1. 不一致pathがあれば競合として停止し、上書き可能なpathだけを自動選択しない。
1. 復元前に、作成・変更・削除されるpathと`partial`状態を表示する。
1. ユーザー確認後、root内の安全なpathに対してatomic write/replaceを行い、必要なindex状態を復元する。
1. 再検査し、成功または部分失敗をcheckpoint記録へ残す。復元後もsnapshotを即時削除しない。

rewindはGitのHEAD/branch/commitを動かさず、会話の発言・tool結果も削除しない。履歴表示では「ファイル状態だけの復元」と明記する。

## 9. インターフェース案

コマンド名は既存commandとの衝突を確認して確定する。初期案:

- `:workspace list` — sessionのworkspaceと状態を一覧表示
- `:workspace status <id>` — root、branch、dirty状態、未統合commitを表示
- `:workspace diff <id>` — 変更概要を表示
- `:workspace retain <id>` — cleanup対象から外して保持
- `:workspace remove <id>` — 削除候補を表示し、確認後に削除
- `:workspace snapshots [<id>]` — checkpoint一覧・除外path・byte数を表示
- `:workspace rewind <checkpoint-id>` — 差分preview、確認、復元

Agent task APIには `workspace_mode: shared | worktree` を追加する。省略時は `shared` とする。workspaceの新規作成、復元、削除、統合など副作用がある操作は、既存の確認・tool policyと整合させる。

## 10. エラー・キャンセル規則

- 作成途中に失敗した場合、作成済みpathがcleanで当該workspaceに属すると確認できるときだけrollbackを試みる。それ以外は残して管理者へ報告する。
- task cancel時もworktreeを消さず、状態検査後に`completed`または`cleanup_pending`へ移す。
- process crash後は永続registryとGit実状態から再照合し、taskを自動再実行しない。
- branch名衝突、path衝突、repo lock timeoutは専用エラーにする。既存branchを上書きしない。
- snapshot復元中に失敗した場合、残りを黙って続けず、成功pathと失敗pathを分けて報告する。

## 11. 非目標

初期実装では以下を行わない。

- 自動merge、PR作成、push、commit
- dirtyな親worktreeの自動stashまたは自動複製
- `git clean` や強制worktree削除
- workspaceをOS sandboxとして扱うこと
- ignored filesやworkspace外データの復元
- 会話履歴、LLM呼び出し、agent実行状態を巻き戻すこと
- A2A/remote agentへのworktree共有
- clean workspaceの無確認自動削除

## 12. 実装フェーズ

### Phase 1: Workspace Manager基盤

- repo検出、path検証、repository lock、永続metadata
- create/list/status/retain/remove
- dirty root拒否、clean-only cleanup
- SessionStore再起動後の実状態照合

### Phase 2: サブエージェント接続

- `AgentTask`へworkspace指定を追加
- workspace rootをtask-scoped execution contextとしてtool dispatchへ伝播
- 並列taskごとに異なるworktreeになることを確認
- shared modeの既存動作を維持

### Phase 3: 差分・レビュー

- workspaceごとの差分・未統合commitの表示
- `git_review`との連携
- merge/applyはしない

### Phase 4: ファイルcheckpoint

- 暗号化snapshot store、manifest、容量/保持上限
- turn開始/終了のcapture
- preview、hash衝突検出、確認付きrewind
- excluded pathsおよびpartial状態のUI

### Phase 5: 運用改善

- 明示的なmerge/apply workflow
- dirty状態の安全なseed方法を別設計で検討
- clean workspaceの期限付き自動cleanupを、既定offで検討

## 13. 受け入れ基準

### worktree

- dirtyなrootではworktreeを作成せず、失われる変更がない。
- 同一repoへの並行作成でbranch/path衝突やregistry破損が起きない。
- taskが指定されたrootで実行され、別taskのworkspaceを変更しない。
- dirtyまたは未統合commitのworkspaceをcleanupできない。
- restart後に孤児worktreeを勝手に削除しない。
- shared modeのCLI/GUI/Web/A2Aの既存動作に回帰がない。

### rewind

- tracked/untrackedの対象変更を正しく戻せる。
- Git HEAD、branch、commitを変更しない。
- checkpoint後の人手編集をhash照合で検出し、無断上書きしない。
- symlink traversal、workspace外path、容量超過を拒否する。
- excluded pathは利用者に見え、秘密値をtool resultやログへ出さない。
- 復元失敗時に成功/失敗pathを区別して報告する。

## 14. テスト計画

- Git操作は一時bare/non-bare repositoryを使ったunit/integration testで検証する。
- branch衝突、dirty tree、submodule、symlink、untracked/ignored、Windows path、長いpathを個別に試す。
- repository lockを使う並行作成・cancel・cleanup raceを試す。
- snapshotではstaged/unstaged/untracked、追加・変更・削除、binary、permission/mode、secret除外、容量上限、暗号鍵欠落を試す。
- rewindでは外部編集によるhash conflict、atomic restore失敗、プロセス再起動後の復旧を試す。
- `git_ops`の許可リストと `allow_danger` の意味を変更しないことを回帰テストする。
- まず影響範囲の小さいworkspace/runtime testsのみ実行し、全テストはCIに委ねる。
