### 閉蓋 helper のコードを保持し、既定無効の API 85 接続を追加

独立した simulator に加え、署名付き XPC client/broker、root 専用 worker、復元 journal と watchdog、launchd テンプレートを保持しました。通常の導入では有効にせず、別途署名した helper と `ORRERY_CLOSED_DISPLAY_HELPER=1` が揃った場合だけ API 85 の開始要求を受け付けます。読み取りアダプターと日英 API 文書も同じ世代に更新しました。

利用者の認証待ちをリース取得から分離し、承認後に稼働と電源を再確認してから確定します。停止が先なら取得しません。モックと隔離ビルドで確認し、正式署名・導入・実機の電源変更は行っていません。[構成と受入条件](../docs/travel-mode-closed-preview.md)
