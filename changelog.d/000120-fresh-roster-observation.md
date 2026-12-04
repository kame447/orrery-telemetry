### A user-facing change

macOS の Fresh モードで、プロセス観測に時間がかかっても未終了の起動を DECK に表示するようにしました。確認できた稼働状態は NETWORK にも反映します。

Fresh の `GET /api/agents` に `native_launch_unended` を追加し、Dashboard API の互換世代を 48 から 49 に更新しました。
