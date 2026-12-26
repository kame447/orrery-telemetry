### ChatGPT の `orrery_message_status` に、知らせが端末に出たかを足す

`terminal_delivery` で、`shown`・`no_session`・`unconfirmed`・`unknown` のどれかと時刻を返します。Dashboard の `GET /api/mail/terminal-delivery?ids=…` と同じ値で、記録が無いときや、この口が無い古い Dashboard では `unknown` です。未配送という意味ではありません。既読と ACK の値は変わらず、互いに推定しません。
