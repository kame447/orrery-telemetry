### 端末で動かない相手への Mail を「届いていない」と出さないように

ChatGPT（`orrery-daemon`）、Codex App、Dots、Muse は、端末ではなく自分の接続で Mail を読みます。それでも、同じ名前の端末が無い事だけを見て `no_session` を返していたので、届いた Mail に `Not delivered` が毎回付いていました。この 4 つと、種類が分からない宛先は、`unknown` を返します。端末で動くエージェントが終了していた時は、今までどおり `no_session` です。
