### Gemini project-key 試験の依存を固定

preregister の手前で意図的に終了する fixture が tmux をホストの Homebrew に頼っていた点を修正しました。専用 mock tmux と選択中の Python を使い、Intel・ARM の導入先に依存せず project-key を検証します。ランチャーの終了値と出力を保持し、preregister に到達しなかった場合も原因を表示します。
