### macOS で Chrome が無いとき、Temporary ブラウザが Brave で隔離起動するように

macOS に Google Chrome が無く Brave Browser がある場合、Browser の Temporary を `--isolated --executablePath <Brave>` で起動し、表示を「Temporary Brave」にします。個人プロファイル・cookie・資格情報には触れません（`--autoConnect` / `--userDataDir` / `--browserUrl` は使いません）。Chrome があるときの挙動は変わらず、My Browser の選択（Brave を含む）も従来どおり明示的な選択だけです。New agent の catalog は、フォールバック時だけ `browser.temporary_browser_name: "Brave"` を返します（API 世代は上げません）。
