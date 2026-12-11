# Telemetry #358 の CI 基準データ（2026-12-11）

対象は fork と upstream の150 PR、340 run、363 attempt。run の作成期限は 2026-12-11 14:24:00 UTC、ジョブ状態の取得は同日 14:26:33〜14:31:12 UTC。集計方法・照合例・欠測条件は [ci358-baseline.md](https://github.com/kame447/orrery-telemetry/blob/master/docs/ci/ci358-baseline.md) と [Issue #358](https://github.com/kame447/orrery-telemetry/issues/358) に記載した。

| 対象 | バイト | SHA-256 |
|---|---:|---|
| baseline-20261211.json.gz | 531191 | `983da07bb132c5a1070867fe2d20c7d0108cec0ae3e0dae6dcc875a70ddec806` |
| 展開後の JSON | 6485145 | `6e0c9a492b1912684d7d834fa77b23ac4f02a61d0f78489a10fda00371ddfd69` |

`schema_version=1`。`prs[]` はリポジトリ・PR 番号ごとのスナップショット、`runs[]` はリポジトリ・run ID・attempt ごとの CI 実測。過去の入力は各 run の `changed_files` と3つの SHA、結果は `jobs[]` の OS・ジョブ・失敗 step の `failed_nodeids` を用いる。`failure_positive_comparison_eligible` とジョブの `checkout_verified` を両方確認する。ケース別結果の欠落や取消を含む全体比較の `missed_failures=null` は欠測を表す。

## 第2版（2026-12-12 JST）

取得時点ですでに完了していた分類ジョブを再確認し、fork #323 と #326 の scope を `all` と記録した。初版の採取器は、進行中の run で取得した分類ジョブの行 `Test scope all` を認識せず、終了側の環境変数 `SCOPE: all` を探していた。両版とも PR、ジョブ、時刻、失敗 ID、3 SHA の観測範囲は同一。今回の訂正は監査で指定された2件に限る。[#323 の分類ログ](https://github.com/kame447/orrery-telemetry/actions/runs/48740203657/job/149830297258)・[#326 の分類ログ](https://github.com/kame447/orrery-telemetry/actions/runs/48794721524/job/150016731484)

| 対象 | バイト | SHA-256 |
|---|---:|---|
| baseline-20261211-r2.json.gz | 531191 | `53a4239527ae56fef22965ef0f7bf125c1d9ab4057593312c41df9b8d234ef4f` |
| 第2版の展開後 JSON | 6485160 | `5db64ba58540cdf16ea9e34765ccd040bfc4e7a3c707bd29e20aaf82c25fe930` |

変更したのは2 attempt の `scope`、`scope_source`、`scope_job_id` と、#323 の PR 集計 `actual_scopes`。fork で scope が all と確認できた attempt は211→213、scope 欠測は26→24。失敗照合対象49 attempt、単純一致の取りこぼし42 attempt・延べ1,133件、fork の macOS 7,569.5 runner 分と割当待ち P50/P90 9.8/111.7分を両版から再計算し、一致を確認した。
