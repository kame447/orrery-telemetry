# Google Antigravity / Gemini provider

このページは ORRERY の文書に移りました。[ORRERY でこのガイドを読む](https://github.com/gyroid-eth/orrery/blob/master/docs/antigravity.md)。

<a id="gemini-consumer-terms"></a><a id="bundled-skills"></a><a id="mail-mcp-and-instructions"></a><a id="稼働中のターンへの入力証明"></a><a id="dashboard-new-agent"></a>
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
