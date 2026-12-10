# Google Antigravity / Gemini provider

<a id="gemini-consumer-terms"></a>
## Antigravity の規約と ORRERY の使い方

Antigravity の追加規約（第 6 条、2026-12-01 改訂）では、手を加えていない
Antigravity の harness を別の harness から道具やサブエージェントとして呼ぶこと、
CLI を headless で使うこと、MCP・skills・rules・hooks・plugins などの決められた口で
設定や拡張をすることが許されています。ORRERY はこの範囲だけを使います。

- Claude / Codex などの親から Gemini の子へ仕事を委任できます（`spawn_gemini_child.sh`、Dashboard の委任起動）。
- 親や他の agent からの Mail を Gemini の子へ渡せます。
- 利用枠は、手を加えていない `agy` を headless で呼んで読みます（`agy -p /usage`）。
- ORRERY は Antigravity の OAuth トークンを読んだり、runtime を改変・迂回したりしません。

禁止のまま: Antigravity の資格を公式 runtime の外の第三者のソフトで直接使うこと、
runtime を改変・迂回すること、harness をただのモデルの中継に使うこと、1 人分の契約を
複数人で分けること。違反は Antigravity の利用停止になり得ます。

出典: [Antigravity Additional Terms](https://antigravity.google/terms)（第 6 条） ·
[Antigravity FAQ](https://antigravity.google/docs/faq)

<a id="bundled-skills"></a>
## 同梱する skill

installer は同梱の `delegate` と `log` を `~/.agentstack/skills` から
Antigravity の標準ディレクトリ `~/.gemini/config/skills/<name>` へ symlink
します。CLI の `/skills` で読み込まれたパスを確認できます。Antigravity は
`SKILL.md` の `name` と `description` を読み、slash command も提供します。

symlink の配置先は `AGENTSTACK_GEMINI_SKILLS_DIR` で変更できます。標準の
探索先以外に置く場合は、配置先を Antigravity の探索用 manifest に追加します。
[Antigravity の探索ルール](https://antigravity.google/docs/customization-discovery?tab=cli)を参照してください。

個人用 `skills.json` の項目や `inherits` で読み込む manifest から、同名の
`delegate` や `log` が追加される場合があります。Google はスコープ間の優先順を
定めています。同じ個人スコープ内の探索元どうしの優先順は未規定です。
`/skills` で該当スキルを開いてパスを確認します。意図しない重複がある場合は、該当する
manifest 項目を `include_only` や `exclude` で絞るか、スキル名を変更します。
`/skills reload` で一覧を更新し、パスを再確認してください。

installer は既存の同名ファイルやディレクトリを保持します。uninstall は記録と
同一の同梱 skill への symlink を削除します。再インストール前の配置先も対象です。
旧形式の manifest にある、リンクの同一性を確認できない項目は保持します。

<a id="mail-mcp-and-instructions"></a>
## Mail の MCP と管理指示

tier1 の install は `agentstack-gemini-setup` で `~/.gemini/config/mcp_config.json` の
`orrery-mail`、利用者 hook、`~/.gemini/config/AGENTS.md` の管理指示を設定します。
別の `--configure-mcp` は要りません。Claude と Gemini の両方が未設定なら
Claude の MCP 登録の 1 回の承認で両方に適用し、Gemini だけ未設定なら Gemini の
承認を求めます。同意前の表示（`--print-entry`）は管理する `orrery-mail` と保持する
server の名前だけを出し、既存 server の URL や認証情報は出しません。設定済みの Gemini は承認なしで更新し、指示 block は
Claude・Codex と同じ managed setup の確認経路で書きます。既存の `mcp_config.json` が空でも、他の
server や top-level key があっても、管理する `orrery-mail` だけを更新します。
`agentstack-gemini-setup --uninstall` はこの install が管理する entry・hook・block だけを消し、別 install の設定は残します。

管理指示は Claude・Codex と同じ共通 block で、project scope でも instance scope でも
`~/.gemini/config/AGENTS.md` に書きます。Antigravity は子を含む全 session でこの
全体 file を読むため、workspace の rule には同じ指示を重ねません。

CLI の既定値を `AGENTSTACK_GEMINI_MODEL` / `AGENTSTACK_GEMINI_EFFORT` で明示すると、core installer が env.sh に保存し、再インストールでも引き継ぎます。
共有の effort に保存できるのは `low`、`medium`、`high` です。従来の `xhigh` が保存されている場合は、有効な値を指定するか、installer を `AGENTSTACK_GEMINI_EFFORT=` 付きで再実行してこの設定だけをクリアできます。空欄なら通常の CLI は既定の `high` を使います。`--reset-settings` は保存済みの既定値をまとめて初期化します。
起動コマンドで指定した有効な値は保存値より優先します。対応モデルで事前登録済み adapter に明示的に渡す `xhigh` は利用できます。
CLI では、`AGENTSTACK_GEMINI_MODEL` がなければ `gemini-4-neon-high` を使います。Dashboard の候補は、`AGENTSTACK_GEMINI_MODELS` があればその一覧、なければ `agy models` が読めればその一覧、どちらもなければ `gemini-4-neon-high`・`gemini-4-neon-medium`・`gemini-4-neon-low` です。`agy` が一時的に失敗したときは、前に読めた一覧を使い続けます。Dashboard で model を省くと、候補の先頭を使います。一覧があるときは、一覧にない model での起動を断ります。Antigravity が黙って別の model で動くのを防ぐためです。

## 稼働中のターンへの入力証明

管理ランチャーで `agy` 1.5.21、1.5.22、1.5.27 のいずれかを起動・再開し、標準のプロンプトエディタとキー割り当てを使用している場合は、実行中のターンに追加入力できます。ランチャーは `~/.gemini/antigravity-cli/settings.json` の `queuedMessages` をセッション設定として渡します。省略時は `queue` を使います。ホストはフォアグラウンドのエディタと入力欄の表示を確認し、`queue` では `Alt+M`、`send-immediately` では `Enter` を送ります。[Antigravity CLI の設定とキー割り当て](https://antigravity.google/docs/settings)

ステータスラインの直近 5 秒未満の観測で、ターンの実行中に未送信の入力やツール承認待ちがないことを確認できる間、ランチャーはペイン固有の `@orrery-agy-steer-state` を更新します。形式は `v1:<editor-pid>:<queue|send-immediately>:defaults:0:<expiry-unix-ms>` で、観測の有効期限までに失効します。ステータスラインの更新が途切れた場合、条件を満たす次の観測が届くまで追加入力は利用できません。`keybindings.json` がある場合、Vim 編集モードの場合、設定が読み取れない場合や曖昧な場合は発行を控えます。同じ実効設定の書き戻し後も利用できます。実効配送モードやプロンプトエディタが変わると次回の確認時に証明を取り消し、再度利用するには管理ランチャーでの起動または再開が必要です。終了時にも証明を削除します。[Antigravity CLI のステータスライン](https://antigravity.google/docs/cli/statusline)

ホストは送信直前にペイン固有のオプションを確認するため、tmux 3.8 以降が必要です。[tmux 3.8 の変更点](https://github.com/tmux/tmux/blob/3.8/CHANGES)

<a id="dashboard-new-agent"></a>
## Dashboard の親なし起動で使う権限

Dashboard から親なしで起動する Antigravity は、既定で
`~/.gemini/antigravity-cli/settings.json` のモードと端末サンドボックス設定を
引き継ぎます。`enableTerminalSandbox` が未設定なら Antigravity の既定値が
使われます。ORRERY が追加で許可するのは、管理対象の ORRERY Mail・画面・
ブラウザーのツールだけです。ユーザーの `allow`・`deny`・`ask` は保持されます。

`scripts/install.sh --gemini-standalone-sandbox MODE` で Dashboard の親なし起動と
再開に使う端末サンドボックスを設定できます。

- `on` は `auto` モードで端末サンドボックスを有効にします。
- `off` は `accept-edits` モードで端末サンドボックスを無効にし、`command(*)` を追加で許可します。`AGENTSTACK_CHILD_SANDBOX=on` はこの指定より優先します。
- `inherit` は上書きをクリアし、Antigravity 自身の設定を使います。初回インストール時の既定値です。

installer はオプション、実行時の `AGENTSTACK_GEMINI_STANDALONE_SANDBOX`、既存の
`env.sh`、既定値の順に参照します。`AGENTSTACK_GEMINI_STANDALONE_SANDBOX=` で
この設定だけをクリアできます。`--reset-settings` は保存済みの設定をまとめて初期化します。
設定はインストール先の `env.sh` と Dashboard のサービス環境に保存され、再インストール、
更新、`agentctl.sh restart` で引き継がれます。
起動と再開の両方で、Dashboard プロセスの環境変数が優先され、空または
未設定の場合はインストール先の `env.sh` の `export` 設定を参照します。

シェルの `agent-start-gemini`（親なし top-level 起動）も既定は `inherit` で、素の起動でも、利用者の `permissions` と `enableTerminalSandbox` に管理対象の Mail ツール許可と `statusLine` を足した `--settings` を渡します（`~/.gemini/antigravity-cli/settings.json` の残りは渡さず、`--mode` も付けずに利用者の mode 設定を継承します）。`AGENTSTACK_GEMINI_STANDALONE_SANDBOX=on` のときは `--sandbox` だけを付け（`--mode` は付けない）、`off` のときだけ `--mode accept-edits` と `permissions.allow` への `command(*)` を追加します。`--dangerously-skip-permissions` は使いません。Dashboard の親なし起動とは異なり、top-level の `agent-start-gemini` は `AGENTSTACK_CHILD_SANDBOX` を参照しません。

このページは ORRERY の文書に移りました。[ORRERY でこのガイドを読む](https://github.com/gyroid-eth/orrery/blob/master/docs/antigravity.md)。

<a id="prerequisites"></a><a id="gemini-を使うための設定"></a><a id="usage-left-に利用枠を表示"></a><a id="top-level-launcher"></a>
<a id="reader"></a><a id="delegated-child"></a><a id="dashboard-controls"></a>
<a id="headless-permission-caveat"></a><a id="credential-boundary"></a><a id="design-boundary"></a><a id="measured-macos-e2e"></a>

## Projectless fresh runtime（fork）

fork の fresh runtime は `program=antigravity` を正規の本人登録、親子関係、絶対pathの予約、起動証跡へ接続します。通常の旧runtimeは従来の経路を使います。fresh の NEW AGENT では親あり・親なしのどちらも利用でき、編集対象の resources を明示します。fresh 自体の worktree 自動生成は未対応のため、作業folderは先に用意します。全体の移行条件は [fresh移行手順](fresh-global-update.md) に従います。

fresh 起動は公式 `agy --input-format stream-json --output-format stream-json` を使用し、同じ会話を維持して Mail から追加指示を受け取ります。TTYから起動した場合は行単位の入力と `/exit` も使えます。これはネイティブの全画面TUIとは異なる操作画面です。再開は保存された本人・native conversation IDを照合し、元の依頼を自動で繰り返しません。Cockpitのnative transcript readerは今回の対象に含みません。

起動専用の小さなfolderを `--add-dir` で渡し、その `.agents/hooks.json` と `.agents/mcp_config.json` から予約guardと一意名のfresh Mail接続を読み込みます。利用者のHOME、ログイン、permissions、作業folderの既存設定は変更しません。`--settings` にhooksやMCP定義を入れて読み込ませる方式ではありません。owner資格値をprompt、argv、MCP設定へ入れず、旧project key／旧Mail資格へfallbackしません。

最初のturnは初期化確認だけです。実CLIのinitと実hookが返したconversation ID、本人、instance、現在のlaunchが一致し、非空の正常応答が得られてから依頼内容を送ります。新規の会話では SessionStart、同じ会話の再開では現在の起動の PreInvocation を確認します。再開時に過去の作業領域のフックも読み込まれる場合は、その出自・同一会話・終了を検査し、新しい起動のフックだけが初期化の証拠を作ります。hookが読み込まれなければ依頼を渡さず停止します。予約guardはagyの正式な `decision=deny` で拒否し、native hook timeoutより短いdeadlineで失敗を返します。`write_file`／`edit_file` は `Path`、従来の `write_to_file`／`replace_file_content`／`multi_replace_file_content` は `TargetFile` を検査します。対象キーが欠ける場合や両方のキーがある場合は拒否し、別のキーへ読み替えません。guard設定は起動ごとに保存するため、更新後は新規起動または明示的な再開で読み込み直します。対象パスの契約が未確認の `notebook_edit` と `sed_file` は明示拒否します。ネイティブ権限は広げません。必要なMCP操作をheadlessで承認できない場合も、拒否を成功として扱いません。

Mail通知は保護されたprivate socketで待機中のrunnerを起こし、本人のpendingを正規APIから取得して次のstream turnへ渡します。送信、通知引渡し、既読、ACK、モデルの仕事完了は別の事実です。通知の引渡しだけで既読やACKを付けません。busy中に受けたwakeは現在のturnが終わってから再確認します。

### 終了と宣言予約

fresh の native CLI はrunnerと独立した専用supervisorが直接の親として保持します。private gateを閉じたままPID・起動時刻・UID・process groupを照合し、起動証跡を保存してからCLIをexecします。runnerとのprivate lifetime channelが閉じるとsupervisorは終了処理を行います。観測不能なら未回収の直接の子を保持して再確認し、推測で別のgroupを停止しません。runnerの待機がtimeoutしてもsupervisorを強制終了せず、持続する観測不能は調査対象として残します。runnerはSIGINT・SIGTERM・SIGHUPで通常の終了処理を通ります。

監督したnative process groupの終了と、任意の派生process全体の停止は別の事実です。子がsetsidとforkでgroupを離れ、既に親が付け替わった場合、後のprocess一覧から元の子孫だったことを復元できません。guardianがleaderのzombie化とgroup内の他メンバー不在を確認して返す応答、supervisorのcleanup receipt、`native-ended.json`は監督したgroupの終了証拠であり、全子孫停止の保証ではありません。

| 終了時の状態 | 宣言予約の扱い |
| --- | --- |
| nativeを一度も起動していない新規launch | 起動前に固定した本人の予約行IDだけを自動回収する |
| native開始済みでgroupの正常終了証拠がある | 予約を保持し、派生処理の停止を確認した操作者が明示解放する |
| 起動できなかったresume、guard喪失、receipt欠落・不整合、観測されたgroup離脱 | 自動解放しない。終了不明をgroup空だけで正常扱いしない |

予約には通常の有効期限があり、この変更は期限を無限に延長しません。起動前の本人認証付き確認で、宣言pathに完全一致する有効な自身の予約行IDを上限付きで固定します。起動後に同じactorが解放・再取得した新しい行や、別actorの予約をpathから探し直して解放しません。同じ行の延長は新しい行世代とは扱いません。取得結果が空なら何も解放せず、欠落・不正・切り詰めは拒否します。

native開始済みの正常終了時は、`launch/runs/<launch-id>/antigravity/reservation-hold.json`に保持理由、`termination_scope=recorded-native-process-group`、固定ID、本人contextとintentのdigest、明示操作用のrequest IDを記録し、端末にその場所を表示します。`retained-at-exit`は終了時の記録であり、その後の解放・有効期限後まで現在の予約状態を表すものではありません。

派生したバックグラウンド処理も終了したことを操作者が確認した後に、次を明示実行します。実際のcontext・リポジトリ・launch IDへ置き換えてください。このコマンド自体は任意の派生processを発見・停止しません。

```sh
python -P -m agentstack_mail.fresh_client release-native-reservations \
  --context /absolute/client/context.json \
  --wrapper-root /absolute/orrery-telemetry \
  --launch-id LAUNCH_ID \
  --confirm-descendants-stopped
```

コマンドは現行launch、本人認証、context・intent・task、終了証跡、固定IDを再照合し、元のIDだけを正規の`release_reservations`へ渡します。古いlaunchや書き換わったcontext/証跡は拒否します。結果が不明でも自動では再試行しません。操作者が同じコマンドを再実行した場合は保存済みの同一request IDを使い、別の予約への再選択や新しいIDによる二重実行を避けます。終了不明のrunを勝手に閉じたり、supervisorのreceiptを作成したりする操作ではありません。

`resolve-ended`もnative開始済みのrunは元のcleanup receiptを要求します。guardやsupervisorの喪失後にreceiptを得られないrunの安全な終了解決は、この段階では未実装です。観測不能な対象を推測で停止したり、証跡を書き換えて解決したことにしてはいけません。別のprocess、既存サービス、旧Mailは停止しません。実CLIでの確認と、模擬providerによる回帰試験は区別して受け入れます。
