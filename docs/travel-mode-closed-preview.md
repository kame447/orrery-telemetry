# Travel Mode の閉蓋バッテリー運転を試作する

この試作は独立したローカル HTTP プロセスと模擬 helper で、閉蓋モードの開始・停止とリースの復元を確認するものです。模擬設定は `~/.orrery-closed-display-preview/settings.json` に保存します。模擬 watchdog が異常終了した場合、CLI の再起動時に同じファイルを読み、HTTP を開始する前に旧リースを復元します。同じユーザーで同時に起動できるプレビューは1つです。通常の Telemetry サービスでは閉蓋モードは引き続き利用不可です。

## 既存ツールとの連携調査（試作時の記録）

| ツール | 配布・対象 | 連携と制約 |
| --- | --- | --- |
| Amphetamine と Power Protect | Amphetamine 5.3.2 は Mac App Store 配布。Power Protect の配布リポジトリは MIT で、Apple Silicon 向けの追加コンポーネントです。 | App の AppleScript セッション操作は使えます。5.3.2 と Power Protect の組み合わせでも、外部ディスプレイなしでは期限付きセッションが閉蓋抑止を失い、表示が継続する報告があります。現在の App 単独を、所有者付きリースや復元確認の提供元にはできません。[App Store](https://apps.apple.com/us/app/amphetamine/id937984704) · [Power Protect](https://github.com/x74353/Amphetamine-Power-Protect) · [既知の不具合](https://github.com/x74353/Amphetamine/issues/19) |
| Rucksack | MIT。Apple Silicon 向け閉蓋バッテリー運用を実装しています。対象機種と OS の実機受入は残っています。 | helper には `status` / `acquire` / `renew` / `release` の所有者付きプロトコルがあります。署名付き helper は接続元の署名を検証します。ORRERY から対応クライアントとして接続できる公開契約を確認できていないため、試作では同じ要求・応答形式を匿名パイプ内の模擬 helper と交換します。[電源設計](https://github.com/noahnawara/rucksack/blob/31f00c9a4ba2d3bc7d2b99950e6af211b96beb1c/docs/POWER.md) · [プロトコル](https://github.com/noahnawara/rucksack/blob/31f00c9a4ba2d3bc7d2b99950e6af211b96beb1c/crates/rucksack-core/src/protocol.rs) · [接続元の認証](https://github.com/noahnawara/rucksack/blob/31f00c9a4ba2d3bc7d2b99950e6af211b96beb1c/crates/rucksack-helper/src/server.rs) |
| Clamshell | ベンダー配布の有償アプリ。Apple Silicon、macOS 14 以降。 | URL scheme の開始・停止は非同期で、Shortcuts には状態照会があります。公開された操作にリース所有者と期限を渡す契約は確認できませんでした。裸の開始・停止コマンドを Cockpit に渡す方式は採用していません。[提供元の自動化仕様](https://clamshell.dev/guides/what-is-clamshell) |

## 隔離デモ

```sh
python -m dashboard.travel_closed_preview
```

表示された `http://127.0.0.1:<port>` が試作用 Telemetry です。既存 Cockpit を使わず、隔離した Cockpit bridge の `ORRERY_DASHBOARD_URL` にだけこの URL を渡します。Power 設定の **Start closed-display simulation** と **Stop now** で確認できます。bridge は自身のページからの同一 Origin の操作を、既存の loopback proxy で転送します。模擬状態は通常の実機状態と区別して表示されます。`--battery 20` や `--thermal 2` は試作のセンサー値だけを変更します。

Watchdog は HTTP 側と別プロセスで動きます。16秒の更新期限と、利用者が選んだ最長120分の確定期限を持ちます。更新しても確定期限は延びません。パイプが切れたときは模擬設定を復元し、watchdog の再起動時は残った模擬リースを復元してから要求を処理します。battery 20%以下、熱状態 serious / critical、センサーやエージェント稼働の確認失敗でリースを解除します。リース ID が違う停止は拒否します。

## 実機側の受入条件

- 正式に連携できる provider と、対象 Mac・macOS を確定する。管理者が provider を許可し、ローカルの利用者が各開始を承認する。接続元の OS 認証を担保し、Web・MCP・エージェントへ特権側の操作を公開しない。
- 別途許可を得た通気環境で、外部給電なしに閉蓋後も別端末からエージェントの進捗が観測できることを確認する。手動停止、期限、バッテリー・熱の模擬入力、親プロセスと helper の異常終了・再起動で、元設定が読み戻せることを検証する。
- 熱・低電力の OS 保護、画面ロック、ネットワーク設定が維持されることを確認する。署名付き helper との実通信や実機の閉蓋継続、電源断時の復元はこの試作の未検証範囲です。
