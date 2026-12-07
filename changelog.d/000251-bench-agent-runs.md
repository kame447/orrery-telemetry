### 専用ベンチマーク run のテレメトリ集計器 `bench/agent_runs.py`

run manifest に書かれたセッションの transcript（Claude Code / Codex CLI / agy）を厳密に照合したうえで、起動・作業時間、tool 名別回数、モデル要求数、provider 由来の token、API error 数を JSON と表にまとめる。値を安全に出せない指標は推定せず、理由コード付きの null にする。本文や tool 引数は読み出して保存しない。UI・API・サービスは変更しない。

詳細: [bench/README.md](../bench/README.md)
