### Fresh の Codex 起動・再開で対応する Node.js を選ぶ

Fresh の Codex を起動・再開するときは、選択した `codex` またはシンボリックリンク先に隣接する nvm の Node.js を優先します。nvm 以外では、引き継いだ `PATH` に実行可能な `node` がない場合に、隣接する Node.js のディレクトリを追加します。npm 版で実行可能な `node` が見つからない場合は、設定確認の前に `FRESH_CODEX_NODE_UNAVAILABLE` で停止します。
