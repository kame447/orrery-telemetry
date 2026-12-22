### 実行中の CLI agent の推論強度変更を予約

Claude Code、Codex CLI、Antigravity、Hermes が作業中か承認・質問・選択の画面のときの変更要求を保持し、次の空の入力欄で送ります（tmux 3.8 以上。古い tmux では保持せず理由を表示します）。後から自動で行う入力は、空の入力欄を確認できた画面にだけ行います。実際の値とは別に `/api/agents` の `effort_reservation` で予約中・未確認・失敗・取消を返します。agent の終了・再起動、端末での変更、取消で予約は消え、dashboard の再起動でも引き継ぎません。
