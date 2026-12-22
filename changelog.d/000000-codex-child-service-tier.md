### Codex の子ごとに速度を指定できるように

`POST /api/spawn` の `service_tier` と `spawn_child.sh --codex --service-tier` で、その子だけの速度（Fast など）を指定できます。指定できるのは、手元の Codex の catalog が選択したモデルに載せている ID だけです。指定しなければ、これまでと同じ引数で起動します。共通の `~/.codex/config.toml` は変えません。
