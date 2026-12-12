# Travel Mode の閉蓋バッテリー運転を試作する

この試作は独立したローカル HTTP プロセスと模擬 helper で、閉蓋モードの開始・停止とリースの復元を確認するものです。模擬設定は `~/.orrery-closed-display-preview/settings.json` に保存します。模擬 watchdog が異常終了した場合、CLI の再起動時に同じファイルを読み、HTTP を開始する前に旧リースを復元します。同じユーザーで同時に起動できるプレビューは1つです。通常の Telemetry サービスでは閉蓋モードは既定無効です。API 85 の実機接続も、下記の署名付き helper と明示設定の両方が揃うまで利用できません。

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

## 実機向け helper のコードと接続条件

`dashboard/travel_closed_provider.py` に、macOS の `SleepDisabled` の読み戻し・設定・復元を行う限定 helper を試作しました。書き込みは固定の `/usr/bin/pmset -a disablesleep` の0/1に限定し、既存の抑止や不明な状態があれば開始を拒否します。root 専用の復元記録を先に保存し、同じ記録から再起動時に復元します。復元後は先に「復元済み」の印を永続化し、記録の削除後も directory を fsync します。削除が電源断で戻っても、後から利用者が変更した設定を再度上書きしません。削除の永続化が未確認の間は新規リースと settled を拒否します。有効な元設定0の記録がある復元時は、最初の読み取りに失敗しても固定0への書込みを試みます。後の読み戻しが成功するまでは記録と unknown を維持します。無記録・不正記録では書き込みません。モック試験は実コマンドの実行を差し替え、期限、所有者、残量・熱、電源切替での再適用、解除失敗後の復元を検証します。[参考実装の電源観測と復元設計](https://github.com/noahnawara/rucksack/blob/31f00c9a4ba2d3bc7d2b99950e6af211b96beb1c/docs/POWER.md)

- 接続元の契約。root のローカル broker は `NSXPCConnection.setCodeSigningRequirement(_:)` で事前承認した Team ID と署名識別子の両方を要求し、接続の `effectiveUserIdentifier` を使います。root から読み込む実行ファイルとモジュールは利用者が書き換えられない場所に配置します。`acquire(uid, seconds)` は60〜7200秒の固定期限を設定してリース ID を返し、`active`・`renew`・`release` は同じ UID と ID を求めます。更新が途絶えると16秒の心拍期限を基準に監視が復元し、固定期限は延びません。[Apple の接続署名要件 API](https://developer.apple.com/documentation/foundation/nsxpcconnection/setcodesigningrequirement(_:))
- ソース実装。`dashboard/travel_closed_ipc.swift` を既定では利用者側クライアント、`-D CLOSED_DISPLAY_BROKER` では root 側 broker としてビルドできます。双方が XPC ピアのチームと識別子を検証します。取得はコンソールの利用者に限定し、専用クライアントが LocalAuthentication で今回の期限を表示して認証を求めます。broker 専用の匿名パイプを通して worker に接続由来の UID を渡します。
- 署名の接続条件。パッケージには署名対象の埋め込み Info.plist に `ORRERYClosedDisplayTeamID` を設定し、broker と client にそれぞれ `org.orrery.closed-display.broker` と `org.orrery.closed-display.client` を署名識別子として与えます。両方を Hardened Runtime 付きで署名し、デバッグやライブラリ検証の緩和を許す entitlement を付与しません。埋め込みの Team ID がない隔離ビルドでは接続を開始しません。署名済みパッケージの配布と接続は未検証です。
- 配布ファイルの検査。broker は実行前に固定パスの親から順に root 所有・書込権限・ACL を確認し、payload 内の隠しファイルを含む全ファイルとディレクトリを検査します。symlink、特殊ファイル、他の利用者が書き込める mode/ACL、venv の外部 home 設定があれば worker を起動しません。専用 Python はコピー済みの自己完結 runtime とし、`runtime/bin/python3` と `runtime/lib` を同じ検査済ディレクトリ内に置きます。継承環境を渡さず、固定 `PYTHONHOME` / `PYTHONPLATLIBDIR` と `-s -S -P` で Python の起動時 import をその runtime 内へ固定します。復元先の `/private/var/db` の親経路も確認します。復元用ディレクトリは root 所有の0700に加え、内部ファイルの所有者・書込権限・symlink・拡張ACLも検査し、不明なら復元要求を受け付けません。通常 installer にこの配布処理は含めません。
- 復旧構成。`dashboard/org.orrery.closed-display.plist.example` は launchd のリポジトリ内テンプレートです。クラッシュや一時的な読戻しエラーで worker が終了したら再起動し、復元後にだけ `ready` を返します。判読不能な復元記録は保持し、broker は正常終了して管理者の対応を待ちます。署名と root 所有の配布ファイルを検証したうえでの別途導入が前提です。テンプレートの検証範囲は構文、隔離ビルド、モック試験です。
- 明示設定と API 接続。通常 installer は helper を導入しません。署名済み client・broker・専用 Python runtime とモジュールを固定の root 所有ディレクトリへ別途配置したうえで、Telemetry 起動時の `ORRERY_CLOSED_DISPLAY_HELPER=1` を明示した場合だけ、API 85 の閉蓋開始を利用できます。設定がない場合は client の調査も起動も行いません。認証中は状態を未確認として返し、承認後に電源と稼働中 agent を再観測してから commit します。停止が先なら取得せず、取得が先なら同じリースを解除し、復元を読み戻してから Off を表示します。現在の Cockpit は simulator 操作までで、実機用ボタンは自動公開しません。
- 電源切替の通知。watchdog は4秒ごとの確認に加えて、IOKit が AC とバッテリーの切替時に notifyd へ送る `com.apple.system.powersources.source` を受け取り、次の確認を待たずに設定を再確認します。登録できない環境や通知 FD の切断・EOF・読み取り異常時は4秒ごとの確認に戻ります。停止制御 FD 自体が異常なら新しいリースを拒否し、復元を試みて worker を終了し、既存の launchd 復旧経路に委ねます。予期しない例外でも監視 thread だけを終わらせず、新規リースを拒否し、復元を試みて worker を終了させます。判読不能な復元記録は保持します。模擬試験では通知での即時確認、通知処理中の復旧停止、登録と解除を確認し、非特権の受信登録だけを行う試験もあります。今回の修正では実機の電源切替を行っていません。
- 未検証。正式な署名・導入後の XPC、LocalAuthentication の実ダイアログ、launchd 復旧、実機の閉蓋継続と OS 保護は検証していません。実機の AC 切替で通知が届く時間と、通知より先に強制睡眠に入る機種があるかどうかも未検証です。
- 代替の provider。Rucksack の v2 Unix socket は `status`・`acquire`・`renew`・`release` を持ち、リリース版は `io.rucksack.cli` と配布元の Team ID を検証します。既存 helper を使うには配布元が公式に許可する署名付きクライアントが必要です。既存の署名要件を変更せずに使える契約を配布元と確認するか、ORRERY 専用の署名付き broker を実装します。[v2 API](https://github.com/noahnawara/rucksack/blob/31f00c9a4ba2d3bc7d2b99950e6af211b96beb1c/crates/rucksack-core/src/protocol.rs) · [署名と所有者の検証](https://github.com/noahnawara/rucksack/blob/31f00c9a4ba2d3bc7d2b99950e6af211b96beb1c/crates/rucksack-helper/src/server.rs)
