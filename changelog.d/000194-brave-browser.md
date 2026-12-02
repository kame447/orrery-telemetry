### Mac のエージェント起動で Brave を選べます

対応する起動方式では My Brave を明示的に選べます。Google Chrome が見つからず Brave がある場合、一時ブラウザーは隔離された Brave を使います。`GET /api/spawn-names` に `brave_browser_status` と `temporary_browser_name` を追加し、`GET /api/version` の API 世代を 68 に上げました（生成速度は上流の API 67 を維持）。
