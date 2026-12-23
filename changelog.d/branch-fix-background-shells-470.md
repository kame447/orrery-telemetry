### Claude の裏のシェルが動いている待機を idle にしない

`/api/agents` と ChatGPT MCP が裏のシェルの数 `background_shells`（読めないときは `null`）を返します。Idle Watch は、数が 1 以上の担当がいる間は通常の通知をせず、work がないまま 60 分たったら1回だけ知らせます。
