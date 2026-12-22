### 稼働中の dashboard がインストール時の commit を返す

変更の無い checkout からインストールすると commit を記録し、`/api/version` が `commit` として返します。
ORRERY のマシン間追従が、checkout ではなく実際に動いている版を確かめるために使います。利用者が頼る項目を足すため、API 世代は 87 です（ChatGPT アダプターの対応世代にも追加）。
