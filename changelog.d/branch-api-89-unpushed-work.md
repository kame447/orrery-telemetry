### push していない作業をカードで調べる方法が変わりました（この fork の API 89）

`GET /api/unpushed-work` は同じ PC から専用ヘッダー `X-Orrery-Unpushed-Work: 1` を 1 回だけ付けて呼びます。名前だけの照会には 403 を返します。
各行の `detached` と `upstream` は廃止しました。比較先の記録がない時は件数が `null` になり、調べられなかった予約がある時は `unchecked` が `true` になります。
先に新旧の応答に対応した本体と MCP アダプターに更新してください。同梱のアダプターは引き続き API 87・88 も読めます。続いて Dashboard を更新します。
