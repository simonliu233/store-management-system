# 店鋪管理系統功能對照

目標工作區起初為空。兩個來源以磁碟內容及雜湊比對，涵蓋未提交的功能。共有的 0001 至 0003 遷移及原 SQL 內容一致。MultiStore-Operations 提供中央和門店底座，Project-1 提供單機及較新的會員、報表與操作流程。

| 功能 | 目標程式 | 核對結果 |
| --- | --- | --- |
| 員工邀請、固定職位、區域、門店權限 | `central/app/registration.py`、`central/app/auth.py` | 保留員工註冊分支及入口。中央回歸含邀請期限、一次兌換與角色限制 |
| 合流遷移及舊事件 | `central/migrations`、`central/app/ingestion.py` | 4 項遷移回歸，包含全新安裝、兩條舊分支、無職位帳戶回滾。舊覆蓋事件視同 revision 1 |
| 建檔、會員碼、人臉及授權 | `central/app/members.py`、`edge/src/multistore/routes.py`、`edge/static/store.js` | 真實模型、上傳、權限、同意、失回應重試、換照、撤回、重發及跨店摘要已驗 |
| 收銀、退款、實物退貨和審批 | `central/app/changes.py`、`edge/src/multistore/pos_demo.py` | 以兩家工作台和中央 API 核對跨店付款及兩級審批。退貨、退款、逾時結帳及駁回更正均有驗收 |
| 結單、對帳、CSV、月報及稽核 | `central/app/closing*.py`、`central/app/reports.py` | 日／月快照、版本、對帳、補建及權限回歸通過。本機 Qwen 已實跑 |
| 雙向越線、校準、鏡頭、跨午夜補傳 | `vision/flow.py`、`edge/src/traffic_storage.py`、`edge/src/multistore/outbox.py` | 瀏覽器兩店各重放兩次。門店回歸涵蓋並行預覽、待傳、隔離及跨午夜 |
| 單機登入、照片、人臉、歷史和人流 | `standalone`、`vision` | 43 項單機回歸通過，瀏覽器兩次影片回放已驗 |
| 啟動及維護 | `Start.ps1`、`scripts`、`config` | 從目標冷啟動、停止、重啟和健康檢查完成。見詳細驗收紀錄 |

原有測試按中央、門店、單機保留。結果及資料搬移盤點見 [驗收紀錄](ACCEPTANCE.md)。
