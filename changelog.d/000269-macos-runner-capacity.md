### macOS CI の依存導入を ARM 環境へ固定

macOS 試験は `macos-26` ARM ランナーを明示して使います。最新 Intel image では必要な Homebrew bottle がなく、OpenSSL・CMake 等のソースビルドで準備が長時間化したため、Intel への分散案は撤回しました。tmux・fswatch はサポート中の ARM Homebrew を利用し、既に動くコマンドは再導入しません。uv は private venv へ wheel 限定で導入し、準備段階には10分の上限を設けます。

試験項目・4分割・各テストの timeout・必須の結果判定は維持します。ランナー未割当は未完了のまま扱い、実際の取得と全件結果を確認してからマージします。
