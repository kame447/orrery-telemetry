# ORRERY JSONL PoC

上流承認未確認の提案段階です。Rust は `dashboard.turn_outcome._rows` の比較用に、UTF-8 置換デコード済みの文字列から Python の `list[dict]` を作ります。Telemetry のファイル選択、読み取り量、キャッシュと状態判定は既存の Python 処理を使います。

文字列の分割は Python の `str.splitlines()` と同じ区切りを対象にします。serde_json が読めない行や互換性のために除外した行は、元と同じ Python デコーダーで処理します。パーサーと Python オブジェクト変換の両方をベンチマークに含めます。

## ローカルでのビルド

Rust、Cargo、対象 CPython とシステムのリンカーを用意し、隔離した Python 環境を使います。コマンドはリポジトリルートから実行し、`POC_PYTHON` は隔離環境の Python を指します。

```sh
uvx --from maturin==1.16.0 maturin build --release --locked \
  --manifest-path bench/rust-jsonl-poc/Cargo.toml --interpreter "$POC_PYTHON"
```

生成された wheel をその隔離環境にインストールします。プロファイル、測定本体と回帰照合は [計測ブランチ](https://github.com/kame447/orrery-telemetry/tree/bench/rust-cpu-profile-739-20261202/bench) にあります。\`compare_jsonl_739.py --rust --verify-only\` は、短いログ、長いログの末尾、破損レコードと Unicode、同一ファイルへの追記後で完全一致を確認します。

実際の配布では OS とアーキテクチャ別の wheel が必要です。\`abi3-py311\` とした最小版の検証結果と、PoC を採用しない理由は計測レポートに記載しています。
