# 重い処理の負荷制御（試験導入）

macOS / Linux では、試験・ビルドのようにフォアグラウンドで終了する処理を
`agentstack-resource` 経由で起動できる。同一ユーザー・同じ HOME の複数エージェントや
worktree は同じ実行枠を使う。通常の推論、Mail、MCP、Dashboard は対象にしない。

```sh
agentstack-resource status
agentstack-resource run -- python -m pytest -q tests/test_example.py
agentstack-resource run --wait-seconds 120 -- make
```

リポジトリから試す場合は `./bin/agentstack-resource` を使用する。
既定の実行枠は論理 CPU 4 個につき1枠、最大2枠。1分 load average / CPU 数が
0.8 以上、5分値が 1.0 以上、またはメモリ警告なら1枠に制限する。
1分値が1.5以上、メモリ危険または観測不能なら新規実行を許可しない。
5分値を使うことで負荷低下直後の再増加を抑えるが、完全な状態機械ではない。
macOS は OS の memory pressure、Linux は MemAvailable / MemTotal の近似値
（15% 未満で警告、5% 未満で危険）を使う。cgroup 個別制限は未対応。
待機上限は既定600秒。期限切れは終了コード75。待機順はFIFOを保証しない。

## 境界と今後の課題

- 実行枠は `~/.agentstack/runtime/resource-governor` のプロセス間ロックで共有する。
  ロックファイル自体は残す。消さないこと。通常終了・例外時は記述子を閉じて解放する。
  `--state-dir` は隔離試験用であり、別の実行枠を作ることになる。
- 既存のプロセスやサービスを自動停止しない。枠を縮小しても実行中の処理は続ける。
  シグナルは実行した直接の子へ転送する。バックグラウンド化・デーモン化する
  コマンド、孫プロセスの完全な追跡、強制終了した監督プロセスからの孤児回収は対象外。
  子が継承した記述子を閉じた場合、監督プロセスの異常終了後まで枠を保証しない。
- この段階は協調的なCLIであり、直接の `pytest` や任意シェル、別ユーザー・別HOMEの
  プロセスは制限されない。CPU/メモリのOSレベルの割当・予約ではない。
- Mail応答の監視、温度、全実行経路への自動適用、Cockpit表示と設定、
  プロセスツリーの安全な中断・再開は後続作業。個別障害の原因調査とも区別する。
