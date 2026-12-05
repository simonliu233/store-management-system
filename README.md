# 店鋪管理系統

這是一套可從 Windows 工作區啟動的店鋪管理系統。單機可管理本機帳戶、照片、姓名辨識和雙向人流。多門店模式使用 PostgreSQL 中央後台、門店工作台與各店的 SQLite 補傳佇列。兩種模式共用人臉擷取、越線判定和 YOLOv8／ByteTrack 設定。

## 在此工作區啟動

在 PowerShell 從專案根目錄執行所需模式。若同時使用兩種模式，請各開一個視窗。服務監聽 loopback，視窗會列出啟動網址。

~~~powershell
Set-Location -LiteralPath 'D:\Github Helper\店鋪管理系統'
.\Start.ps1 -Mode Local
.\Start.ps1 -Mode MultiStore
~~~

本機示範已配置以下位置。單機首次使用時可自行註冊一個本機帳戶。旺角和沙田請用各自的中央帳戶登入，示範密碼存在受保護的 `.local\demo\accounts.json`。

| 入口 | 網址 |
| --- | --- |
| 單機 | [127.0.0.1:5000](http://127.0.0.1:5000/) |
| 中央後台 | [127.0.0.1:18320/dashboard](http://127.0.0.1:18320/dashboard) |
| 中央員工註冊 | [127.0.0.1:18320/register](http://127.0.0.1:18320/register) |
| 旺角工作台 | [127.0.0.1:15321/store/](http://127.0.0.1:15321/store/) |
| 沙田工作台 | [127.0.0.1:15322/store/](http://127.0.0.1:15322/store/) |

單機可加 `-Port 5050`。雙店使用示範設定檔的埠。可按 Ctrl+C，或在另一個 PowerShell 以同樣的模式、設定檔及埠加上 `-Stop`。腳本會一併停止它管理的門店補傳程序和示範 PostgreSQL。

~~~powershell
.\Start.ps1 -Mode Local -Stop
.\Start.ps1 -Mode MultiStore -Stop
~~~

## 在另一台 Windows 電腦安裝

中央使用 Python 3.11 以上及 PostgreSQL 17，已用 Python 3.14 驗收。門店和單機共用 Python 3.10 x64 視覺環境。視覺虛擬環境請用不含中文等非 ASCII 字元的絕對路徑，以便 Windows dlib 讀取其套件模型。原生 PostgreSQL 的執行檔及資料目錄也使用 ASCII 路徑。專案根目錄、應用程式資料及供瀏覽器播放的影片可用中文及空格路徑。若 pip 必須編譯 dlib，先備妥 CMake 及 MSVC C++ 工具鏈。

以新工作區為例，先把 Python 執行檔路徑換成實際安裝位置。把 `config\runtimes.example.json` 複製為 `.local\runtimes.json` 並填入 Python 執行檔絕對路徑，或用 `-VisionPython` 和 `-CentralPython` 傳入。

~~~powershell
$ProjectRoot = (Get-Item -LiteralPath '.').FullName
$PrivateData = Join-Path $ProjectRoot '.local'
[void][IO.Directory]::CreateDirectory($PrivateData)
$Sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
& icacls.exe $PrivateData /inheritance:r /grant:r "*${Sid}:(OI)(CI)F" '*S-1-5-18:(OI)(CI)F'
$CentralEnv = Join-Path $PrivateData 'central-venv'
$VisionEnv = 'D:\StoreSystemRuntime\vision-venv'
$Python310 = 'C:\Path\To\Python310\python.exe'
py -3.14 -m venv $CentralEnv
& $Python310 -m venv $VisionEnv
$CentralPython = Join-Path $CentralEnv 'Scripts\python.exe'
$VisionPython = Join-Path $VisionEnv 'Scripts\python.exe'
& $CentralPython -m pip install './central[test]'
& $VisionPython -m pip install -r (Join-Path $ProjectRoot 'standalone\requirements-dev.txt')
& $CentralPython -m pip check
& $VisionPython -m pip check
~~~

只部署門店且未開啟店長診斷時，可安裝 `edge\requirements.txt`。門店的診斷和單機的年齡、性別及表情估計使用完整的視覺依賴。安裝後把本次交付的模型檔配置到 `.local\models`，或把 `FT_MODEL_DIR` 指向另行保管的目錄。檔名及用途見 [模型清單](vision/MODELS.md)。`Start.ps1 -Mode Local -Check` 檢查本機匯入和模型檔。

準備一個空的 PostgreSQL 目錄。初始化會產生新金鑰、測試帳戶、門店憑證和資料庫，只用於雙店示範。

~~~powershell
.\Start.ps1 -Mode MultiStore -InitializeDemo -NoBrowser `
    -PostgresBin 'C:\Program Files\PostgreSQL\17\bin' `
    -PostgresData 'D:\StoreSystemDemo\postgres-data'
.\Start.ps1 -Mode MultiStore -Check
.\Start.ps1 -Mode MultiStore
~~~

新示範的中央、旺角、沙田和 PostgreSQL 預設埠依序是 8310、5311、5312、55481。如有占用，初始化時指定 `-CentralPort`、`-MongKokPort`、`-ShaTinPort`、`-PostgresPort`。另一套示範須用不同的 `-Profile`、資料目錄及埠。設定檔目錄也保存裝置設定和示範帳戶。

正式中央和門店可分開部署。中央使用獨立 PostgreSQL 及既有連鎖／門店資料，門店使用自身的配置和裝置憑證。請按[多門店部署與操作](docs/MULTISTORE.md)配置，並按[資料備份、還原與切換](docs/DATA-MIGRATION.md)演練。日常維護入口和測試命令也在部署文件內。

## 專案目錄

| 目錄 | 用途 |
| --- | --- |
| `central` | FastAPI 中央後台、權限、註冊、報表和 PostgreSQL 遷移 |
| `edge` | 門店工作台、SQLite、雙向計數、會員服務和補傳 |
| `standalone` | 本機帳戶、照片、辨識及歷史紀錄 |
| `vision` | 共用攝影機和逐幀播放、模型設定、越線與人臉擷取 |
| `contracts`、`tests`、`scripts` | 事件契約、回歸及維護工具 |
| `validation` | 合成影片、[功能對照](validation/INTEGRATION.md)和[本次驗收紀錄](validation/ACCEPTANCE.md) |

實際照片、資料庫、模板金鑰、裝置憑證和日誌存放於受限制的本機資料目錄。將 `.local` 或另行配置的營運資料視為受保護的備份資料。
