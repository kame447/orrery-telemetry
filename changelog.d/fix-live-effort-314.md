### 実行中の CLI agent の推論強度変更を予約

Claude Code、Codex CLI、Antigravity、Hermes が作業中のときの変更要求を保持し、次の空の入力欄で送ります。実際の値とは別に `/api/agents` の `effort_reservation` で予約中・未確認・失敗・取消を返します。agent の終了・再起動、端末での変更、取消で予約は消え、dashboard の再起動でも引き継ぎません。
