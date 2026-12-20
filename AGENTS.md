# AGENTS.md

本文件提供給 AI Coding Agent 在此工作區開發與維護時的指引。

## 專案簡介

本專案為 **OSM 檔案轉換工具**，目標是將 OpenStreetMap 匯出的 OSM 檔案（XML 格式）補齊／更新台灣 3+3 郵遞區號或轉換為文字檔，並整合台灣 3+3 郵遞區號查詢函式庫 `zipcodetw` 進行地址處理。

## 專案架構

```text
.
├── README.md                              # 專案說明與 zipcodetw 拉取流程
├── requirements.txt                       # 專案選用相依套件（lxml）
├── .gitignore                             # 忽略 samples/、src/*、output/*、.venv/、zipcodetw/
├── samples/                               # 開發測試用樣本（已加入 .gitignore）
│   ├── kaohsiung-address.osm              # 資料來源範例（OSM XML，約 684 MB）
│   └── kaohsiung-address-line.txt         # 輸出文字格式範例（約 79 MB）
├── src/                                   # 待轉換的 OSM 原始資料目錄（底下檔案已加入 .gitignore）
├── output/                                # 轉換後的輸出資料目錄（底下檔案已加入 .gitignore）
├── utils/
│   └── update_osm_postcode.py      # 目前的 OSM 處理腳本
└── zipcodetw/                             # 獨立 Git 儲存庫：另外拉取的最新版 zipcodetw 原始碼（已加入 .gitignore）
    ├── AGENTS.md                          # zipcodetw 專屬 Agent 指引
    ├── zipcodetw/                         # 核心套件原始碼與中華郵政 CSV 資料
    └── test.py                            # 單元測試
```

### 各模組說明

- **`samples/`**（已加入 `.gitignore`）
  - `kaohsiung-address.osm`：由 `osmium/1.19.1` 匯出的 OSM 0.6 XML，包含大量帶有 `addr:full`、`addr:city`、`addr:district`、`addr:hamlet`、`addr:street`、`addr:housenumber`、`addr:postcode` 等標籤的 `<node>` 元素。
  - `kaohsiung-address-line.txt`：目標單行文字格式範例。每行以 Tab（`\t`）分隔，格式為 `<元素前綴><id>\t<地址>`，例如：
    ```text
    n1936215020	高雄市小港區泰山里1鄰飛機路6號
    ```
    其中 `n` 代表 OSM `<node>`。
- **`src/` 與 `output/`**（保留 `.gitkeep`，其餘檔案皆加入 `.gitignore`）
  - `src/`：放置待轉換的 OSM 原始檔（`*.osm`）。
  - `output/`：放置轉換完成的輸出檔案（預設檔名為 `<原檔名>-output<副檔名>`）。
- **`utils/update_osm_postcode.py`**
  - 支援三種執行模式：無參數時批次轉換 `src/*.osm` 至 `output/`；給 1 個參數時轉換指定檔案至 `output/`；給 2 個參數時輸出至指定路徑。
  - 採用串流解析（優先使用 `lxml.etree.iterparse`，未安裝 `lxml` 時自動降級至標準函式庫 `xml.etree.ElementTree.iterparse`），全程以 binary UTF-8 讀寫並即時釋放已處理元素，將記憶體維持在常數級（數 MB），同時避免非 ASCII 中文字與擴充漢字被轉義為 `&#...;` 數字實體。
  - 透過 `Directory(..., keep_alive=True)` 共用單一 SQLite 連線並搭配 `lru_cache`，加速大量地址查詢；優先載入專案內的 `zipcodetw/` 原始碼，不存在時才改找全域套件，兩者皆無或缺少索引檔時輸出錯誤訊息並引導至 `README.md`。
- **`zipcodetw/`**（已加入 `.gitignore`，需另外 `git clone -b refactor/python3_modernize` 拉取）
  - 為獨立的 Git 儲存庫（`OsmHackTW/zipcodetw`），提供 `zipcodetw.find(addr_str)` API（Python >= 3.13，無執行期相依套件）。
  - 修改、建置或測試 `zipcodetw/` 時，請務必先閱讀 [zipcodetw/AGENTS.md](zipcodetw/AGENTS.md)。

## 常用指令

```bash
# 1. 拉取最新版 zipcodetw 原始碼（尚未拉取時）
git clone -b refactor/python3_modernize https://github.com/OsmHackTW/zipcodetw.git zipcodetw

# 2. 建立 zipcodetw SQLite 索引（從原始碼呼叫 zipcodetw.find 前必須先執行，會產生 zipcodetw/zipcodetw/2606_01.db）
cd zipcodetw && python3 -m zipcodetw.builder

# 3. 執行 zipcodetw 測試
cd zipcodetw && python3 -m pytest test.py

# 4. 建立專案虛擬環境並安裝選用套件 lxml（不影響全域環境）
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

# 5. 執行轉換腳本（使用 .venv/bin/python 啟用 lxml.etree；未建置 .venv 時改用 python3 自動降級至 ElementTree）
.venv/bin/python utils/update_osm_postcode.py
.venv/bin/python utils/update_osm_postcode.py <input.osm> [output.osm]
```

## 開發注意事項

1. **大型資料檔處理**：`samples/kaohsiung-address.osm`（~684 MB）與 `samples/kaohsiung-address-line.txt`（~79 MB）體積龐大。
   - 檢視內容時請使用 `head`、`tail` 或抽樣指令，避免整檔讀取。
   - 撰寫或重構 OSM 轉檔工具時，應優先採用串流解析（如 `lxml.etree.iterparse` 或 `xml.etree.ElementTree.iterparse` 並即時 `clear()` 已處理元素），避免將數百 MB XML 完整載入記憶體。
   - 測試新工具時，建議先從 `samples/kaohsiung-address.osm` 擷取小型樣本檔驗證，再跑全量資料。
2. **Unicode 與 UTF-8 編碼**：
   - 讀寫 OSM XML 時一律使用 UTF-8（建議 binary 模式搭配 `encoding="utf-8"` 序列化），避免 `lxml`／`ElementTree` 預設 ASCII 輸出將中文字或 CJK Extension B 擴充漢字轉義為 `&#...;` 數字實體，或受系統預設語系影響。
3. **台灣地址與郵遞區號查詢規則**：
   - 呼叫 `zipcodetw.find()` 前應移除地址開頭既有的郵遞區號（避免重複執行時疊加），但**不可刪除「里／村」**（影響郵遞區號判定）；「鄰」會由 `zipcodetw` 自行忽略。
   - 確認使用的是本地最新版 `zipcodetw/`，且 `zipcodetw/zipcodetw/2606_01.db` 已建置。
4. **版本控制邊界**：
   - `samples/`、`src/*`、`output/*` 與 `zipcodetw/` 皆已列於 `.gitignore`；除非任務明確要求，否則不要隨意更動 `zipcodetw/` 內的原始碼或資料檔。
