# Gemini Web MCP（任意追加）

Orreryで起動するClaude/Codexから、ログイン済みのWeb版Geminiへ相談するためのローカルMCPです。
Google公式のAPIやAntigravity CLIは呼びません。Orreryの新しい自律エージェント種別ではなく、
既存エージェントが使う相談ツールです。APIキーは不要ですが、Web版Geminiの通常の利用条件と上限が適用されます。

## できること

| ツール | 動作 |
| --- | --- |
| `gemini_web_status` | ブラウザへの接続、ログイン、画面に表示されたモデルを確認 |
| `gemini_web_ask` | 新規会話への質問、または指定した会話URLへの続きの質問 |
| `gemini_web_read` | 指定会話の返答を読み直す。返答待ちが時間切れになったときにも使う |

質問は通常のWeb画面に一度だけ送信します。タイムアウトや切断を理由に自動再送しません。
応答が不明な場合は返された会話URLを開くか、`gemini_web_read`で確認します。
過去の同じ質問への返答との混同を防ぐため、対象の発言が生成中から完了へ移ることも確認します。
非常に速い返答などで生成中の状態を観測できなかった場合も、成功と断定せず読み直しを案内します。
Web版のモデル表示をそのまま返し、CLIのNeon/Argonなどに読み替えません。
モデル切替、ファイル添付、Googleアプリの接続、ログイン、CAPTCHA、追加購入はこのMCPでは行いません。

## 初回セットアップ

macOSの既存BraveまたはGoogle Chrome、Python 3.11以上、Node.js 22以上、npmを使用します。
新しいブラウザやシステムPythonのインストールは行いません。

リポジトリのルートから、変更予定を確認してから実行します。

```bash
python3 integrations/gemini_web/manage.py install --dry-run
python3 integrations/gemini_web/manage.py install
~/.agentstack/integrations/gemini_web/run.sh browser
```

セットアップは専用ペイロードを `~/.agentstack/integrations/gemini_web` に追加し、
Claudeの `~/.claude.json` とCodexの `~/.codex/config.toml` に `gemini-web` だけを登録します。
既存設定はバックアップし、他のMCPや承認設定は保持します。同名の異なる登録や既存のインストールがある場合は停止します。
常駐Mailサービス、既存エージェント、サービス用Python環境は変更しません。

`browser`で開くGemini専用ウィンドウに、利用するGoogleアカウントで通常どおりログインしてください。
普段のブラウザからCookieを読み出したりコピーしたりしません。ログイン状態は専用ブラウザ内に保存されます。
このウィンドウはMCPを利用する間開いたままにします。閉じた後は同じ`browser`コマンドで開けます。

## Orreryから使う

登録後、新しく起動したClaude/Codexで`gemini-web`が利用できます。
Orreryの管理されたClaude childは標準がMailのみなので、起動時のツールに`mcp:gemini-web`を明示します。
対応するcockpit版ではNEW AGENTの「Gemini Web」チェックボックスで選択できます。
既に起動中のエージェントの会話や設定は自動変更しません。
各クライアントの通常のMCP承認手順をそのまま使います。

依頼例：

> Gemini Webの接続を確認してから、この案の弱い点をGeminiに聞いて。返答とあなたの判断を分けて教えて。

Geminiに送るのは指定した質問だけです。作業フォルダ、会話履歴、添付ファイルは自動収集しません。
相談したい背景情報は、送りたい範囲を指定してください。

## 接続と失敗時の扱い

専用ブラウザはローカルのループバックアドレスにだけデバッグ接続を開きます。
MCP本体はstdioで動き、インターネット向けHTTPサーバーは開きません。
複数のエージェントから同時に呼ばれた場合は、ローカルのロックで会話操作の衝突を防ぎます。
Web UIの変更、ログイン要求、利用上限、CAPTCHA、同意画面などが現れた場合は理由を返して止まります。
Googleの認証や保護措置を回避する設定はありません。

| 状態 | 対応 |
| --- | --- |
| ブラウザが起動していない | 上記の`browser`コマンドを実行 |
| ログインや操作が必要 | 専用ブラウザ上で本人が通常の手順を完了 |
| 処理中 | 実行中の相談が終わってから利用 |
| 送信後に時間切れ | 会話URLを確認し、`gemini_web_read`。同じ質問を即座に再送しない |
| 利用上限または画面が未対応 | Webの案内を確認。別アカウントへの切替や制限回避はしない |

開発用に`ORRERY_GEMINI_WEB_CDP_URL`で明示的なループバックHTTP接続先を指定できます。
既定は専用profileの`DevToolsActivePort`を遅延読取します。
接続が未設定でもMCPの初期化とツール一覧の取得はでき、利用時に状態を返します。

## 利用条件と消費量

「非公式」という分類だけで規約違反とは判断できませんが、この接続方式の包括的な許可も確認できていません。
[Google利用規約](https://policies.google.com/terms?hl=ja)は、保護措置の回避や
機械可読な指示に反する自動アクセスを禁止しています。
[Geminiのrobots.txt](https://gemini.google.com/robots.txt)は2026年12月7日の確認時点で
`/app/`と`/chat/`をDisallowにしています。
人が依頼するブラウザ操作への適用範囲について、Googleの明確な例外は確認できていません。

[Gemini Appsの利用上限](https://support.google.com/gemini/answer/16275805?hl=ja)と
[AntigravityのPlans](https://antigravity.google/docs/plans/)の説明だけでは、両方の枠が
完全に独立しているとは確認できません。MCP接続自体が消費量を減らすわけではなく、
実際の利用枠と親エージェントの消費量を含めて判断してください。節約率や無制限の利用を保証しません。

## 開発確認

```bash
cd integrations/gemini_web
npm ci --ignore-scripts
npm test
```

セットアップの設定保存テストはリポジトリのpytestから実行します。
実Googleアカウントを使わないfixtureでURL境界、重複送信防止、応答待ち、ロックなどを検証します。
実Webへの疎通とMCP経由の往復は別に確認し、未実施なら完了として扱いません。

登録を解除する場合は `claude mcp remove --scope user gemini-web` と
`codex mcp remove gemini-web` を使用します。これらはGoogle上の会話や専用profileを削除しません。
