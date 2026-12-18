# ORRERY ChatGPT MCP（読み取り専用・任意導入）

> Fork: 既存のローカルMCPゲートウェイは `orrery_chatgpt_mcp.server`、独自fresh連携は `orrery_chatgpt_mcp.fresh_server`。上流の読み取り専用入口は `orrery_chatgpt_mcp.readonly_server`、上流の試験用fresh送信は `orrery_chatgpt_mcp.upstream_fresh_server`。既存環境を自動移行・有効化しない。

このページは ORRERY の文書に移りました。[ORRERY でこのガイドを読む](https://github.com/gyroid-eth/orrery/blob/master/docs/chatgpt-mcp.md)。

読み取りアダプターは legacy の API 37–50、52、53、55–86 と fresh の API 34–50、52、53、55–86 に対応します。

Dashboard を API 84 に更新する前に、同梱 MCP アダプターを先に更新し、再起動してください。API 83 までの旧アダプターは API 84 に接続すると、一覧の読み取りも停止します。

<a id="互換性と公開範囲"></a><a id="公開するfield"></a><a id="手動起動"></a><a id="secure-mcp-tunnelの設定"></a>
<a id="接続先での実証"></a><a id="テストと検証範囲"></a>

試験用fresh Mailへの追加指示は、別入口の[第2段階アダプター](FRESH_MESSAGES.md)で明示的に有効化できます。通常の入口は引き続き読み取り専用です。

## 既存のローカルゲートウェイで送信を承認する

送信を有効にした `orrery_chatgpt_mcp.server` では、`orrery_message_preview` が宛先・件名・本文全文と、UTC の承認期限 `expires_at_utc` を返します。ChatGPT が内容と期限を提示したら、確認したプレビューを承認してください。プレビューは作成から10分、またはゲートウェイの再起動で失効します。

- `preview_not_found` の場合、その commit 呼び出しでは送信していません。未送信と確認できたら、同じ宛先と文面でプレビューを作り直し、新しい内容と期限を確認して改めて承認してください。Mac で承認する設定でも、新しいプレビュー用の承認が必要です。
- 送信の応答が途切れた場合や `outcome_unknown` の場合は、元の `idempotency_key` で `orrery_message_status` を確認してください。結果が不明な間は、再送・再プレビューを控えてください。

従来の Mail（project scope と instance scope）に送る場合は、[専用登録を使う送信アダプターの手順](BUNDLED_MESSAGES.md)を参照してください。

OpenAI dots を司令塔にした Mail 連携の手動導入は [dot 司令塔ガイド](../../docs/dot-commander.md) を参照してください。

Meta Muse の Custom Connector 連携の手動導入は [Meta Muse 連携ガイド](../../docs/muse-connector.md) を参照してください。
