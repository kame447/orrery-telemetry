# project idle watch（設計メモ）

> English: [idle-watch.en.md](idle-watch.en.md)

project の全エージェントが work でなくなったとき、dashboard が稼働中の親へ ORRERY Mail で知らせます。opt-in で、既定は無効です。親を resume することはありません。これは補助機能であり、「子が完了したら親が次を配る」運用そのものを保証するものではありません。

## 調査結果

- **「入力欄が空か」で再開する仕組みは、このリポジトリに見つかりませんでした。** `dashboard/`、`bin/`、`hooks/`、daemon、persistent-agent を検索しました。Laplance 側にあると思われ、触っていません。
- **`act_state`**（`work` / `wait` / `ask`）は、稼働中セッションごとの tmux `capture-pane` 1 回から読みます（`_agent_runtime`、`_parse_runtime`、4.5 秒キャッシュ）。`/api/agents` で返ります。`harness_activity.parse_activity` は dsh/Hermes だけが対象です。`None` は「判定不能」であり、idle ではありません。行ごとの時刻はなく、payload の `ts` だけがあります。
- **一部の行は `project_key` が `null` です**（project 外で起動した親、複数 project に同名で登録された名前など）。所属は `project_key` が一致する行です。設定された親（名前指定）もその中にいる必要があります。
- **正規の起こし方:** 親への ORRERY Mail `send_message`（mail watcher が配送）。tmux への直接入力はしません。

## 動作

サンプルは次の 4 種類です。`busy`（メンバーに work が 1 体でもいる）、`idle`（全員 wait）、`blocked`（work なし・ask あり）、`unknown`。動くのは `idle` と `blocked` だけで、`samples` 回連続かつ `seconds` 秒以上続いたときです。

次の場合は `unknown` であり、何も送りません（fail-closed）。

- 親の行が無い、または稼働していない（終了・retire 済みの親は resume しません）。
- 親の名前の行の `project_key` がこの project ではない（別 project、または未登録・複数 project に同名登録のため `null`）。
- メンバーの行が `running: false`（生存を確認できない）または `retired_but_alive`。
- `project_key` が `null` で ORRERY Mail に登録された行（同名が複数 project にある等）が、稼働中の `wait` 以外。この project の子かもしれないためです。Mail に登録されていない tmux セッションは対象外です。
- `act_state` が work/wait/ask 以外か欠けている。取得失敗。`ts` が `stale` 秒より古い、または未来。

各区分の結果:

- `idle`: その親の子のうち、最後に work だった検証済みの子の identity から、親へ Mail を送ります。現在の登録を再読し、child state の名前・project・登録 agent_id・program・親、runtime の owner token、tmux の `PARENT_AGENT` を照合します。tmux の session・pane・server の世代が欠測した場合、状態の再取得を挟んで変わった場合、または送信元の Mail が無効な場合も送信しません。送信直前に `/api/agents` を取り直し、同じメンバーで `idle` のままでなければ送りません。件名と本文には、dashboard の自動通知であり送信元の子が書いたものではないことを明記し、各エージェントの状態と継続秒数を添付します。
- 再送: 初回送信が成功（`ok`）した場合だけ、同じ idle が続く間 `resend_after` × 2^k（上限 `resend_cap`）の間隔で、最大 `max_resends` 回まで再送します。既定では初回 1 回と再送最大 3 回です。送信結果が不明（timeout 等）、拒否、検証できる子がいない、送信直前に状態が変わった、例外のいずれかなら、それ以降は自動で送りません。
- 送信回数の予算は、メンバーの `work` を観測したときだけ戻ります。`unknown` や `blocked` を挟んでも戻りません。
- `blocked`: 送りません。blocked 区間ごとに、デスクトップ通知（macOS `osascript`）とログを 1 回出します。
- 状態はメモリ上にあり、dashboard を再起動すると最初から判定し直します。

## 設定

`$AGENTSTACK_RUNTIME_DIR/idle-watch.json`。無ければ無効です。dashboard の起動時に 1 回だけ読みます。変更を反映するには dashboard の再起動が必要です。legacy mode だけで動き、global mode と fresh mode では動きません。

既定値は `samples` 3、`seconds` 60、`poll` 10、`stale` 30、`resend_after` 600、`max_resends` 3、`resend_cap` 3600 です。値はすべて整数で、範囲は `samples` 1–1000、`seconds` 0–86400、`poll` 1–3600、`stale` 1–3600、`resend_after` 1–86400、`max_resends` 0–10、`resend_cap` 1–86400 です。範囲外・小数・文字列・bool・NaN の値や空の `parent` を含む project は、警告をログに出して無効になります。`projects` が object でなければ、機能全体が無効になります。

```json
{"projects": {"/abs/project": {"enabled": true, "parent": "ParentName"}}}
```

identity は作りません。

## 制限

- 親が終了していると何もしません。親の再開は人が行ってください。
- 親がこの project に登録されていない場合や、親の名前が別 project にも登録されている場合は発火しません。
- 判定は tmux 画面から読んだ `act_state` に依存します。画面から判定できないエージェントがいる project では発火しません。
- 状態遷移と送信呼出しは、Mail を mock にしたテストで確認しています。実際の Mail での送受信は検証していません。

## dry-run

ソースの checkout から実行します（installer はこのツールをコピーしません）: `bin/agentstack-idle-watch --project KEY --parent NAME [--samples N --seconds T --poll S --iterations K]` は、稼働中の `/api/agents` を取得し、区分と各エージェントの状態をログに出し、送るはずの内容を表示します。送信も resume もしません。範囲外の値は拒否します。

## 実験: 宣言による汎用待機（#1080）

project の設定へ "wait_policy": "declared" を明示した場合だけ、
従来の Mail 自動通知と承認待ち通知に代えて、登録された待機の期限切れを
人に通知します。既存監視周期で roster とローカル SQLite を読むだけで、
CI 専用問い合わせ・外部 HTTP・追加 timer・agent への入力はありません。

CLI は通常の installer で agentstack-declared-wait として配布します（checkout からも実行できます）。待つ側が理由と期限を登録し、作業完了を
自身で確認して返された ticket を閉じます。理由に秘密を含めないでください。

    bin/agentstack-declared-wait --project /fixture begin --agent Kid --reason "CI終了待ち" --ttl 600
    bin/agentstack-declared-wait --project /fixture status
    bin/agentstack-declared-wait --project /fixture close --agent Kid --ticket <ticket>

現在の project・agent・session_action_revision に結び付け、再試行では期限を
伸ばしません。session 再起動後は古い宣言を通知しません。現在の wait 状態と
期限切れを観測した場合のみ ticket ごとに一度人向け通知を試み、通知前の
claim を永続化して失敗や再起動後の自動再送を防ぎます。status と
dashboard のログで理由を確認できます。

legacy project scope と legacy runtime の instance scope に対応した、同一 OS ユーザー向けのローカル CLI の試作です。
fresh / global mode の自動監視、モバイル・ネイティブ Cockpit への表示、本番適用は対象外です。

追加検証: CLIの実行は登録対象projectの明示opt-inを要求します。
不完全・古い・未来時刻のroster、対象scopeと異なる応答、重複するagentの識別情報は
登録に使いません。登録解除は正確なticketに結び付いたローカル処理で、
dashboardへの問い合わせは不要です。rosterは一度索引化してから
登録済み待機を照合します。

### instance scope の宣言

現在接続している Mail instance ID のみを明示的に opt-in します。
instance 設定を選択した dashboard では project の従来の自動 Mail
通知を開始せず、宣言済みの期限超過に対する人向け通知だけを扱います。

    {"instances":{"12345678-1234-1234-1234-1234567890ab":{"enabled":true,"wait_policy":"declared","poll":10,"stale":30}}}

    bin/agentstack-declared-wait --instance 12345678-1234-1234-1234-1234567890ab begin --agent-id 7 --reason "CI終了待ち" --ttl 600
    bin/agentstack-declared-wait --instance 12345678-1234-1234-1234-1234567890ab status
    bin/agentstack-declared-wait --instance 12345678-1234-1234-1234-1234567890ab close --agent-id 7 --ticket <ticket>

識別には mail_instance_id、mail_agent_id、session_action_revision を使用します。
名前は表示だけに使用します。roster が一致し、対象行が observed で稼働中かつ
状態が確認できる場合だけ登録・照合します。別 instance、重複 ID、退役、
外部 MCP、古い session、状態不明の行は拒否します。
project 用 SQLite と分離し、既存 watcher の一周期に一度だけ roster を取得します。
ハイフン付き/なしの instance ID は同一視し、両形式の重複設定は無効です。

### fresh mode の手動チェック試作

fresh の自動監視は有効にしません。既存の保護された fresh context を使う
checkout 専用 CLI で、宣言の登録・一覧・解除・期限超過チェックを行います。
fresh instance の private root に上記と同じ instances 形式の idle-watch.json
を置いて明示的に opt-in します。legacy の runtime と登録DBは使いません。

    bin/agentstack-fresh-declared-wait --context <protected-context.json> begin --agent-id 7 --reason "CI終了待ち" --ttl 600
    bin/agentstack-fresh-declared-wait --context <protected-context.json> status
    bin/agentstack-fresh-declared-wait --context <protected-context.json> check --agent-id 7
    bin/agentstack-fresh-declared-wait --context <protected-context.json> close --agent-id 7 --ticket <ticket>

登録・一覧では fresh roster の現在の生存確認と launch revision のみを使用し、
activity が不明なことを明示します。check は指定した agent ID の期限超過した
未通知の宣言だけを、既存 Targets の認証・セッション・pane 確認経路で一度
観測します。画面の内容そのものは返しません。登録された revision が変化、
取得失敗、時間超過、状態不明、作業中の場合は通知しません。
空の現在の入力欄等を確認できた場合だけ、check が reason と期限を一度
報告します。未確認のUI形式は保守的に unknown とします。

新規 HTTP API、timer、roster 取得への端末読み取り追加、Mail、キー入力、
OS の自動通知は行いません。この段階は手動確認専用で、常時監視では
ありません。

### ローカル Deck 表示

宣言を有効にした project / instance では、直接 localhost に接続する Deck の
待機中カードに DECLARED WAIT / WAIT OVERDUE と期限を表示します。
理由の本文も表示する場合は対象の設定に "display_reason": true を追加します。
理由の本文は既定では返しません。通常の roster・peer snapshot・mobile・MCP
の応答を変更せず、同一オリジンの直接ローカル Deck が明示要求した場合のみ、
監視ループが保持している短寿命の観測結果を既存 roster に重ねます。
追加のブラウザー polling、DB 読み取り、pane 読み取りはありません。
解除等の変化は次の監視周期で反映され、古い観測、別 session、作業中の行では
表示しません。ローカルで使う際も理由に秘密を含めないでください。
GUI は閲覧専用で登録・解除は CLI を使います。fresh の GUI は対象外です。
