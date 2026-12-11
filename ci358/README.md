# Telemetry #358 の CI 基準データ（2026-12-11）

対象は fork と upstream の150 PR、340 run、363 attempt。run の作成期限は 2026-12-11 14:24:00 UTC、ジョブ状態の取得は同日 14:26:33〜14:31:12 UTC。集計方法・照合例・欠測条件は [ci358-baseline.md](https://github.com/kame447/orrery-telemetry/blob/master/docs/ci/ci358-baseline.md) と [Issue #358](https://github.com/kame447/orrery-telemetry/issues/358) に記載した。

| 対象 | バイト | SHA-256 |
|---|---:|---|
| baseline-20261211.json.gz | 531191 | `983da07bb132c5a1070867fe2d20c7d0108cec0ae3e0dae6dcc875a70ddec806` |
| 展開後の JSON | 6485145 | `6e0c9a492b1912684d7d834fa77b23ac4f02a61d0f78489a10fda00371ddfd69` |

`schema_version=1`。`prs[]` はリポジトリ・PR 番号ごとのスナップショット、`runs[]` はリポジトリ・run ID・attempt ごとの CI 実測。過去の入力は各 run の `changed_files` と3つの SHA、結果は `jobs[]` の OS・ジョブ・失敗 step の `failed_nodeids` を用いる。`failure_positive_comparison_eligible` とジョブの `checkout_verified` を両方確認する。ケース別結果の欠落や取消を含む全体比較の `missed_failures=null` は欠測を表す。
