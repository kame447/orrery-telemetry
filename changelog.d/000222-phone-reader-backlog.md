### Phone Reader の同時読み込みでページが空白になる問題を修正

Tailscale Serve 経由で Phone Reader を開くと、JavaScript や CSS の同時取得で接続が切れ、502 エラーで画面が空白になることがありました。Reader サーバーの接続待ちキューを 128 に拡張し、同時読み込みに対応しました。
