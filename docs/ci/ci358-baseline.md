# Telemetry のテスト選択を検証する CI 基準

2026年12月11日に、fork の直近100 PR と upstream の直近50 PR の `tests.yml` を調べた。PR イベントで作成された340 run と、再実行を含む363 attempt が対象。失敗した step の時間内に pytest が記録した失敗は108ジョブ、533種類の ID だった。このうち、当時の変更パス・3つの SHA・実行 scope を確認できた33 PR・49 attempt・86ジョブの508種類を、選択器の照合に使える。[固定版のデータとハッシュ](https://github.com/kame447/orrery-telemetry/blob/9adb855a1fe97162936fd7ac42e41c2005418b82/ci358/README.md)・[調査と設計の記録](https://github.com/kame447/orrery-telemetry/issues/358)

| リポジトリ | PR / run / attempt | macOS 待ち P50 / P90 | macOS runner 分 | Linux runner 分 |
|---|---|---:|---:|---:|
| fork | 100 / 226 / 240 | 9.8 / 111.7 分 | 7,569.5 | 5,293.8 |
| upstream | 50 / 114 / 123 | 2.0 / 42.9 分 | 3,972.1 | 207.3 |

待ちは割当済みジョブの作成から開始まで、runner 分は終了済みジョブの実行秒を合計して算出した。再実行に引き継がれた167件の過去の成功結果は重複計上を除いた。観測終了時点で待機中・実行中のジョブの最終占有は未確定。

## スキーマ v1 の読み方

| フィールド | 用途 |
|---|---|
| `prs[]` | リポジトリ・PR 番号、取得時の base/head、全変更パス、対応する run ID |
| `runs[]` | リポジトリ・PR 番号・run ID・attempt、当時の変更パス、実測 scope、CI の根拠 URL |
| `base_sha`, `head_sha`, `merge_sha` | イベントの入力と、実際に checkout した合成 merge。35 attempt は event base と第1親が不一致、22 attempt は取消で完全な checkout を確認できず、いずれも照合対象外 |
| `jobs[]` | OS・ジョブ・待ち秒・実行秒・失敗 step と pytest ID。`carried_from_prior_attempt=true` ならその attempt の占有は欠測 |
| `full_comparison.missed_failures` | 完全なケース結果と候補を照合できない場合は `null`。取消・全件 skip・証拠欠落から漏れ件数を推定しない |

過去の失敗を照合するには、`failure_positive_comparison_eligible=true` の run から、`checkout_verified=true` で `failed_nodeids` があるジョブを選ぶ。各 ID の最初の `::` より前が pytest ファイルである。同一ファイルが複数の OS・専用ジョブで動く場合、それぞれの実行先で確認する。

## 回帰例

- fork #344 は API の head が `dcc8d05b`、CI の実 merge が `8db36a47`。実 merge の第1親は `3ddc5cff` だった。head だけを照合キーにすると実際に走ったツリーを特定できない。[実 merge](https://github.com/kame447/orrery-telemetry/commit/8db36a47460fac237e8b52c589d6d4c40a7e985a)
- upstream #1043 では `dashboard/terminal_state.py` など3ファイルの変更時に、macOS の `tests/test_screen_mcp.py::test_windows_catalog_probe_uses_only_read_only_permission_check[normal]` が失敗した。照合可能な全履歴に「変更パスに含まれる試験だけ」という仮の規則を当てると、延べ1,360件のうち1,133件が対象外になる。この試算は実際の選択器の結果や、変更と失敗の因果を表すものではない。[失敗ジョブ](https://github.com/gyroid-eth/orrery-telemetry/actions/runs/48786908051/job/149989722777)

この基準で評価できるのは観測済みの失敗である。過去の失敗をすべて拾えても未知の回帰は残り、runner 分の削減効果は同じリビジョン・条件で別途計測する。
