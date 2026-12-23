### Mail の通知が端末に届いたかを、既読とは別に返す

`/api/edge-messages` の各 message と ChatGPT の `orrery_message_status` に `terminal_delivery` を足しました。`/api/mail/terminal-delivery` は、宛先と Mail の番号の組をいくつも渡して、同じ値をまとめて読めます。`delivered`・`no_session`・`unconfirmed`・`unknown` のどれかと時刻を返します。既読と ACK の値は変わらず、互いに推定しません。記録が無いときは `unknown` で、未配送という意味ではありません。更新前の watcher が残した成功の記録は、既読のため入力を省いた分と区別できないので `unknown` になります。
