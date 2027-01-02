# 周期観測・状態引き継ぎの実験（#581）

**開発者向け。実運用では未接続です。** これは定期処理サービス、既存 Idle Watch の置き換え、永続台帳、起動フックのいずれでもありません。通常の会話・監視・通知・再開は変えません。 将来のインストールでソースが配置されても、現サービスから呼び出す接続はありません。

## この枝で確認する範囲

| モジュール | 境界 |
| --- | --- |
| `periodic_observation.py` | 確認済み観測の比較。変化・異常・変化なし・不明を区別し、未知・古い観測・時刻逆行・同時刻競合を起動候補にしない。 |
| `periodic_transition.py` | 同一の確認済み世代・指示・状態・観測・イベント・完了情報を照合し、次の状態を提案する純粋関数。実保存や実行権限は持たない。 |
| `periodic_state_sql.py` | 合成データ専用の共有メモリ SQLite。明示的な初期化・登録、競合時の保留、計画と状態更新のトランザクション、履歴キーの再利用拒否を検証する。 |

`MemoryState` はファイル名や本番 DB 経路を取らず、限定された合成名の `mode=memory&cache=shared` URI だけを使用します。最後の接続が閉じると状態は消えます。スキーマが無いと読み取りは保留し、勝手に作成しません。
同一の owner/task は source・scope・source_generation が変わっても同じ台帳キーとなり、完全な Identity の照合が必要です。再登録で別台帳を作りません。別の正当な owner/task は区別します。現 schema は厳密な整数 1 のみです。
`identity_verified` 等のフラグは呼出側が満たす前提であり、認証・認可の証拠ではありません。計画は不活性な記録で、実行予約・送信許可・完了証明ではありません。

現メモリ実験は変化なし・不明の観測では台帳を更新しません。計画を作らなかった観測に使った未使用のイベントキーは、新たに消費済みとして記録されません。そのため、同じキーで別の新鮮な観測が届くと計画候補になり得ます。本番では予定された観測とその証明を一意に結び付け、変化なし・不明を含む再配送を識別し、同じキーに異なる観測があれば保留する仕組みが別途必要です。現実験はこの起動前の重複防止を提供しません。

### 起動前の occurrence 照合（テスト内の別の参考実装）

`tests/test_periodic_occurrence_reference.py` は、確認済みの occurrence を不変の受領候補として照合する純粋な参考実装です。実際の MemoryState、スケジューラ、実行処理には接続しません。既存の制限はこの試作だけでは解消されません。

- 観測自体が確認済みで新鮮なら、後段の「変化なし」や計画側 HOLD とは独立して受領候補を提案します。同一の owner/task と event_key に観測の完全な Identity、fingerprint、kind、時刻とその型を結び付けます。同じキーの異なる観測を受け入れず、同一の観測は既存候補を参照するだけです。
- 観測自体の欠落・未確認・不正・期限超過、順序不明、受領索引の完全性未確認なら HOLD とします。新規候補の容量が不足・未確認なら HOLD とし、いずれも既存候補を消去しません。期限超過によるキーの再利用、メモリ喪失後の未使用証明、実際の取得証拠の真正性は提供しません。
- 本文・指示・状態・トークンは保持しませんが、識別メタデータの匿名化を意味しません。受領候補を公開ログや永続データに書きません。二つの独立した空索引の読み取りから純粋候補が二つ成立し得るため、実運用には検証済みの取得証拠と原子的な永続クレーム、実行直前の再確認が別途必要です。
- 45 合成条件を各2回確認し、既存の純粋 planner の制限、凍結レコード、独立した候補の競合を別に確認しました。実 Python の隔離実行のみで、正式 CI・実データ・実行・削減効果は未検証です。

## 合成試験だけ

試験ファイルは `tests/test_periodic_observation.py`、`tests/test_periodic_transition.py`、`tests/test_periodic_state_sql_independent.py` です。合成 Identity、時刻、内容、完了情報のみを使用し、本物の Mail、モデル、アカウント、台帳には接続しません。
開発時の隔離実行はそれぞれ 6、16、13 個の試験関数が合格しました。これは正式 CI・実機・障害後のディスク復旧・実際のトークン削減の証明ではありません。

## まだ必要な本番境界

- 実際の定期処理登録・owner/scope の証明、信頼できる発行元による stable task ID の割当と、明示的 rebind 前の identity・権限の再検証。
- 非公開ファイル・DB の所有者と権限検証、クラッシュ耐久性、欠損・復元・旧履歴削除を検出できる完全性の証拠。現メモリ実験は最新履歴との整合を検査するが、外部から削除された古い履歴をすべて検出するものではない。
- 実行前の永続的な排他 claim、実行と結果の一意で検証可能な対応、不明結果の専用 reconciliation。未確定・期限超過・競合時に再実行を自動承認しない。
- `thread-instructions.md` と `thread-state.md` の同一世代での引き継ぎ・履歴保持、明示的 opt-in。現コードにはそれらの実ファイル保存・読み込みやスケジューラ接続がない。
- 同じ作業・モデル・観測範囲で従来方式と比較した実完了結果、起動回数、通常入力・キャッシュ読込・生成の実測。削減率はまだ不明。

## English summary

Developer-only, disconnected experiment. A test-only occurrence reference compares verified observation tuples without changing the plan ledger; evidence authenticity, complete indexes, and atomic claims remain external prerequisites. Insufficient or unverified capacity holds new proposals, not exact existing references. The comparator and transition planner are pure; the SQLite adapter uses synthetic shared memory only and loses all state when its last connection closes. A verified owner/task names one ledger across source/scope changes; full identity is still checked. A plan is inert, never a dispatch claim or proof of authority. Unchanged and unknown observations do not write the ledger or consume an otherwise unused event key. A future ingress must bind and deduplicate each verified occurrence, and hold conflicting evidence for the same key before any dispatch. Missing, stale, conflicting or uncertain observations and receipts hold rather than authorizing a retry. The 6, 16 and 13 isolated test functions passed; formal CI, real durability, real identity/dispatch integration, historical-ledger integrity against external deletion, and provider token savings remain unverified. No operational setup is supported by this branch.
