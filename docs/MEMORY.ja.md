# MemoryとProfile

暗号化された `.uag` に含まれるMemory参照は未解決のIDのみです。Memory本体・派生projection・
権限・identity・ProjectContext tokenは移行しません。移行先の認証・認可に基づいて再開します。
詳細は [Session Portability v1](SESSION_PORTABILITY.md) を参照してください。

Status: **uag v0.7.14の現行runtime reference**

この文書では、現在のuagでユーザーとintegratorが期待できるMemory / Profileの動作を説明します。V2の設計経緯は [保管済みのV2設計書](archive/UAG_MEMORY_ARCHITECTURE_V2.md)、認証付きmulti-userの設計とsecurity invariantは `UAG_MEMORY_ARCHITECTURE_V3.md` を参照してください。

認証付きWebの設定・利用方法は [Web認証とMemory](WEB_IDENTITY_MEMORY.ja.md)、オンプレミスActive Directory / IIS Windows認証の具体的な導入方法は [Active Directory / Windows認証 導入ガイド](ACTIVE_DIRECTORY.ja.md)、現在のセキュリティ対応状況は [Memory V3 security hardening](design/UAG_MEMORY_V3_SECURITY_HARDENING.md) を参照してください。

______________________________________________________________________

## 1. 2つのruntime boundary

uagには、関連する2つのMemory利用形態があります。

| Mode | Identity boundary | 主なAPI / workflow | 主な用途 |
|---|---|---|---|
| **Local compatibility** | trusted local principal / V2 owner scope | CLI tools、local Profile、legacy `/api/memories`、`/api/profile` | CLI、GUI、trusted single-user Web |
| **Authenticated Web V3** | server-resolved `principal_id` + Project / Room policy | `/api/me/*`、`/api/rooms/*`、Project / Room membership API | multi-user Web |

local pathは既存環境との互換性を維持します。authenticated Web pathではbrowser指定ownerを信用せず、Room IDやProject IDをidentityとして扱いません。

______________________________________________________________________

## 2. Storageの既定値

### Session Store

session historyは既定でSQLiteに保存されます。

```text
UAGENT_SESSION_STORE=1
UAGENT_SESSION_BACKEND=sqlite
# 未設定時: user state directory/sessions/sessions.sqlite3
UAGENT_SESSION_STORE_PATH=
```

user / assistant / tool message、tool-call metadata、summaryを構造化保存します。credential、token、cookie、一般的なAPI key形式は永続化前にredactされます。

### Memory Store

Long-term Memoryも既定でSQLiteです。

```text
UAGENT_MEMORY_BACKEND=sqlite
# 未設定時: user state directory/memory.sqlite3
UAGENT_MEMORY_DB=
```

JSONLはlocal compatibility backendとして残りますが、authenticated multi-user V3のaudience / grantはSQLiteを必要とします。JSONLをmulti-user authorizationのfallbackとして使用しないでください。

______________________________________________________________________

## 3. Local Long-term MemoryとShared Memory

### Local Long-term Memory

local Long-term Memoryは、preference、constraint、継続的なenvironment情報などのstableなnoteを保存します。代表的なtoolは `add_long_memory`、`get_long_memory` です。

発言を `remember:` / `記憶：` で始めると、その内容をすぐに保存します。発言の先頭で「覚えておいて、…」「覚えて：…」「remember that …」のように頼んだ場合も同じです。言い回しの直後に区切り（`、` `,` `:` `：` または空白）が必要で、「覚えてる？」のような質問や、`?` / `？` で終わる内容は保存しません。言い回しは画面の表示言語に関係なく英語と日本語で判定します。ほかの言語や、マーカーの形に合わない頼み方については、全ての表示言語でエージェントに指示します。システムプロンプトの1行（最初のターンから入り、`UAGENT_MEMORY_TOOL_SAVE=0` のときは出ません）が、明示的に頼まれた内容はその場で `add_long_memory` で保存するよう伝えます。ツール説明には細部として、指示語は会話から解決して独立した文で保存すること、内容を特定できなければ保存せず聞き返すこと、秘密は頼まれても保存しないこと、が書いてあります。この経路で保存したrecordは通常のツール保存で、大事（pinned）にはなりません。期限切れさせたくない保存にはマーカーか `:mem-pin` を使います。削除した内容や、訂正で置き換えられた内容を、新しい発言としてもう一度マーカーで書いた場合は、新しい意図として新しいrecordで保存し直します。置き換えた側のrecordは有効なまま残り、矛盾の整理は `supersedes_id` に任せます。退いたrecordの `source_id` は引き継がないので、古い発言の履歴の再走査と裏側の再学習は引き続き止まります。マーカー保存が断られたとき（保存済み、秘密情報のようです、長すぎます等）は、理由を1行で知らせます。

秘密情報の判定は、保存経路ごとに別の規則を持たず、会話記録のredactと同じ1つの規則にそろえてあります。会話記録で伏せ字になる内容（`password:` や `token =` のようなラベル付きの値、日本語のラベル `パスワード:` `暗証番号:`、Bearerトークン、接続文字列の中のパスワード、providerの鍵の形）は、エージェントのtool、マーカー、裏側の統合処理、Webの個人用API、共有の記憶（プロジェクトとルーム）、WebとAG-UIのローカル用APIのどの経路でも秘密情報として断ります。値の付いていない言及（更新の予定や方針のメモ）だけなら保存できます。

各recordは最終使用日時とピンの印も持ちます（忘却の設計 `docs/unimplemented/UAG_MEMORY_FORGETTING_DESIGN.md` の土台）。最終使用日時は、そのrecordの証拠が実際にモデルへ投影されたときに進みます。記録を更新したときと復元したときも、その時刻へ進みます。検索の候補に挙がっただけでは進みません。`:mem-list` で各entryの横に表示されます。秘密情報らしい内容のentryには印（may contain a secret）も付きます。判定を共通化する前に、狭い判定をすり抜けて保存されたrecordに残っていることがあるためで、自動では消しません。気づいたら手で消すための印です。ピンは「大事なので消えない」という明示の印で、マーカー保存のrecordには保存時にピンが立ちます。ピンが無かった頃のマーカー保存のrecordには、ピンの印を追加する移行のときに1回だけピンが付きます（SQLiteバックエンドだけです。JSONLの既存recordには付きませんが、JSONLは期限切れの対象外です）。ピン付きのrecordが新しい保存で置き換え（supersedes）られたときは、置き換え先へピンが引き継がれます。あとから `:mem-pin <index>` / `:mem-unpin <index>`（indexは `:mem-list` の番号）でも付け外しできます。ピンは利用者の操作だけで、エージェントのtoolにはピンの引数はありません。最終使用日時の投影での記録はSQLiteバックエンドだけです。JSONLバックエンドでは投影で進みません（更新と復元では進みます）。

ピンが無いrecordが90日使われないと期限切れになります。判定は裏側の統合処理のついでに行われ、最終使用日時が90日以上前のrecordが `expired` になります。投影・検索・一覧からはその時点で外れ、期限切れにしたrecordは保存の通知と同じ並びで1行ずつ知らされます。期限切れは墓石ではありません。`:mem-restore` の一覧に出て、そこから戻せますし、その事実がまた会話に出てきたら、忘却として弾かれずに保存し直せます。忘却の境界にも入らないので、セッション検索では出てくることがあります（隠されるのは明示の削除と superseded だけです）。期限切れのrecordは、復元しなくてもID指定の削除（`delete_long_memory` toolとAG-UIのDELETE）で直接 deleted にできます。その時点から明示の削除として忘却の境界に入ります。期限切れになるのは当面は個人用（legacy）のrecordだけです。スコープ付き（V3の個人・プロジェクト・ルーム）のrecordは、作者への通知と復元導線ができるまで期限切れの対象外です。作者が知らないうちに消えて戻せない、という形にはしません（スコープ付きの期限切れを入れたときも、復元で共有相手への許可は戻さず、共有し直しが正しい動きとします）。90日の数え始めは、そのDBで期限切れの計測を始めた日時（ストアに記録します。移行済みのDBで記録が無ければ、最初の期限切れ処理の時点で置きます）です。最終使用の記録が無かった頃のrecordが、更新の直後にまとめて期限切れになることはありません。前回の期限切れ判定から30日以上空いていた場合も（長く使わなかった後の起動、投影と統合を両方止めていた期間、JSONLに切り替えていた期間。判定が一度も走っていなければ計測開始日時から見ます）、計測の開始日時を置き直すので、まとめて期限切れにはなりません。使う機会が無かった時間は、使われなかった時間に数えません。置き直しの閾値だけ30日にするのは、90日だと89日の不在で大量に期限切れになり90日の不在で1件もならない逆転が起きるためで、期限切れまでの90日は変わりません。直接削除に使うIDは `:mem-restore` の一覧で確認できます。JSONLバックエンドのrecordは期限切れになりません。投影で最終使用日時が進まないため、毎日使われているrecordまで古く見えてしまうからです。同じ理由で、投影を止めている間（`UAGENT_MEMORY_PROJECTION=0`）は期限切れも止まり、計測の開始日時は置き直されるので、記録されなかった期間が後から使われなかった時間に数えられることはありません。期限切れだけを止めるには `UAGENT_MEMORY_EXPIRY=0` を使います。重複整理だけを止めるには `UAGENT_MEMORY_DEDUP=0` を使います。
重複整理も同じ統合処理のついでに行われます。個人用（legacy）のrecordのうち同じ範囲にあるものから、同じ事実を違う言葉で述べた組と、事実が変わったあとの古い言い方の組を探し、モデルが組ごとに判定します。同じ事実、または新しい言い方への置き換えと判定された組は統合され、一方のrecordが残り、もう一方は `superseded` になって、その別名は残るrecordへ移るので、古い言い方でも引き続き見つかります。別の事実と判定された組と、区別がつかなかった組は両方残り、ピン付きのrecordがピン無しのrecordのために退くことはありません。統合は期限切れと同じく1件ずつ通知され、統合されたrecordは `:mem-restore` の一覧から戻せます。戻したrecordは、本文が変わらないあいだ再び統合されません。スコープ付きのrecordは期限切れと同じ条件で当面は対象外です。重複整理だけを止めるには `UAGENT_MEMORY_DEDUP=0` を使います。

local V2 scopeの既定値:

```env
UAGENT_MEMORY_PROJECTION=1
UAGENT_MEMORY_STRICT_SCOPE=0
UAGENT_MEMORY_OWNER=
UAGENT_MEMORY_PROJECT=
```

local modeで `UAGENT_MEMORY_OWNER` を設定しない場合、V2 compatibility pathは現在のOS loginからlocal ownerを解決します。Strict ScopeではProject境界を確認できないrecordを除外します。

### Shared Memory compatibility store

既存Shared Memory storeは、trusted local deploymentでcross-session / agent contextを共有する互換機構です。V3のRoom Memoryや特定user向けread grantと同じauthorization modelではありません。

multi-user Webでは、compatibility Shared Memoryをaccess-control機構として使わず、scoped Personal / Room APIを利用します。

______________________________________________________________________

## 4. turn-local retrievalとprojection

Memory retrievalは既定でdeterministicかつtokenizer-freeです。概ね次の順で強いmatchを優先します。

1. normalized exact / phrase match
1. reliableなword boundaryがある場合のword-like token match
1. 空白がword boundaryとして十分でないscript向けのcharacter n-gram fallback
1. 弱いboilerplate matchを抑制するcandidate-relative ranking

英語に加え、日本語・中国語・タイ語などscript-aware fallbackを利用する言語のregression coverageがあります。

関連するProfile guidanceとMemory evidenceは、1 user turnのprovider-facing contextへprojectionされます。projectionした内容はdurableなuser / assistant historyへ追加されません。

概念上の順序:

1. Base System / Safety / Policy
1. Applicable User Guidance
1. authorized Memory Evidence
1. working conversation context
1. current user request

`UAGENT_MEMORY_PROJECTION=0` でturn projectionを無効化できます。既定ではprojectは境界ではなく並び順の印で、別のprojectで保存した記録やproject情報を持たない記録も投影に出ます（今のprojectの記録が先。ownerが違う記録は出ません）。`UAGENT_MEMORY_STRICT_SCOPE=1` を指定すると、projectが違う・不明な記録を除外する以前の厳密な動きに戻ります。

______________________________________________________________________

## 5. Authenticated Web Memory V3

Web deploymentではidentity modeを明示します。OIDCがbuilt-inのbrowser sign-in pathです。

```env
UAGENT_IDENTITY_MODE=oidc
UAGENT_OIDC_ISSUER=https://idp.example.com/...
UAGENT_OIDC_CLIENT_ID=your-client-id
UAGENT_OIDC_REDIRECT_URI=https://uag.example.com/auth/oidc/callback
UAGENT_MEMORY_BACKEND=sqlite
```

serverがauthenticated `principal_id` を解決し、browser / model payloadからMemory ownerを選ばせません。

### Personal Memory

```text
GET    /api/me/memories
POST   /api/me/memories
PUT    /api/me/memories/{memory_id}
DELETE /api/me/memories/{memory_id}
```

Personal writeでは現在principalから `owner_id` とpersonal audienceを導出します。updateはstable `memory_id` と `expected_revision` を使います。

### 特定userへのread-only共有

ownerは、確認済みrevisionだけを別principalへread-only grantできます。

```text
GET    /api/me/memories/{memory_id}/grants
POST   /api/me/memories/{memory_id}/grants
DELETE /api/me/memories/{memory_id}/grants/{grant_id}
```

受信側:

```text
GET /api/me/shared-memories
GET /api/me/shared-memories/{memory_id}
```

grantからedit / delete / reshare ownershipは得られません。source Memoryのrevisionが更新されても、旧grantだけで新しいrevisionは見えません。source Memoryをforgetするとgrantも利用できなくなります。

### Room Memory

```text
GET    /api/rooms/{room_id}/memories
POST   /api/rooms/{room_id}/memories
PUT    /api/rooms/{room_id}/memories/{memory_id}
DELETE /api/rooms/{room_id}/memories/{memory_id}
```

Room Memoryには、authorized Project access、persistされたRoom-to-Project binding、Room policy permissionが必要です。`room_id` を知っているだけではauthorizationになりません。

Personal Memoryが自動的にRoom Memoryへ昇格することはありません。

______________________________________________________________________

## 6. Project / Room authorization

authenticated multi-user Memoryでは、relevance評価より先にProject policyを適用します。

single-project deploymentでは次で固定できます。

```env
UAGENT_MEMORY_PROJECT=my-project
```

OIDCまたは認証済みnon-OIDCのmulti-project sessionでは、既にauthorization済みのProjectを次から選択できます。

```text
POST /api/project-context
```

選択したProjectContextはserver-sideに保存され、principal・authentication configuration・期限にbindされます。clientの `project_id` はselectorであり、server-bound contextと現在のmembership policyに一致しなければなりません。

Project管理API:

```text
GET    /api/projects/{project_id}/members
PUT    /api/projects/{project_id}/members/{principal_id}
DELETE /api/projects/{project_id}/members/{principal_id}
PUT    /api/projects/{project_id}/rooms/{room_id}
```

Room membership API:

```text
GET    /api/rooms/{room_id}/members
PUT    /api/rooms/{room_id}/members/{principal_id}
DELETE /api/rooms/{room_id}/members/{principal_id}
```

______________________________________________________________________

## 7. User Profile

### Local Profile

local compatibility Profileはenvironment、preferences、constraintsを保持します。代表的なcommandは `:profile`、`:profile-fromlog`、`:profile-clear` です。

### Authenticated principal Profile

authenticated WebではProfileもprincipal-keyedです。

```text
GET /api/me/profile
PUT /api/me/profile
```

runtimeはdisplay nameやemailではなく、stable principal IDをhashしたper-user Profile pathを利用します。

別principalから共有されたMemory evidenceは出典付きevidenceのままであり、受信者のpreferences / constraintsへ自動昇格しません。

legacy `/api/profile` はlocal identity modeに制限されています。

______________________________________________________________________

## 8. Snapshot invalidationとrevocation

authenticated projection snapshotは、principal / project / room / Memory access generationなどのidentity・access stateへbindされます。

Memory write、grant変更、関連authorization変更によって古くなったprojection stateは拒否されます。provider / tool continuationでも、取消前に作ったsnapshotを無条件に再利用しません。

ただし、既にuserへ表示・export済み、または外部providerへ送信済みの情報をrevocationで遡って消去できるわけではありません。revocationが制御するのは、その後のauthorized use / reuseです。

______________________________________________________________________

## 9. Directory group

検証済みdirectory group claimとMicrosoft Graphで解決したEntra group-overage IDをProject / Room policyへ利用できますが、groupはauthorization inputでありPersonal Memory ownership keyではありません。

Entra OIDCのgroup overageは、`UAGENT_OIDC_GRAPH_SCOPE` に `GroupMember.Read.All` を設定しtenant consentを得た場合にlogin時のMicrosoft Graph照会で解決します。`UAGENT_DIRECTORY_GROUP_POLICY` は解決済みgroup IDをProject / Room roleへmappingするpolicy設定であり、Directory clientやsession中のmembership refreshではありません。

______________________________________________________________________

## 10. Legacy Web API

次のcompatibility endpointは、requestがlocal identityとして解決された場合だけ利用できます。

```text
/api/memories
/api/profile
```

authenticated multi-user Webでは `/api/me/*` と `/api/rooms/*` を使用します。legacy endpointを別user owner指定の迂回経路として利用することはできません。

______________________________________________________________________

## 11. Security constraints

- password、API key、access token、ID token、cookieをMemory / Profileに保存しない。
- authenticated ownershipをemail、UPN、display name、Room ID、browser指定ownerから導出しない。
- multi-user MemoryはSQLiteとserver-controlled identity / Project / Room policyを使用する。
- direct read grantはread-onlyかつrevision-bound。
- shared evidenceを受信者本人のProfile guidanceへ黙って変換しない。
- non-local modeのidentity解決失敗時に暗黙で `local` へfallbackしない。

______________________________________________________________________

## 12. main `68083fb3` 時点の残る制約

V3の主要authorization / Memory boundaryは実装されていますが、deployment rolloutは完了していません。

- OIDC sessionはprocess-localです。再起動でsign-outし、multi-instance / HAにはdurable session設計が必要です。
- non-OIDC userはmembership確認済みProjectをserver-side ProjectContextへ選択・bindingできます。信頼済みworkspaceから既定Projectを自動導出する機能はdeployment側の課題です。
- Entra group overageは設定済みdelegated scopeとtenant consentの下でlogin時にMicrosoft Graphから解決します。session中のmembership refresh / revoke反映とEntra以外のDirectory APIは未対応です。Graph応答のbyte上限はstreaming中に適用され、redirectやunsafeなpagination、上限超過はfail-closedです。
- Private Web Roomにはconfigurableなidle expiryがあり、active connection / runと`human_ask`待機中のroomはevictされません。期限切れではroom binding、room限定Memory、関連session historyをcleanupし、upgrade時の既存roomには再接続猶予を付与します。
- Trusted Proxy / OAuth / Windows AD / External modeは、deployment固有のverified adapter / trust boundaryを検証する必要があります。
- multi-user / shared-roomのdefault rolloutはV3のisolation / revocation evaluation gateを通してから判断します。

Web Memoryのrequest境界store cleanupは実装済みです。これはPrivate Room / sessionのretentionとは別です。詳細は [Web認証とMemory](WEB_IDENTITY_MEMORY.ja.md)、[Memory V3 security hardening](design/UAG_MEMORY_V3_SECURITY_HARDENING.md) を参照してください。
