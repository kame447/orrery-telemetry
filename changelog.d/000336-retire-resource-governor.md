### 試験導入した独自の負荷制御を廃止し、上流の運用に統一

fork #305 の任意 CLI agentstack-resource を撤去。共有機では変更関連の試験だけを最大2並列で実行し、全体試験は CI に任せる（上流 #1030）。負荷監視は既存の Machine Resources を利用する。次回インストール時に旧 CLI を除去し、既存の runtime lock は削除しない。Mail の応答障害が再発した場合は別件として調査する。API generation の変更なし。
