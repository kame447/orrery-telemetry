### pane replay の CI を Ubuntu に集約

- 同期ブランチ宛てで既存の pane replay fixture だけを変更する PR は、Ubuntu の再生試験と公開前チェックで検証する。番号付きの変更記録を1件追加できる。
- 全件検証では pane replay の Python 3.11、3.12、3.14 を Ubuntu で実行し、macOS 固有の試験は引き続き macOS で実行する。
