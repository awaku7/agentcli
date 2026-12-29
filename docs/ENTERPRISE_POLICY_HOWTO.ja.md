# enterprise-policy.yaml の編集方法

## 概要

uagのポリシー設定は、実行権限と企業固有ルールを `UnifiedPolicy` が一つにまとめて判定します。通常は `UAGENT_POLICY_FILE` のYAMLだけを管理してください。`UAGENT_POLICY_LEVEL` は開発時の一時的な権限制限に使います。

権限レベルの例:

```text
none / read_only / propose_only / write / admin
```

`enterprise-policy.yaml` は、uagで使用するツールやプロバイダーなどの動作を制御する設定ファイルです。

ツールについて、次の動作を指定できます。

- `allow`: 許可
- `deny`: 拒否
- `confirm`: 実行前に確認を要求

## ファイルの場所

### 既定の場所

`UAGENT_POLICY_FILE` 環境変数を指定していない場合、uagは次のファイルを使用します。

```text
~/.uag/enterprise-policy.yaml
```

Windowsでは通常、次の場所です。

```text
C:\Users\<ユーザー名>\.uag\enterprise-policy.yaml
```

ファイルがなければルールなしで動き、基本的にすべて許可されます。uagはこのファイルを作らないので、ルールを設定するときは自分で作ってください。作成や変更は、再起動なしで反映されます。

内容が `{}` だけのファイルも、ルールなしと同じ意味です。

ルールの入ったファイルがuagの実行中に消えた場合、ファイルを戻すまでツールの実行を拒否します。ルールをすべて外したいときは、ファイルを削除せず、内容を `{}` にしてください。

既定の場所では、この保護は実行中のプロセスに限られます。ファイルがない間に起動したuagは、ファイルが戻るまでルールなしで動きます。ルールを確実に効かせたい環境では、次の `UAGENT_POLICY_FILE` を指定してください。

### 別の場所を指定する場合

`UAGENT_POLICY_FILE` に指定したファイルは、あらかじめ用意してください。存在しない場合、uagはファイルを作りません。警告を表示して起動しますが、ツールの実行を拒否し、プラグインも有効にしません。ファイルを戻せば、ツールは再起動なしで使えます。プラグインを有効にするには再起動してください。ルールなしで使う場合は、内容を `{}` にしたファイルを作ります。相対パスは現在のディレクトリを基準に解釈されるので、絶対パスを指定してください。

PowerShell:

```powershell
$env:UAGENT_POLICY_FILE = "C:\path\uagent-policy.yaml"
```

コマンドプロンプト:

```cmd
set UAGENT_POLICY_FILE=C:\path\uagent-policy.yaml
```

## 編集方法

xyzzyで既定ファイルを開く例です。

```cmd
C:\xyzzy\xyzzycli.exe C:\Users\ukawahrf\.uag\enterprise-policy.yaml
```

ファイルを編集して保存した後、必要に応じてuagを再起動します。

## 設定例

### ツールを拒否する

```yaml
tools:
  delete_file:
    action: deny
  gmail_send:
    action: deny
  browser_playwright:
    action: deny
```

### 実行前に確認する

```yaml
tools:
  bacnet_write:
    action: confirm
  matter_control:
    action: confirm
  modbus_write:
    action: confirm
```

### ツールを許可する

```yaml
tools:
  get_current_location:
    action: allow
  get_weather_wttr:
    action: allow
```

### MCPの機能(ツール)単位で確認・拒否する

`handle_mcp_v2` 経由で呼ばれる MCP サーバの個々の機能を、`server_name:tool_name` の形式で指定します。未指定の機能は従来どおり許可されます。

```yaml
mcp_tools:
  physical_vision:arm_sort:
    action: confirm   # 実機アームを動かす機能は人手承認が必要
  physical_vision:erase:
    action: deny      # この機能は常に拒否
```

### LLMプロバイダーのAPIキーを拒否する

```yaml
credentials:
  provider/openai:
    action: deny
```

資格情報ストアと環境変数のどちらのキーも使えなくなります。uagは警告を表示して起動し、LLMの呼び出しを拒否します。ポリシーで許可すれば、再起動なしで使えます。このキーを使う埋め込みと翻訳は無効になります。ローカルサーバーやクラウドのログインなど、キーなしで動くプロバイダーには影響しません。

- `grok` と `xai` のように同じ環境変数を使う名前は、一方を拒否すると、その変数は両方で使えません。
- すでに作成されたクライアントはキーを持ち続けます。拒否を追加したら、uagを再起動してください。
- `UAGENT_TRANSLATE_API_KEY`、`UAGENT_DECISION_API_KEY`、`UAGENT_SUB_AGENT_API_KEY` など、機能専用のキーも対象です。その機能が拒否したプロバイダーを使う場合に、キーを使えなくします。

### 複数のルールを組み合わせる

```yaml
tools:
  delete_file:
    action: deny
  gmail_send:
    action: deny
  bacnet_write:
    action: confirm
  get_weather_wttr:
    action: allow
```

## 注意点

- YAMLのインデントにはスペースを使用します。
- `tools:` の配下は2スペースでインデントします。
- ツール名は正確に指定します。
- `mcp_tools:` のキーは `サーバ名:機能名`(例: `physical_vision:arm_sort`)で指定します。
- `deny` は実行を拒否します。
- `confirm` は通常の確認フローを要求します。
- `allow` は明示的に許可します。
- `{}` に戻すとルールなしの状態になります。
- Policyは主にツールの実行・呼び出しを制御します。

## 起動時のツール有効化との併用

embeddedモードで必要なツールだけ個別に有効化する場合:

```cmd
uag --embedded --enable-tool handle_mcp_v2 --enable-tool human_ask
```

`--enable-tool` は複数回指定でき、指定順が保持されます。カンマ区切りも使用できます。

```cmd
uag --embedded --enable-tool handle_mcp_v2,human_ask
```


```cmd
```

Policyで拒否したツールは、起動時に有効化しても実行できません。
