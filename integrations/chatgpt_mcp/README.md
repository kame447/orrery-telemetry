# ORRERY ChatGPT MCP（読み取り専用・任意導入）

> Fork: 既存のローカルMCPゲートウェイは `orrery_chatgpt_mcp.server`、独自fresh連携は `orrery_chatgpt_mcp.fresh_server`。上流の読み取り専用入口は `orrery_chatgpt_mcp.readonly_server`、上流の試験用fresh送信は `orrery_chatgpt_mcp.upstream_fresh_server`。既存環境を自動移行・有効化しない。

このページは ORRERY の文書に移りました。[ORRERY でこのガイドを読む](https://github.com/gyroid-eth/orrery/blob/master/docs/chatgpt-mcp.md)。

読み取りアダプターは legacy の API 37–50、52、53、55–82 と fresh の API 34–50、52、53、55–82 に対応します。

<a id="互換性と公開範囲"></a><a id="公開するfield"></a><a id="手動起動"></a><a id="secure-mcp-tunnelの設定"></a>
<a id="接続先での実証"></a><a id="テストと検証範囲"></a>

試験用fresh Mailへの追加指示は、別入口の[第2段階アダプター](FRESH_MESSAGES.md)で明示的に有効化できます。通常の入口は引き続き読み取り専用です。
