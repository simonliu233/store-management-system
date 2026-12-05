# 多門店部署與操作

## 中央和門店分開啟動

中央請先依 README 安裝 Python 與 PostgreSQL。新部署使用獨立資料庫。升級前在還原的獨立副本演練。Alembic 會建立多個資料庫角色，遷移帳戶需可建立角色和管理目標資料庫。API 用受權限限制的 `ft_api` 連線。

將 `config/central-env.example.json` 複製到受保護的 `.local/central-env.json`，填入實際值。以下命令在中央機的專案根目錄執行。

~~~powershell
$CentralPython = (Get-Item -LiteralPath '.local\central-venv\Scripts\python.exe').FullName
$CentralSettings = Join-Path (Get-Location).Path '.local\central-env.json'
([IO.File]::ReadAllText($CentralSettings) | ConvertFrom-Json).PSObject.Properties |
    ForEach-Object { [Environment]::SetEnvironmentVariable($_.Name, [string]$_.Value, 'Process') }
& $CentralPython -B -m alembic -c central/alembic.ini upgrade head
& $CentralPython -B -m alembic -c central/alembic.ini current
.\Start.ps1 -Mode MultiStore -Component Central -Port 8310 -Check
.\Start.ps1 -Mode MultiStore -Component Central -Port 8310 -NoBrowser
~~~

使用 HTTPS 反向代理提供中央服務，將允許的網站名稱設為 `FT_ALLOWED_HOSTS`，由可信的本機代理傳入 HTTPS scheme。中央後端只監聽 127.0.0.1。店端的 `central_url` 填寫中央對外的 HTTPS 網址。僅在 loopback 開發或示範使用 `FT_INSECURE_LOCAL=1`。

中央一般先有 `chains`、`regions` 及 `stores`。利用部署帳戶為每個門店裝置維護 `devices` 及 `device_credentials`。裝置 UUID、門店 UUID 須與資料庫一致，`key_hash` 以原始裝置金鑰的 SHA-256 十六進位表示，`can_count`、`can_member` 和 `can_pos` 按實際用途配置。從 `config/edge-device.example.json` 製作該店設定，將原始金鑰寫到設定內指定的檔案。金鑰使用 24 到 100 位 URL-safe 字元，可透過 Python `secrets.token_urlsafe(32)` 生成。金鑰檔只交給對應的門店裝置。

門店工作台只監聽本機。以下從該店的專案根目錄執行，啟動器也會啟動對應的背景補傳。

~~~powershell
$Device = (Get-Item -LiteralPath '.local\store-device.json').FullName
.\Start.ps1 -Mode MultiStore -Component Edge -DeviceConfig $Device -Port 5311 -Check
.\Start.ps1 -Mode MultiStore -Component Edge -DeviceConfig $Device -Port 5311
~~~

單獨執行工作台或補傳時，分別使用 `python -B -m edge.run --config <路徑> --port 5311` 和 `python -B -m edge.send_events --config <路徑>`。每台裝置對應一個資料目錄和一個補傳程序。運營裝置不應打開 `demo_frames`，它只適用於 loopback 示範。

## 員工職位和例行操作

在可使用 `FT_MIGRATION_URL` 的部署終端發一次性邀請，再把邀請碼交給指定員工到中央 `/register` 註冊。預設有效期是 24 小時。

~~~powershell
& $CentralPython -B -m scripts.invite_staff --role employee --store MK --member-service
& $CentralPython -B -m scripts.invite_staff --role store_manager --store MK --member-service
& $CentralPython -B -m scripts.invite_staff --role regional_manager --region HK
~~~

遇到重複門店或區域代碼時加 `--chain <連鎖 UUID>`。總部營運用 `--role headquarters --chain <連鎖 UUID>`。會員服務權限由發碼者依需要加入。職位在註冊後固定，職務調動可停用舊帳戶，再發新職位的邀請。

| 職位 | 可見及操作範圍 |
| --- | --- |
| 店員 | 本店當日，使用本店裝置打卡及提出付款、退款、退貨、人流修正，由店長審批 |
| 店長 | 本店歷史和報表，審批本店店員申請，自己的申請交區域經理 |
| 區域經理 | 所屬區域的各店報表及店長審批 |
| 總部營運 | 同連鎖一般營運報表，會員稽核仍須獲授權 |

取得同意後，員工可上傳或拍攝單人 JPG／PNG，預覽後登錄或換照。相片在門店處理。中央保存加密特徵與同意紀錄。跨店候選需憑會員碼確認，確認後可讀取同連鎖累計消費。本店付款及退款小票按門店角色查閱。店長核實會員身分後可重發會員碼。店長相片診斷使用 `FACE_APP_DIAGNOSTICS=1`，並需要單機模式使用的視覺依賴及模型。

「雙向人流」維持固定鏡位，以人體框底部中心確認越線。工作台保留校準、雙向計數、預覽及歷史。中央一時中斷時，已啟動且會話仍有效的攝影機計數可寫入 SQLite，復線後按原營業日補傳。工作台顯示心跳、待傳與隔離。覆蓋不足時，報表區別「未有資料」與已觀測的零人次。門店重設只重設本次計數。單機清除今日計數需操作本機介面確認。

## 結單及本機月報

各店當地時間 23:59 保存快照，翌日 00:05 另存全日版。月底 23:59 和次月 00:05 保存月結的兩個版本。可在報表查閱後入帳小票。完整版本可在中央服務恢復後補建。實物退貨件數由店方人工申報，退款另按審批入帳。

本機月報使用支援 OpenAI 相容 Chat Completions 的 Ollama 或 llama.cpp 服務。設定 `FT_LOCAL_AI_URL`、`FT_LOCAL_AI_MODEL` 及需要時的 `FT_LOCAL_AI_KEY`，再啟動中央。模型接收每家店的營運彙總。重試由背景工作依退避時間補跑。單機瀏覽器和門店的人臉模型與月報服務分開。

## 回歸及維護

- 中央以隔離 PostgreSQL 執行 `python -B -m pytest tests/e2e`。設定 `FT_TEST_DATABASE=1` 及同一測試叢集的遷移／API 連線、模板金鑰。測試自行建立和清理暫存資料庫。實際月報另設 `FT_TEST_LOCAL_AI=1`，並啟動本機模型。
- 門店以視覺環境執行 `python -B -m pytest edge/tests`。設定 `OPS_EDGE_VERIFY_DEMO` 為示範設定檔目錄的絕對路徑並啟動中央，可測兩店影片和跨午夜補傳。
- 單機以視覺環境執行 `python -B -m pytest standalone/tests`。Windows 的 OpenCV 回歸可指定 `--basetemp D:\StoreSystemDemo\pytest-vision`，使用新且專用的 ASCII 路徑。介面播放可直接開啟專案下的 `validation/synthetic-crossing.webm`。
- 瀏覽器回歸是 `tests/browser/verify_demo.cjs`。使用 Chrome 和 `playwright-core`，配置 `FT_CHROME_EXE`、`FT_PLAYWRIGHT_CORE`、`FT_BROWSER_FIXTURE` 及 `FT_BROWSER_LOCAL_PORT`。示範目錄可用 `FT_BROWSER_DEMO_DIR` 指定。設定格式見 `config/browser-fixture.example.json`。用一個會員服務未授權的店員邀請碼及兩張不同身分的獲授權測試照片。
- 用 `python -B -m scripts.evaluate_faces <manifest.csv> --thresholds 0.44 0.48 0.52` 查看錯收、漏認和認錯人比率。CSV 欄位為 `split,identity,image`，包含 `gallery`、`probe` 與未登錄身分 `Unknown`。影像路徑相對 CSV 位置。
- 事件契約可用 `python -B -m scripts.event_contract` 重新輸出。舊覆蓋事件省略 `revision` 時視同 1，既有回執仍按相同內容去重。
- 壓測用 `tests/load/ingest.jmx`。在隔離示範以 `FT_ENABLE_DEMO=1` 及私有遷移連線執行 `python -B -m scripts.load_fixture prepare <壓測目錄> --port <中央埠>`。用 Java 17／JMeter 5.6.3 執行測試計畫後，使用 `scripts.load_fixture check` 核對發送紀錄、中央回執及人流明細。計畫參數見下方。只用合成測試庫。

~~~powershell
$LoadDir = 'D:\StoreSystemDemo\load'
& (Join-Path $JMeterBin 'jmeter.bat') -n -t 'tests/load/ingest.jmx' `
    "-Jft_port=$CentralPort" "-Jft_duration=10" "-Jft_fixtures=$(Join-Path $LoadDir 'fixtures.json')" `
    -l (Join-Path $LoadDir 'results.jtl') -j (Join-Path $LoadDir 'jmeter.log')
& $CentralPython -B -m scripts.load_fixture check $LoadDir --port $CentralPort
~~~
