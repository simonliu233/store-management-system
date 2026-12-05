# 資料備份、還原與切換

先從已停止寫入的來源製作備份，再把備份還原到本次專用的空目錄或 PostgreSQL 資料庫。完成同意紀錄、角色和待傳事件的核對，再以指定時機正式切換。

## 單機及門店 SQLite

原 Project-1 單機把帳戶放於 `instance/login_database.db`，照片放於 `data/photo`，辨識、人流及計數線放於 `data/local`，部分舊安裝另有 `data/achieve`。新單機預設在 `.local/standalone`，可用 `FACE_APP_DATA_DIR` 指向還原位置，`FACE_APP_LOGIN_DB`、`FACE_APP_PHOTO_DIR` 及 `FACE_APP_ARCHIVE_DIR` 可分開配置。門店的 SQLite、校準及會話金鑰位於裝置設定的 `data_dir`。

在目標根目錄執行下列命令，將指定的備份和還原路徑代入。工具從已停寫的目錄讀取，備份與還原目的地必須是新目錄。

~~~powershell
& $VisionPython -B -m scripts.local_backup backup --layout legacy-local `
    --source 'D:\OldSnapshot\Python Page' --destination 'D:\StoreBackups\local-20261205'
& $VisionPython -B -m scripts.local_backup restore `
    --source 'D:\StoreBackups\local-20261205' --destination 'D:\StoreRestore\local-lab'
& $VisionPython -B -m scripts.legacy_dry_run 'D:\StoreRestore\local-lab\login_database.db'
& $VisionPython -B -m scripts.legacy_dry_run 'D:\StoreRestore\local-lab\analytics.db'
$env:FACE_APP_DATA_DIR = 'D:\StoreRestore\local-lab'
.\Start.ps1 -Mode Local -Port 5050
~~~

新單機用 `--layout local`。門店用 `--layout edge` 並從裝置的資料目錄備份。另行保存門店配置和裝置金鑰，還原後調整配置的 `data_dir` 指向新位置。保留同一裝置和門店 UUID，待傳事件和回執都以其識別和去重。每台裝置只運行一套補傳。校準的座標軸、位置、有效範圍、進出方向和版本需一併核對。

SQLite 備份工具會在隔離暫存副本處理日誌和資料庫，再產生 SHA-256 清單。還原會檢查雜湊後建立新目錄。唯讀盤點工具列出筆數和佇列狀態。缺少帳戶識別的舊辨識紀錄仍保存在 SQLite，介面只呈現可識別帳戶的紀錄。請在切換前核對兩個本機帳戶的照片及辨識歷史可見範圍。

## PostgreSQL 備份和升級

保存中央備份和對應模板金鑰。下面在同一個隔離叢集內，把自訂格式備份還原到空的驗收資料庫。以實際 PostgreSQL 目錄、埠及資料庫名稱取代範例，並為遷移帳戶提供資料庫密碼。Windows 原生 PostgreSQL 的工具及備份用 ASCII 路徑。

~~~powershell
$PgBin = 'D:\StoreSystemDemo\postgres\bin'
$PgPort = 55481
$Dump = 'D:\StoreBackups\central-before-upgrade.dump'
& (Join-Path $PgBin 'pg_dump.exe') -h 127.0.0.1 -p $PgPort -U ft_owner `
    --format=custom --file $Dump --dbname source_copy
& (Join-Path $PgBin 'createdb.exe') -h 127.0.0.1 -p $PgPort -U ft_owner restored_copy
& (Join-Path $PgBin 'pg_restore.exe') -h 127.0.0.1 -p $PgPort -U ft_owner `
    --exit-on-error --single-transaction --dbname restored_copy $Dump
~~~

異機搬移如需沿用舊結單的小票快照，使用 PostgreSQL 17 的叢集實體備份和還原，以保留交易識別碼。例如在受保護的新路徑以 `pg_basebackup -h <來源> -p <埠> -U <備份帳戶> -D <新目錄> -X stream --checkpoint=fast` 備份，再以不同埠啟動該副本。跨新叢集使用邏輯還原時，兩邊的交易識別碼可能重疊，切換前須針對既有結單制定對帳基準。只有 0005 起建立的結單含完整快照。

把 `FT_MIGRATION_URL` 指向還原副本，用 `python -B -m alembic -c central/alembic.ini current` 核對原版本，再執行 `upgrade head`。目標版本是 `0007_store_system`，會補上舊庫缺的一條分支。若遇到舊帳戶無職位，在副本中用下列查詢列出待釐清的身分。按已確認的職位和作用範圍補齊指派後再升級。

~~~sql
SELECT s.id, s.chain_id, s.active
FROM staff AS s
LEFT JOIN staff_store_roles AS r ON r.staff_id = s.id
WHERE r.staff_id IS NULL;
~~~

覆核會員、加密模板、回執、退款／退貨、小票和報表筆數。對照新職位及權限，確認 `ft_api` 可登入並讀取受限制的範圍。舊覆蓋事件缺少 `revision` 時按版本 1 比對和去重。

## 兩套中央都有需保留的歷史時

在兩個還原副本執行唯讀對照。分別把唯讀用的連線放到 `FT_CUTOVER_LEFT_URL` 與 `FT_CUTOVER_RIGHT_URL`。如可取得正確模板金鑰，從 `config/template-keys.example.json` 建立各自的受保護配置。輸出保存到私有本機目錄。

~~~powershell
& $CentralPython -B -m scripts.audit_central `
    --left-keys 'D:\StoreBackups\left-keys.json' --right-keys 'D:\StoreBackups\right-keys.json' |
    Set-Content -LiteralPath 'D:\StoreBackups\central-comparison.json' -Encoding utf8
~~~

先核對連鎖和門店 UUID 及代碼，再逐店確認會員編號、小票、退款、退貨單和裝置事件的重疊識別及內容差異。工具列出重疊和衝突的識別碼。跨庫合併前須定出權威來源、目標識別及衝突處理。人臉模板解密須符合原連鎖、會員、同意修訂、模型及金鑰版本。兩庫如使用同名金鑰版本和不同金鑰，或需變更識別，須另定受控重新加密或補登方案。

正式切換依使用者指定的來源及時機進行。停止舊系統寫入和補傳，取得最後一致備份，在隔離副本演練並驗證。現場確認後更換中央和裝置配置，再啟動新系統。遇到回退條件時停止新寫入，使用切換前備份和原配置，並先釐清切換後新入帳的資料。
