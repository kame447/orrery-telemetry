### Mac のエージェント起動で Brave を選べます

対応する起動方式では My Brave を明示的に選べます。Google Chrome が見つからず Brave がある場合、一時ブラウザーは隔離された Brave を使います。`GET /api/spawn-names` に `brave_browser_status` と `temporary_browser_name` を追加し、`GET /api/version` の API 世代を 69 に上げました（上流の生成速度 API 67、起動フォルダ選択 API 68 を維持）。
