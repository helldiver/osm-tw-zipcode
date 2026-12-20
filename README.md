# OSM 檔案轉換工具

## 用途

將 OpenStreetMap 匯出的 OSM 檔案（XML 格式）補齊／更新台灣 3+3 郵遞區號，或轉換為文字檔。

## 目錄結構

```text
.
├── README.md                              # 專案說明
├── AGENTS.md                              # AI Coding Agent 開發指引
├── requirements.txt                       # 專案選用相依套件（lxml）
├── .gitignore                             # 忽略大型樣本、輸入/輸出資料、.venv/ 與外部拉取的 zipcodetw/
├── samples/                               # 開發測試用樣本（已加入 .gitignore）
│   ├── kaohsiung-address.osm              # 資料來源範例（OSM XML，約 684 MB）
│   ├── kaohsiung-address-line.txt         # 輸出資料格式範例（約 79 MB）
│   └── kaohsiong-error-log.txt            # 查無 3+3 郵遞區號的 error log 格式範例
├── src/                                   # 待轉換的 OSM 原始資料目錄（底下檔案加入 .gitignore）
├── output/                                # 轉換後的輸出資料目錄（底下檔案加入 .gitignore）
├── utils/
│   └── update_osm_postcode.py      # OSM 郵遞區號轉換工具
└── zipcodetw/                             # 另外拉取的最新版本 zipcodetw 原始碼（已加入 .gitignore）
```

## 環境準備：拉取新版 `zipcodetw` 原始碼

本專案依賴支援 Python 3 與台灣最新 3+3 郵遞區號資料的 `zipcodetw` 新版原始碼（`OsmHackTW/zipcodetw` 的 `refactor/python3_modernize` 分支），請先在專案根目錄另外拉取並建立 SQLite 索引：

```bash
# 1. 在專案根目錄拉取最新版 zipcodetw 原始碼（SSH 或 HTTPS 擇一）
git clone -b refactor/python3_modernize https://github.com/OsmHackTW/zipcodetw.git zipcodetw
# 或使用 SSH：
# git clone -b refactor/python3_modernize git@github.com:OsmHackTW/zipcodetw.git zipcodetw

# 2. 建立 zipcodetw SQLite 索引（會產生 zipcodetw/zipcodetw/2606_01.db，約 2 秒）
cd zipcodetw && python3 -m zipcodetw.builder
cd ..
```

若後續要更新 `zipcodetw` 至最新版本，於 `zipcodetw/` 目錄執行：

```bash
cd zipcodetw
git pull
rm -f zipcodetw/2606_01.db
python3 -m zipcodetw.builder
```

## 環境準備：專案虛擬環境與選用套件 `lxml`

需求：Python >= 3.13。未安裝任何第三方套件即可使用內建 `xml.etree.ElementTree` 執行；若希望啟用 `lxml.etree` 進一步提升 XML 解析與序列化速度，建議建立專案專屬虛擬環境 `.venv/`（已加入 `.gitignore`，不影響全域環境）：

```bash
# 1. 建立專案虛擬環境
python3 -m venv .venv

# 2. 啟用虛擬環境並安裝選用相依套件（lxml）
source .venv/bin/activate
pip install -r requirements.txt
```

> 若不想先 `activate`，也可以直接用 `.venv/bin/python` 執行腳本（例如 `.venv/bin/python utils/update_osm_postcode.py`）。

## 使用方式

```bash
# 方式一（預設批次模式）：將待轉換的 .osm 檔放入 src/，直接執行即批次輸出至 output/<原檔名>-output.osm
.venv/bin/python utils/update_osm_postcode.py

# 方式二（單檔指定輸入）：轉換指定檔案並輸出至 output/<原檔名>-output<副檔名>
.venv/bin/python utils/update_osm_postcode.py samples/kaohsiung-address.osm

# 方式三（自訂輸入與輸出路徑）
.venv/bin/python utils/update_osm_postcode.py <input.osm> <output.osm>
```

> 若未建立 `.venv/`，直接將上方指令中的 `.venv/bin/python` 改為 `python3` 即可自動降級使用標準函式庫 `xml.etree.ElementTree`。

## `utils/update_osm_postcode.py` 重構重點

為解決大型 OSM 原始檔案（數百 MB 級別）解析時的記憶體、效能與 Unicode 編碼問題，已進行以下重構：

1. **串流解析與串流寫出（優先 `lxml.etree`，自動降級 `xml.etree.ElementTree`）**
   - 移除 `BeautifulSoup` 整檔載入 DOM 與 `soup.prettify()` 整檔組字串的作法，改以 `iterparse(..., events=("start", "end"))` 逐一處理 `<osm>` 下的直接子元素（`<bounds>`、`<node>`、`<way>`、`<relation>` 等）。
   - 每個元素寫出後立即呼叫 `elem.clear()` 並從父節點移除，使記憶體用量維持在常數級（數 MB）。
   - 因不再建立龐大的循環參照 DOM，已移除原本結束程序用的 `os._exit(0)` workaround。
2. **加速 `zipcodetw` 查詢（2 倍以上提速）**
   - 改用 `Directory(..., keep_alive=True)` 共用單一 SQLite 連線（於 `finally` 正常關閉，批次轉換多檔時亦共用），避免每筆地址重複開關資料庫連線。
   - 搭配 `lru_cache(maxsize=65536)` 快取重複地址查詢結果。
   - 優先載入專案根目錄下的 `zipcodetw/` 原始碼，若不存在再改找全域已安裝套件；兩者皆無（或尚未建立 SQLite 索引）時顯示錯誤訊息並引導至 `README.md`。
3. **對應目錄結構（`src/` → `output/`）與查無 3+3 紀錄**
   - 無參數執行時自動掃描 `src/*.osm` 並輸出至 `output/<原檔名>-output.osm`；指定單一輸入檔時亦預設輸出至 `output/`。
   - 僅在查得完整 6 碼（3+3）郵遞區號時更新 `addr:full` 與 `addr:postcode`；若查無完整 3+3（僅有 1–5 碼前綴或查無結果），則將去重後的 `<postcode><address>` 寫入 `output/<原檔名>-error-log.txt`（格式比照 `samples/kaohsiong-error-log.txt`）。
4. **Unicode 與 UTF-8 安全處理**
   - 全程以二進位模式（`rb` / `wb`）讀寫，並固定使用 `ET.tostring(elem, encoding="utf-8")` 直接輸出原生 UTF-8 位元組與 `<?xml version='1.0' encoding='UTF-8'?>` 宣告，避免中文與擴充漢字（如 CJK Extension B 罕見字）被轉義為 `&#...;` 數字實體，亦不受作業系統預設編碼影響。
   - 正確相容含 UTF-8 BOM 的輸入檔，並固定輸出 LF（`\n`）換行符與重新設定終端 UTF-8 輸出，避免非 UTF-8 語系環境發生編碼錯誤。

## 驗證結果

使用 `samples/kaohsiung-address.osm` 擷取的 10,000 筆 `<node>` 樣本（搭配 `zipcodetw/zipcodetw/2606_01.db`，於標準函式庫 `xml.etree.ElementTree` 引擎下）實測：

- **效能與記憶體**：處理 10,000 筆節點耗時約 **1.02–1.07 秒**（約 9,500–10,000 nodes/s），峰值記憶體用量約 **3 MB**。
- **冪等性**：對輸出檔案重複執行第二次轉換，結果與第一次完全一致（`diff` 無差異），不會疊加郵遞區號或產生重複的 `addr:postcode` 標籤。
- **目錄批次與單檔模式**：驗證 `src/` 無參數批次轉換至 `output/`、單檔指定轉換至 `output/`，以及自訂輸出路徑皆正常運作。
- **Unicode 與 XML 合法性**：驗證繁體中文、CJK Extension B 擴充漢字（如 `𥕢`、`𨰻`）、全形空白、含 UTF-8 BOM 輸入檔、自閉合 `<node/>`、無 `addr:full` 節點、既有 `addr:postcode` 更新、`<way>` 保留及 XML 特殊字元（`&`、`<`、`>`、`"`）跳脫皆以原生 UTF-8 輸出且無 `&#...;` 轉義問題。
