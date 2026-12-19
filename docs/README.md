# ORRERY Telemetry 開発者向けドキュメント

[English](README.en.md) · [Telemetry README](../README.md) · [ORRERY 利用者向けガイド](https://github.com/gyroid-eth/orrery/blob/master/docs/README.md) · [開発と試験](../CONTRIBUTING.md) · [変更履歴](../CHANGELOG.md)

> **はじめて ORRERY を使う方へ**: 導入・日常操作・スマホ閲覧などの利用者向けガイドは [ORRERY 本体のドキュメント](https://github.com/gyroid-eth/orrery/blob/master/docs/README.md) に集約されています。この目次では **ORRERY Telemetry の内部 API・実行契約・フック・設計文書** を案内します。

---

## まず読む現役リファレンス（API と実行契約）

実装や不具合調査で最初に参照する現役の仕様・契約です。

| ドキュメント | 主な内容 |
| --- | --- |
| [旧世代を整理する](cleanup-generations.md) | 管理ハーネスと Mail 配備候補の確認と削除 |
| [API reference](api.md) | Dashboard HTTP API（`8770`）のエンドポイント・応答契約・API 世代の更新ルール |
| [Hooks と運用 helper](hooks.md) | 各ハーネス向けフック・ランチャー・運用補助スクリプトの仕様 |
| [ORRERY Mail extraction](agentstack-mail.md) | 同梱 ORRERY Mail サーバー（`18765`）の構成・`instance scope`（新しい方式）と `project scope`（古い方式）・運用契約 |
| [project scope → instance scope の切り替え](instance-scope-cutover.md) | 既存の `project scope`（古い方式）環境を `agentstack-cutover` で `instance scope`（新しい方式）へ切り替える手順・agent 向け中断復旧 |
| [Peer Mail（コンピューター間の ORRERY Mail）](peer-mail.md) | `agentstack-peer-mail pair` と `join` で 2 台のコンピューターをつないで Mail を送る手順と、mTLS＋証明書 SHA-256 ピン留めの仕様 |
| [OpenAI dot 連携（dot 司令塔）](dot-commander.md) | OpenAI dots を司令塔にした ORRERY Mail 連携の opt-in 機能・`scope_policy`・段階別手動導入・撤去・既知の制約 |
| [Meta Muse 連携（Custom Connector）](muse-connector.md) | Meta Muse を Custom Connector（Bearer `/mcp` + 公開 HTTPS トンネル）で ORRERY Mail へ接続する opt-in 機能・導入手順・撤去 |
| [ローカル HTTP の信頼境界](local-http-security.md) | loopback 待ち受け・認証・アクセス境界のセキュリティ契約 |
| [Linux 無人運用向けのローカル推論ブローカー](linux-local-inference-broker.md) | 管理者レビュー用の認証境界・構成例・検証手順 |
| [Orrery からローカルモデルと VRAM を管理する](local-inference-controls.md) | モデルの起動・切り替え・解放、待機時間、同一ユーザーの管理サービス設定 |
| [tmux consumer の共有境界](runtime-tmux.md) | `tmux` セッションと観測コンシューマー間の共有仕様 |
| [決定的 daemon の正規 binding と通知](daemon-agents.md) | 常駐デーモンの正規登録バインディングと通知契約 |
| [project idle watch](idle-watch.md) | 全エージェント非稼働を検知して稼働中の親へ Mail で知らせる opt-in 機能の設計・設定・制限 |
| [Native catalog and effort capabilities](managed-catalog.md) | Native モデルカタログ・Effort 能力（[OpenCode Go の接続と利用枠](managed-catalog.md#現在の組合せ)） |
| [Native context and helper models](native-capabilities.md) | Native コンテキスト管理とヘルパーモデルの仕様 |
| [Embedded interaction notifications](embedded-tour-events.md) | 初回ガイド（Your first flight）の組み込み操作イベント通知契約 |

---

## 設計ノートと来歴

アーキテクチャの背景・プロバイダ固有の設計判断・第三者コンポーネントの来歴です。

### デザイン・ライセンス来歴
- [デザイン言語](design.md) — Telemetry Dashboard の配色・タイポグラフィ・UI 原則
- [実験的な永続グラフ集計（英語・既定無効）](experimental-graph-aggregate.md) — Mail 集計を append 時に維持する opt-in の仕組み
- [第三者コンポーネント](third-party.md) — 同梱 ORRERY Mail と第三者ソフトウェアの来歴・ライセンス

### ORRERY Mail 設計ノート
- [ORRERY Mail claim and enrollment design](agentstack-mail-claim-enrollment-design.md) — エージェント登録・claim の設計
- [ORRERY Mail performance gate design](agentstack-mail-performance-gate.md) — 性能回帰ゲートの設計と計測基準
- [ORRERY Mail の build 差し替え: 設計メモ](agentstack-mail-update-design.md) — オンラインで候補を準備し、短い停止・起動を挟んで差し替える設計メモ

### ハーネス・プラットフォーム別設計
- [dsh の標準 CLI 起動](dsh-thin.md) — `dsh` 標準起動経路の設計
- [DeepSeek の表示と残高](dsh-stage-a.md) — DeepSeek 残高・モデル表示の設計
- [Codex plugin 導入処理の再利用](codex-plugin-lifecycle.md) — Codex プラグイン導入ライフサイクルの共有設計
- [ネイティブ Windows での起動境界](windows-spawn.md) — ネイティブ Windows 起動の境界仕様
- [Windows Codex child launcher（PR1）](windows-codex-launcher.md) — Windows 向け Codex 子ランチャーの設計

---

## 移行計画・旧 URL（折りたたみ）

<details>
<summary>移行計画・受け入れ設計メモ（14 件・内部開発履歴）</summary>

`project scope`（古い方式）から `instance scope`（新しい方式）への移行計画、低レベル事前検査、隔離 global テスト・受け入れ契約の文書です。通常の切り替え手順は上の [project scope → instance scope の切り替え](instance-scope-cutover.md) を参照してください。

- [project 廃止の契約と移行計画（PR1）](project-removal-plan.md)
- [project scope → instance scope の事前検査と低レベル仕様](scope-migration-preflight.md)
- [空の Mail へ切り替える手順（準備中）](fresh-global-update.md)
- [Mail と配送の記録を統合する候補](namespace-state-migration.md)
- [絶対 path の正規化と予約 adapter](absolute-reservations.md)
- [global server の S1 / S2a 準備](global-server.md)
- [隔離 global server の message と通知（S2b）](global-messages.md)
- [隔離 global 予約・contact welcome（S2c）](global-reservations.md)
- [global runtime client の 4a 準備](global-runtime-client.md)
- [隔離 global client の起動と配送](global-delivery-client.md)
- [global client の子・再開の準備](global-child-client.md)
- [global 子 client の契約表](global-child-client-contract.md)
- [R2-Tb v3: 起動・終了 lifecycle と red fixture](r2-tb-lifecycle-plan-v3.md)
- [保存元を維持する B1（未公開）](storage-origin-b1.md)

</details>

<details>
<summary>利用者向けガイドの旧 URL（ORRERY 本体へ移行済み・18 件）</summary>

以下の利用者向けガイドは `gyroid-eth/orrery` へ移行済みです。各ファイルは新しい URL への案内ページです。

- [ORRERY Mail の更新と復旧](agentstack-mail-update.md)
- [Gemini を使う](antigravity.md)
- [Codex App とつなぐ](codex-app.md)
- [画面を見て操作する](computer-use.md)
- [Telemetry の設定](configuration.md)
- [Telemetry の画面で状態と履歴を調べる](dashboard.md)
- [Travel Mode の閉蓋バッテリー運転を試作する](travel-mode-closed-preview.md)
- [agent に仕事を分ける](delegation.md)
- [Telemetry 単体で始める](getting-started.md)
- [ORRERY の指示を移行する](instruction-migration.md)
- [Telemetry 単体を導入・更新・削除する](install.md)
- [agent を起動・再開する](launchers.md)
- [起動時の画面と入力待ちの判定](startup-screens.md)
- [スマホで見る・指示を送る](mobile.md)
- [OpenCode Go・DeepSeek・Local LLM を設定する](native-setup.md)
- [Obsidian と一緒に使う](obsidian.md)
- [常駐 agent を用意する](persistent-agents.md)
- [Telemetry のトラブルを調べる](troubleshooting.md)
- [native Windows の開発用起動を試す](windows-local.md)
- [WSL の鍵束に API キーを保存する](wsl-keyring.md)

</details>

## fork 固有の MCP 連携・隔離検証記録

以下の fork 固有文書を保持します。fresh 移行・常駐化は過去または隔離検証の記録であり、本番への導入手順ではありません。現行の移行方針は upstream #395 / #213 に従います。

- [ChatGPT から使う MCP 接続](chatgpt-mcp.md) — loopback 限定のゲートウェイ、Secure MCP Tunnel、ペアリングと Mac 上の承認、ユーザーが行う設定。
- [ChatGPT から既存エージェントへ追加指示を送る](chatgpt-mcp-message.md) — 専用の Mail 送信者、宛先の許可リスト、プレビューと重複防止、配送状態の照合（既定無効）。
- [fresh送信受付の読取り照合](fresh-message-receipts.md) — 本人の受付記録を再送せず照合するfork契約。未観測を再送許可にしません。
- [fresh MCP公開ツール契約の完全照合](mcp-fresh-tool-contract.md) — 段階38。隠れたページとschema/annotationsの変化を検出し、6ツールの権限を厳密に照合。
- [fresh MCP初期化capabilitiesの照合](mcp-fresh-initialize-capabilities.md) — 段階39。追加機能の宣言やツール一覧変更通知を拒否。
- [fresh MCPのJSON応答深度を固定制限](mcp-fresh-json-depth-attestation.md) — 段階42。Python 3.14等での過深JSON誤受理を防ぎ、status二形式の深度も確認。
- [fresh MCPツールの表示文言固定照合](mcp-fresh-tool-text-contract.md) — 段階41。6ツールのtitle/description改変による未承認の操作案内を拒否。
- [fresh MCP公開ツールの追加メタデータ拒否](mcp-fresh-tool-metadata.md) — 段階40。未知の公開フィールドと不正な説明メタデータを拒否。
- [fresh MCPのstatus本文二形式の一致検証](mcp-fresh-status-dual-content.md) — 段階37。statusの`content`と`structuredContent`が異なる権限を示す場合は拒否。
- [fresh MCPのJSON数値範囲と深い応答の拒否](mcp-fresh-json-number-bounds.md) — 段階36。指数表記のオーバーフローと解析限界を安全に拒否する。
- [fresh MCPプロセス証明でシステムlaunchctlを固定](mcp-fresh-system-launchctl.md) — 段階35。PATH上の同名実行ファイルによるPID・plist偽装を避ける。
- [fresh MCP固定releaseで隔離受信者のread/ack確認](mcp-fresh-pinned-recipient-observation.md) — 段階34。認証済み試験用受信者による正規Mail受信とread/ackを確認し、実agent処理とは区別する。
- [fresh MCP応答のメディア種別・非有限JSON値の検証](mcp-fresh-json-media-attestation.md) — 段階33。実プロセス応答をJSONとして厳密に検証する。
- [fresh MCPの矛盾したJSON-RPC成功/失敗応答の拒否](mcp-fresh-rpc-envelope.md) — 段階32。success resultとerrorが共存する応答を実プロセス検証で受理しない。
- [fresh MCP実効権限フラグの厳密型照合](mcp-fresh-strict-adapter-flags.md) — 段階31。数値 `0` / `1` を真偽値の権限として誤認しない。
- [fresh MCP実プロセス検証のJSON応答一意性](mcp-fresh-unambiguous-rpc.md) — 段階30。重複JSONキーと真偽値RPC IDを拒否し、権限照合の曖昧さを防ぐ。
- [fresh MCP応答後のPID再照合](mcp-fresh-post-rpc-pid.md) — 段階29。最終RPC後のPID変化・判定不能を成功と誤認しない。観測時点の検証であり継続稼働の保証ではない。
- [fresh MCPの実プロセス照合](mcp-fresh-process-probe.md) — 現在のLaunchAgent PID、接続先、送信権限を照合するforkの検証部品。常駐化やMac本番受入は未完了。
- [fresh MCP固定releaseの事前検査](mcp-fresh-release-preflight.md) — 専用service ID・権限・private policy・固定digestを起動前に検査するfork部品。実起動や本番受入は対象外。
- [fresh MCP実プロセス・設定の照合](mcp-fresh-live-service-status.md) — 固定plist・releaseと稼働PID・実効送信権限を照合するfork段階6。常駐化とMac受入は未実施。
- [fresh MCPのLaunchAgent設定を安全に準備](mcp-fresh-service-staging.md) — 本人が確認した固定設定を新規plistとして一度だけ保存。サービス起動と既存環境の変更は行いません。
- [fresh MCPの固定コード・依存import検査](mcp-fresh-import-attestation.md) — 常駐起動前に読取り専用Mail配布物とgatewayを実Pythonで照合するfork段階8。第三者依存は未固定、サービスは起動しません。
- [fresh MCPの検証済みLaunchAgent非起動設定](mcp-fresh-attested-stage.md) — 固定gateway・Mail・依存importを同じPython内で検証してからserveする実行引数を承認digestに固定し、安全にplistを新規作成します。起動はしません。
- [固定release fresh MCPの異常終了と明示復旧](mcp-fresh-pinned-crash-recovery.md) — 段階28。Mac専用fixtureのSIGKILL後、再起動時のPID/権限/receipt永続性と二重送信防止を受入検証。本番復旧や実agent処理は未検証。
- [fresh MCPのCI子プロセス待受診断](mcp-fresh-ci-process-readiness.md) — 段階27。macOS CIで残る隔離子プロセス2件の起動失敗に対し、60秒の有限待機と秘密非露出の真偽値診断を追加。CI解消は未確認。
- [Mac実LaunchAgentでの固定release MCP受入](mcp-fresh-pinned-launchd-sdk-e2e.md) — 段階26。固定source/依存を実LaunchAgentで実行し、PID/接続所有者・SDK・Mail受理・安全な解除を確認。実agent処理やTunnelは未検証。
- [固定releaseのfresh MCP実SDK受入](mcp-fresh-fixed-release-sdk-e2e.md) — 段階25。固定source/第三者依存を同一プロセスで照合した実MCPへSDK接続し、Mail受理と改変拒否を隔離確認。launchd本番切替・Tunnel/実agent処理開始は対象外。
- [fresh MCPの隔離Dashboard接続先](mcp-fresh-dashboard-loopback.md) — 専用loopback Dashboardをplan/固定release起動/承認digestで一致させ、本番Dashboardへの誤接続を防ぐ段階24。実接続受入ではありません。
- [fresh MCPのCI用Pythonを隔離](mcp-fresh-ci-venv.md) — Mac CIで親・隔離子の依存解決を同じvenvに固定し、実import元を検査。固定releaseや本番受入ではありません。
- [fresh MCP検証済みplistの実稼働照合](mcp-fresh-attested-status.md) — plistの全バイトと稼働PID・有効なMCP権限を読み取り専用で照合する段階12。プロセス起動や配送の実証は対象外。
- [隔離fresh MCPの明示承認付き起動](mcp-fresh-attested-start.md) — 専用fixtureに限りbootstrap/kickstartし、実PID・権限を照合する段階13。Mac実接続と停止・復旧は未実証。
- [隔離fresh MCPの明示承認付き停止](mcp-fresh-attested-stop.md) — 実PIDとplistの確認・停止専用承認digestを伴う段階14。Mac実停止と復旧は未実証。
- [隔離fresh MCPの不明結果の読み取り照合](mcp-fresh-fixture-recovery.md) — 段階15。実PIDとジョブ状態を安全に観測しますが、自動再起動や実Mac復旧を保証しません。
- [macOS実launchdの隔離fixtureスモーク](mcp-fresh-launchd-smoke.md) — 段階18の明示opt-in試験。起動・PID観測・解除のみ実証し、fresh本体の受入ではない。
- [隔離fresh MCPの実プロセス・SDK・Mail受入](mcp-fresh-process-sdk-mail-e2e.md) — 独立Pythonと架空agentの実HTTP受入。
- [Mac実LaunchAgentでのfresh MCP・SDK・Mail受入](mcp-fresh-launchd-sdk-e2e.md) — 段階20。隔離fixtureで実サービスのPID・SDK通信・Mail受理・停止を検証。
- [Mac実LaunchAgent再起動後のfresh受付記録と冪等性](mcp-fresh-launchd-restart-receipt.md) — 段階21。専用fixtureの正常停止・再起動後もSDKでreceiptと再送防止を検証。
- [隔離fresh MCP宛先本人の受信・既読・ACK](mcp-fresh-recipient-owner-receipt.md) — 段階22。架空recipientの本人bindingで実Mailのinbox・既読・ACKと再起動後の永続性を検証。実agent処理開始は未検証。

- [Codex 複数アカウント対応の設計](codex-multi-account-design.md)
