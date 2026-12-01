### NETWORK の親子関係取得を軽量化

親子関係専用の要求では通信集計を省略し、確定済みの親子関係・独立エージェントについて過去のメールを推定に使用しません。詳細取得には従来の集計を維持します。

### Experimental transaction-maintained graph summaries

Adds an opt-in persistent Mail graph index for append-time communication counts and timestamp diagnostics. Readers fall back to the original aggregation on invalidation; installation and rebuilding require explicit offline maintenance.
