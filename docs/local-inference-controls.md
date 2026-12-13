# Orrery からローカルモデルと VRAM を管理する

[English](local-inference-controls.en.md)

Cockpit ヘッダーの `GPU / Models` から接続先マシンを選び、登録済みモデルをロード・切り替え・アンロードできます。VRAM は GPU が報告した実測値を表示します。使用量は、モデルを切り替えるか、不要なモデルをアンロードして調整します。自動アンロードまでの待機時間も 60〜3600 秒の範囲で変更できます。

## 利用時の動作

- 一覧でモデルを選び、ロードボタンを押すと準備を開始します。準備中も画面で状態を確認できます。
- New agent から登録済みモデルを使った場合も、最初の推論リクエストで自動ロードします。モデル一覧の取得だけではロードしません。
- 切り替えでは現在のモデルを停止し、その GPU プロセスの終了を確認してから次をロードします。
- 推論中・直接接続中・同じモデルの管理対象 dsh セッションがある間は、切り替えとアンロードを拒否します。別の GPU ジョブも強制終了しません。
- 未使用のまま設定時間が経つとアンロードします。次の推論で再びロードできます。
- パネルを閉じている間は専用の状態ポーリングを止めます。GPU の値を取得できない場合は推測値を出しません。

## 対応構成

Linux の同一ユーザーの systemd サービス、NVIDIA GPU 1 枚、既存のローカル推論認証を使用します。Cockpit、操作元と接続先の Telemetry、peer relay を処理する ORRERY Mail をこの機能を含む版に更新してください。Mac の Cockpit から、接続済み Linux peer を操作できます。

Dashboard は通常の project mode で使用します。fresh/global mode、および管理サービス未設定のマシンでは操作できない理由を表示します。推論サービスは loopback にバインドした、`/v1/models` に自身の登録 ID を返すサービスを使用します。

## 初期設定

通常の installer は `local_inference_broker.py` と `local_inference_manager.py` を `~/.agentstack/hooks/` に一緒に配置します。モデルの登録、unit の作成・有効化、起動中モデルの停止は行いません。稼働中の Mail は [更新手順](https://github.com/gyroid-eth/orrery/blob/master/docs/agentstack-mail-update.md) に従って更新します。

管理者がモデルごとに既知の systemd user unit と専用の loopback ポートを用意し、次のような JSON を絶対パスに保存します。ファイルは実行ユーザー所有、モード `0600` とします。以下の unit 名・ポート・必要メモリは構成例です。モデルファイルの大きさだけでメモリ必要量を決めず、使用する推論エンジンで確認してください。

```json
{
  "version": 1,
  "idle_seconds": 300,
  "session_process_names": ["dsh"],
  "models": [
    {
      "id": "model-a",
      "label": "Model A",
      "unit": "orrery-model-a.service",
      "upstream_port": 8003,
      "required_free_mib": 12000
    },
    {
      "id": "model-b",
      "label": "Model B",
      "unit": "orrery-model-b.service",
      "upstream_port": 8004,
      "required_free_mib": 16000
    }
  ]
}
```

既存の broker unit の `ExecStart` に `--lifecycle-config /absolute/path/models.json` を追加します。`--model` と `--upstream-port` は登録内の既定モデルに一致させ、broker の `--listen-port` は全モデルの upstream ポートと分けます。

```ini
[Service]
ExecStart=
ExecStart=/usr/bin/python3 -I /absolute/install/hooks/local_inference_broker.py --profile local-models --model model-a --listen-port 8005 --upstream-port 8003 --lifecycle-config /absolute/path/models.json
RuntimeDirectory=orrery-local-inference
RuntimeDirectoryMode=0700
```

Seppia 0.6.4 のキャッシュ使用量補正が必要な既存構成では `--seppia-compat 0.6.4` も維持します。エンジン更新時にはこの補正の適用可否を再確認してください。broker の認証用 profile と native harness の `credential_ref` は既存の対応を維持します。モデルの unit はオンデマンド起動用とし、別の自動起動処理で同時ロードさせないようにします。

設定変更後は `systemctl --user daemon-reload` と対象 broker unit の再起動を行い、Cockpit のパネルで登録と状態を確認します。broker を再起動すると発行済みの短期認証 ticket が無効になるため、推論セッションが使用中でないタイミングで更新します。

## API と制約

`GET /api/local-inference` が一覧・VRAM・処理状態を返し、`POST /api/local-inference/action` が固定の `load`、`unload`、`configure` 操作を受け付けます。リモート操作は既存の認証済み peer relay を通ります。詳細は [API リファレンス](api.md) を参照してください。

HTTP からサービス名・コマンド・接続先 URL を指定できません。Dashboard は private Unix socket を介して同一 UID の broker に接続します。推論 ticket と管理操作の権限は別の経路です。

現在のセッション検出は管理対象 dsh の `--profile orrery --patch .../native.patch.json` と、登録モデルを明示する dsh の引数を対象とします。未知の harness が次に推論する予定までは判定できません。管理対象の設定を読めないときは使用中として扱います。登録外サービスや複数 GPU の自動割当には対応していません。
