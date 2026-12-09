### Fresh の起動表示を API 81 として公開する

macOS の Fresh モードで、プロセス観測に時間がかかっても未終了の起動を DECK に表示するようにしました。確認できた稼働状態は NETWORK にも反映します。

Fresh の `GET /api/agents` に `native_launch_unended` を追加しました。

Dashboard API 世代を 81 に上げ、読み取りアダプター・文書・契約試験をこの変更と一緒に更新しました。別の統合 PR を待つ必要はありません。
