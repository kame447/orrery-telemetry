# 共有ファイルの排他制御・保存確認（#1069 の試作）

対象はローカルの合成ファイルのみ。Google Drive・研究データ・実際の
エージェント・共有フォルダには接続しない。

## 責務

- 外部サービスの試作: Coordinator が fileId 相当の安定した object ID に
  編集権を保持する。別名は同じ ID へ解決する。MockStore は別の SQLite に
  正本と版、保存の operation receipt を持つ。
- Orrery との将来の境界: resource://共有先名/相対名 を hook が渡す。
  Project ID は要求しない。パス変換と実機 Mail の受け渡しはまだない。
- 保存: 取得時の版を CAS で比較し、同一 operation ID の再試行を許す。
  保存結果が失われても編集権を保持し、正本の版と内容の SHA-256 と
  receipt が一致したと確認した後にのみ次の編集者へ引き渡す。
- 時間切れだけで編集権を移さない。結果不明や外部変更は明示的な解決が
  必要。今回の試作は同一ユーザーの信頼されたローカルコード専用であり、
  認証済みネットワークサービスではない。

## 再現

    cd experiments/shared_workspace
    # リポジトリのルートで実行
    PYTHONPATH=. python -m pytest -q tests/test_shared_workspace_*.py
    python experiments/shared_workspace/benchmark.py

14件の試験は、同時取得・別名・応答喪失・再起動と再試行・未確認保存・
旧ticket・外部変更・曖昧な名前を検証する。

20回のローカル模擬実験では、同じ初期版からの2編集をCASだけで保存すると
20/20で片方が競合として拒否された。編集権を直列化した場合は競合0/20、
後続編集者の版と内容の一致20/20。先行編集時間50msと後続の再試行間隔5msは
実験で与えた条件で、待ち時間中央値201.854ms、最大244.548ms、
先行保存・確認の中央値5.667msをMac上で観測した（result.json）。
SQLite の待機やOSのスケジューリングも含む。ネットワークやDriveの性能、
実際のMac/Linux間の遅延ではない。

## 未実装

Google Drive の実fileId解決、重複名・改名・ショートカットの処理、OAuth、
クラウド側での版比較・保存確証、hook、Mail、異なるマシン間通信。
Driveの同期済みフォルダを観察しただけで保存完了とはみなさない。
実データを動かす前に隔離したテストフォルダで検証が必要。

## 2台の実機を使った模擬ストレージ試験

2026-12-14、Mac側から既存SSH接続を利用し、Linux（lab4090）の
プライベートな一時ディレクトリへ試験用の2ファイルとSQLiteを配置した。
新しい待受サーバーや鍵は作っていない。Mac側プロセスが編集権を保持した
状態でLinux側の別プロセスが同じobjectの別名から取得を試み、拒否を
観測した後にMac側が保存し、Linux側が保存確認後の版を取得して続けて
保存する。実データ、GPU、Drive APIには触れない。

8/8回で編集権の占有を観測し、8/8回で版2と内容の一致・最終版3の
内容一致を確認した。Linux側後続編集者の待ち時間中央値859.946ms、
Mac側保存往復中央値820.299ms（既存SSH接続確立・起動時間を含む）。
生データはcross_machine_result.json。これは実マシン間の合成ファイル
試験であり、Google Driveの通信・反映時間は含まない。

再現は、新しいモード0700の /tmp/orrery-shared-fixture-XXXXXXXX を
検証先に作成して coordinator.py と cross_machine.py のみをコピーし、
Mac側から cross_machine.py run --host <既存SSH別名> --root <検証先一時ディレクトリ>
--trials 8 を実行する。新規の試行用DBだけを作成し、既存の試行番号は
再利用しない。期限切れだけで引き渡さず、試験プロセスは時間制限付き。

## Google Drive 向けの読み取り契約（未接続）

drive_catalog.py は Drive v3 のメタデータを返すクライアントを注入する
実験用の読み取り専用アダプターである。共有先名とフォルダIDを明示的に
対応させ、同名の候補を全ページで照合し、末端のショートカットは共有
ルートの内側にある実ファイルIDへ解決する。曖昧な親、検索の打ち切り、
循環、共有ルート外、Googleネイティブファイル等は拒否する。

内容確認では version（連番とは仮定しない）、headRevisionId、
size、sha256Checksum を要求し、最大5MiBの模擬ファイルを対象に
取得したbytesと一致すること、取得前後のパス・ID・版が同じであることを
確かめる。欠けた情報や変更中の観測は採用しない。Driveのversionと
MockStoreの整数版（+1）は別物であり、まだCoordinatorへの書込み
接続はしていない。

公式資料:
- https://developers.google.com/workspace/drive/api/reference/rest/v3/files
- https://developers.google.com/workspace/drive/api/reference/rest/v3/files/update
- https://developers.google.com/workspace/drive/api/guides/manage-uploads

既存のDriveファイルに対する原子的な期待版付き更新を確認できていない。
メタデータの事前・事後比較だけでは、管理サービスを経由しない同時更新を
安全に防止できないため、実Driveへの書込みは実装・実行しない。
実APIクライアント、認証、書込み方式、Drive上の試験専用ファイルでの
検証は次段階である。新規26ケースを含め共有編集関連40件が成功した。

## 公式 Drive MCP の条件付き保存契約（未接続）

Google の公式 MCP リファレンスでは、通常ファイルの upload_file_revision に
取得済みの不透明な etag を渡すと、変更済みの場合は FAILED_PRECONDITION と
なる条件付き更新が定義されている。この機能は実際の接続先の tool schema と
OAuth による利用可否を確認してから使う（現行 REST connector の無条件更新では
代用しない）。drive_conditional.py にこの契約のアダプターと編集権を実装した。

- 既存の read-only Catalog が確認した共有範囲と fileId に対してだけ、MCP の
  get_file_metadata → download_file_content → metadata 再照合を行う。
- エディター取得時の etag を加工せずに保存条件として必ず送る。書込み前に
  対象・編集権・操作ID・内容ハッシュを永続化する。
- 保存応答を失った場合は再送・解除をしない。受領済み revision ID と fileEtag を
  保存できた場合だけ、同じ操作IDで読取り確認を再試行できる。
- 現行版の etag、返却された revision の内容、最新内容、再取得メタデータを
  確認してから編集権を解放する。外部変更や不明な結果は解決が必要。
- 原本の自動削除、認証情報の取扱い、外部HTTPの公開、実Driveへの更新は
  この試作に含まれない。両アダプターには同一の認可済みアカウントを用いること。

既存のREST向け読み取り契約および模擬ストレージと並行して利用する
独立した試作であり、旧SQLiteの整数版を移行・上書きしない。

公式資料（2026-12-14 確認、利用可否・schema は接続時に再確認）:
- https://developers.google.com/workspace/drive/api/reference/mcp/tools_list/upload_file_revision
- https://developers.google.com/workspace/drive/api/reference/mcp/tools_list/get_file_metadata
- https://developers.google.com/workspace/drive/api/reference/mcp/tools_list/download_file_content
- https://developers.google.com/workspace/drive/api/guides/configure-mcp-server

現在接続されている別形式のDrive connectorの update_file は etag を受け付けない。
OAuth/利用可能な公式MCPの確認と隔離試験ファイルを用いた実API検証が残っている。

### 追加検証: ファイル単位の排他と通信待ち

Drive MCP の最新版のメタデータ契約（File.capabilities.canEdit、File.readOnly、
File.etag）に従い、書き込み可能であることが明示されないファイルを拒否する。
条件付き保存と revisionId 指定のダウンロードも最新版の公開スキーマで再確認した。
古いスキーマの接続先が必要なフィールドを提供しない場合は未対応として拒否する。

編集権DBの書き込みトランザクション内ではDriveへ問い合わせない。取得時は
ファイル単位の完了済み受領証の世代を前後で確認し、通信中に別編集者へ
引き渡されていた場合は取得を拒否して再取得を求める。保存時も通信前後に
正確な編集権を照合し、送信意図を永続化してから条件付き更新を一度だけ行う。

遅い読取りの間に別ファイルの編集権を取得できること、取得中の引き渡しが
古い版を採用しないこと、保存事前確認中の編集権解除・別ファイルの取得を
妨げないことの3ケースは変更前に再現（3 failed）、変更後に成功した。
同一操作IDの並行保存でもアップロードは1回のみ。追加9件、関連合計64件成功。
実Drive、実OAuth、実ネットワーク遅延は未検証。

### 公式MCP単一クライアントでのパス解決と保存

drive_mcp_catalog.py は最新の search_files / get_file_metadata の
title、parentId、shortcutDetails.targetFileId を利用し、同じ認可済み
クライアントから条件付き保存を行う。明示rootに対して完全なタイトルと
直接の親を照合し、すべてのページを読み、同一IDの同一結果だけを重複除外し、
異なるIDの同名候補、移動・改名、曖昧なショートカット、共有root外の対象を拒否する。

公式MCPの検索結果にはREST files.listの incompleteSearch に相当する
完全性の保証フィールドがない。そのため今回は編集可能なresource URIと
fileIdの対応を利用者が明示している場合に限る。検索結果が不完全でも
別の同名ファイルに誤って書き込まないための制約であり、検索が原子的・完全に
なるわけではない。パスと親の再照合も行う。実際のファイル版競合はetagで防ぐ。

通常の利用は experiments.shared_workspace.drive_mcp_catalog の
open_editor(database, call, roots, pins)。callは正規の認可を
得た一つの公式MCPクライアントとする。OAuthやリモート呼出しの実装・
認可された試験ファイルの実API接続はこの変更に含まない。
最新公式資料: https://developers.google.com/workspace/drive/api/reference/mcp/tools_list/search_files
新規21ケース、共有編集全体85件成功（模擬API）。

### CI での回帰試験

試験85ケースを通常の tests/test_shared_workspace_*.py に移し、既存の
macOS 全体試験の収集対象に含めた。実験用 pytest 呼出しだけでは合格としない。
既存のOS別テスト計画や必須ジョブは変更せず、CIの収集・分割にも従う。
2026-12-14 の追加検証: Mac の通常 pytest 経路で85件、Linux (Python 3.12.16)
のネットワーク・PID・一時HOMEを隔離した読み取り専用コード環境でも85件成功。
Linux側は実験の4テストファイルと5ソースの同一性を SHA-256 で照合し、
実Drive・認証・GPUに接続しない単体試験。正式Linux移管や全CI成功を意味しない。

### 現在の版で確認する個人Drive試験

個人用のテストファイル1件で、Macが編集中のlab4090からの取得拒否、
条件付き保存、保存後のロック解除、lab4090での新版取得までを確認した。
最後の読み戻しでは書き込みを再送していない。通常のファイル・共有Driveは未対象。

個人Driveの通常ファイルは旧版のダウンロードが常に可能とは限らない。
試験用の `open_editor(..., read_private_head=...)` は、同一アカウント・既存の
`drive.file` 認可で対象IDのDrive RESTメタデータのみを読むコールバックを
明示した場合に限り、現在の版ID、ETag、本文のハッシュが受領証と一致する
ことを確認する。個人所有かつ非共有でなければ拒否し、一致しない場合は
ロックを解放せず保存も再送しない。指定なしの従来の確認経路は変更しない。
この試験用入口には、認証の設定・起動、本体の編集フックへの接続は含まない。
