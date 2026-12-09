### 切れた Mail 通知が、本文の取得方法（`include_bodies=true`）を案内するよう復元

`fetch_inbox` は既定で本文を返しません（`include_bodies` の既定は false）。上流との統合で、本文が 2000 文字を超えた通知と本文なしの通知から `include_bodies=true` の案内が消えていたため、引数なしで取得した子が本文を読めませんでした。

通知の末尾文（`Call the ORRERY Mail fetch_inbox tool to read the rest` / `Please call the ORRERY Mail fetch_inbox tool to read it`）に ` (pass include_bodies=true)` を加え、末尾文を認識する pane 送信と mobile の表示も、案内付きと従来の文の両方を受け付けます。完全な本文の通知（Body (complete; …)）は変えていません。
