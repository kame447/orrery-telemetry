### 重い処理のホスト共通実行枠と負荷に応じた入場制御を追加（試験導入）

同一ユーザー・HOME の試験やビルドを任意に agentstack-resource 経由で実行できるようにした。CPU 数で正規化した load average とメモリの観測に基づき新規実行枠を制限し、既存のエージェントやサービスは自動停止しない。期限付き待機と JSON 状態表示を提供する。協調的な CLI であり、管理外コマンドの強制制限、Mail 応答・温度の監視、Cockpit UI は後続。API generation の変更なし。

詳細: [日本語](../docs/resource-governor.md) / [English](../docs/resource-governor.en.md)
