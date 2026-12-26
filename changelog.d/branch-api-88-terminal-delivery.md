### Mail の知らせが端末に出たかの読み方を、本家の形だけにした（API 88）

`GET /api/mail/terminal-delivery` は、`?ids=番号,番号` で聞き、Mail の番号ごと、宛先ごとに返します。この fork の API 87 にあった次の物は廃止です。

- `?of=宛先の名前:番号` で聞いて、配列で受け取る形。HTTP 400 を返します
- 状態の `delivered` と `unknown`。`delivered` は `shown` に替わり、分からない宛先は載せません
- `GET /api/edge-messages` の message ごとの `terminal_delivery`

読む側は `ids` の形に直してください。どちらの形かは `/api/version` の `api` で判定できます。

**更新の順番:** 同梱の MCP アダプター（`readonly_server`、`bundled_server`、`dot_server`）を先に更新して再起動し、そのあとで Dashboard を更新してください。新しいアダプターは、API 87 の Dashboard にもつながります。古いアダプターは API 88 を受け付けません。`readonly_server` と `bundled_server` は、つないだまま次の読み取りから止まり、`dot_server` は次に起動する時に止まります。
