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

## 直近のマージと選択器 v1（2026-12-12 JST）

**11 PR・26 run・28 attempt はすべて `all` で、`selected` は0件。** #363 の `4483a8fd` を固定し、マージ前の全 `tests.yml / pull_request` attempt について、CI が checkout した Git merge と当時の base・head を使いローカルで再生した。対象は 12月12日 00:47:37 JST 時点で fork の master にマージ済みの #338 と、そのほかマージ時刻が新しい10本。#330 は当時 open だった。マージ済み11本の最終 head の CI はすべて成功し、選択ファイルは全件 `null`（全対象を保持）だった。[選択器の固定版](https://github.com/kame447/orrery-telemetry/commit/4483a8fd0800af681d623005268051fdee678aa4)・[機械可読データ](./replay-recent-merges-20261212.json.gz)

| 最終 head での理由 | 該当 PR |
|---|---|
| `unsupported_change` | #338、#344 |
| `protected_path` | #320、#311、#310 |
| `unverified_dependency` | #321、#322、#298 |
| `unverified_checkout` | #312、#313、#287 |

**失敗を直接突合できたのは5 attempt、macOS の6 ID。6件すべてが選択に含まれ、観測した失敗の取りこぼしは0件だった。** 内訳は #287 の2 attempt で3 ID、#298・#310・#313 で各1 ID。各ジョブの checkout SHA、失敗ステップ内の pytest 終了要約、完全な node ID をログで再確認した。#310 は同じ run の別ジョブが取り消されており、完了した macOS ジョブで確認できた1 ID のみをこの6件に含めた。[#287 の2 ID](https://github.com/kame447/orrery-telemetry/actions/runs/48277973582/job/148212789721)・[#310 の失敗ジョブ](https://github.com/kame447/orrery-telemetry/actions/runs/48514411277/job/149040737532)

**全 OS の漏れ件数は28 attempt すべてで欠測（`full_comparison_missed_failures=null`）。** 過去の run は成功11、失敗7、取消10。取得できた artifact は分割実行の証拠とタイミングで、全 OS の全ケースの結果は揃わない。失敗 ID の観測がない OS は `coverage_by_os` で `null` とした。3 SHA の照合ができたのは24 attempt。上表の最終 head 3件では実 merge の第一親と event base が異なり、#311 の初回は event の revision が欠測だった。4件とも全件へ戻し、失敗の包含判定には使っていない。#338 は初版の採取時に実行中だったため、完了後の12ジョブと `Test scope all` を再確認した。[#338 の run](https://github.com/kame447/orrery-telemetry/actions/runs/48758226792)

追加データは `schema_version=1`。各 attempt に event SHA とその取得元、実 checkout と両親、選択理由と変更パス、OS 別に確認した失敗、ジョブ・成果物・欠測理由を記録した。`final_head_summary` は各 PR の最終 head のみ、`summary` はマージ前の再実行を含む。ジョブと artifact 一覧の取得は 00:48:38 JST まで。gzip は16,582バイト、SHA-256 は `1d5e0cb9bba3f69cad130fcf02a9777f28003083cdb858dfebdb25e68c0ddaff`。展開後は178,685バイト、SHA-256 は `3cb9af3666ae3bc1521ab04257972bd43a35c77ecbb7a87062ae6f0f0beace47`。
