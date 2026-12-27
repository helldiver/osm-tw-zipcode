# OSM 檔案轉換工具

## 用途

將 OpenStreetMap 匯出的 OSM 檔案（XML 格式）補齊／更新台灣 3+3 郵遞區號，或轉換為文字檔。

## 目錄結構

```text
.
├── README.md                              # 專案說明
├── AGENTS.md                              # AI Coding Agent 開發指引
├── CHANGELOG.md                           # 各版本更新日誌
├── pyproject.toml                         # 專案中繼資料（版本號讀取自腳本的 __version__）
├── requirements.txt                       # 專案選用相依套件（lxml）
├── .gitignore                             # 忽略大型樣本、輸入/輸出資料、.venv/ 與外部拉取的 zipcodetw/
├── benchmarks/                            # 效能測試報告紀錄（格式：YYYYmmdd-<version>.md）
│   ├── 20261227-v0.2.0.md                 # v0.2.0 fast-stream + 多進程切塊效能報告
│   └── 20261227-v0.2.1.md                 # v0.2.1 2 MB 切塊 + 預設 worker 自動偵測效能報告
├── samples/                               # 開發測試用樣本（已加入 .gitignore）
│   ├── kaohsiung-address.osm              # 資料來源範例（OSM XML，約 684 MB）
│   ├── kaohsiung-address-line.txt         # 輸出資料格式範例（約 79 MB）
│   └── kaohsiong-error-log.txt            # 查無 3+3 郵遞區號的 error log 格式範例
├── src/                                   # 待轉換的 OSM 原始資料目錄（底下檔案加入 .gitignore）
├── output/                                # 轉換後的輸出資料目錄（底下檔案加入 .gitignore）
├── tests/
│   ├── test_update_osm_postcode.py # 快速路徑回歸測試（unittest，不需 zipcodetw 索引）
│   └── test_version.py             # 版本號一致性測試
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

# 選用參數：指定大檔平行 worker 數（預設自動偵測系統核心數並保留 2 個核心不使用，至少 1；-j 1 為單程序）
.venv/bin/python utils/update_osm_postcode.py -j 8 samples/kaohsiung-address.osm
```

> 若未建立 `.venv/`，直接將上方指令中的 `.venv/bin/python` 改為 `python3` 即可執行。標準 OSM XML 會自動走 `fast-stream` 快速路徑，無需安裝 `lxml` 也能達到同等速度；僅在非標準格式降級至 XML 解析器時，安裝 `lxml` 才會帶來額外加速。

## 版本管理與發布流程

版本號採用[語意化版本](https://semver.org/lang/zh-TW/)，唯一來源為 `utils/update_osm_postcode.py` 的 `__version__`（可用 `--version` 查詢）；`pyproject.toml` 於建置時自動讀取，不需另外修改。各版本變更見 [CHANGELOG.md](CHANGELOG.md)，每個版本對應一個 `v<版本號>` 的 Git 附註標籤（annotated tag）。

發布新版本時：

1. 更新 `__version__`，並將 `CHANGELOG.md` 的 `[Unreleased]` 內容移至新版本段落，同時更新檔尾的比較連結。
2. 執行 `.venv/bin/python -m unittest discover -s tests`（會檢查 `__version__` 與 `CHANGELOG.md` 是否一致）。
3. 提交並合併至 `main` 後，於該 commit 建立並推送標籤：

```bash
git tag -a v<版本號> -m "v<版本號>"
git push origin v<版本號>
```

## `utils/update_osm_postcode.py` 架構與效能優化重點

為解決大型 OSM 原始檔案（數百 MB 級別）解析時的記憶體、效能與 Unicode 編碼問題，已採用以下架構設計：

1. **位元組快速串流（`fast-stream`）與自動 XML fallback**
   - 針對標準 UTF-8 OSM XML（如 `osmium` / `osmosis` / JOSM 匯出格式），直接於 UTF-8 位元組區塊上定位 `<node>` 並就地更新 `action="modify"`、`addr:full` 與 `addr:postcode`，其餘未修改的標籤與元素原封不動保留原始位元組，省去完整 DOM 建樹、縮排與重新序列化的開銷。
   - 若個別 `<node>` 含有 XML 實體（如 `&amp;`）、單引號屬性、反序屬性、重複標籤或非 `modify` 的 `action`，會僅對該單一節點自動呼叫 XML parser 處理；若整檔含有非 UTF-8 編碼、XML 註解、CDATA 或非標準結構，則透明降級至完整串流 XML 解析（優先 `lxml.etree.iterparse`，未安裝時自動降級至 `xml.etree.ElementTree.iterparse`）。
2. **多進程位元組切塊平行處理（Byte-Range Chunking）**
   - 檔案大於 8 MB 且 `workers > 1` 時，依頂層元素（`</node>` / `</way>` / `</relation>`）邊界將輸入切分為 2 MB 區塊，透過 `spawn` 模式的 `ProcessPoolExecutor` 平行處理（避免 macOS `fork` 與 `libsqlite3` 相容問題）；批次處理多檔時共用同一個 worker pool。
   - 每個 worker 以 `os.pread` 直接讀取對應位元組區段並獨立維護 `Directory(..., keep_alive=True)` 查詢實例，主程序以有界在途視窗依序循序寫出，維持低記憶體與完全一致的輸出及 `error-log` 順序；小於 8 MB 的檔案自動走單程序以省去啟動開銷。
3. **精簡 `zipcodetw` 查詢熱路徑**
   - 由於 OSM 地址資料超過 99.99% 為唯一地址，移除幾乎零命中的大型 `lru_cache`，改以零雜湊開銷的相鄰同址單筆快取處理連續同址節點，並於非數字開頭地址跳過郵遞區號前綴正規表達式。
   - 優先載入專案根目錄下的 `zipcodetw/` 原始碼，若不存在再改找全域已安裝套件；兩者皆無（或尚未建立 SQLite 索引）時顯示錯誤訊息並引導至 `README.md`。
4. **對應目錄結構（`src/` → `output/`）與查無 3+3 紀錄**
   - 無參數執行時自動掃描 `src/*.osm` 並輸出至 `output/<原檔名>-output.osm`；指定單一輸入檔時亦預設輸出至 `output/`。
   - 僅在查得完整 6 碼（3+3）郵遞區號時更新 `addr:full` 與 `addr:postcode`；若查無完整 3+3（僅有 1–5 碼前綴或查無結果），則將去重後的 `<postcode><address>` 寫入 `output/<原檔名>-error-log.txt`（格式比照 `samples/kaohsiong-error-log.txt`）。
5. **Unicode 與 UTF-8 安全處理**
   - 全程以二進位模式（`rb` / `wb`）讀寫，確保中文與擴充漢字（如 CJK Extension B 罕見字）直接以原生 UTF-8 輸出，不會被轉義為 `&#...;` 數字實體，亦不受作業系統預設編碼影響。
   - 正確相容含 UTF-8 BOM 與 CRLF（`\r\n`）的輸入檔，固定輸出 LF（`\n`）換行符並重新設定終端 UTF-8 輸出，避免非 UTF-8 語系環境發生編碼錯誤。

## 驗證結果

使用完整 `samples/kaohsiung-address.osm`（684 MB，1,222,113 筆 `<node>`，搭配最新版 `zipcodetw` v0.7.1 SQLite 索引，於 16 核 macOS / Python 3.13.13 實測）：

- **全量效能對比（1,222,113 筆節點，產出 756 MB；詳細報告見 [benchmarks/20261227-v0.2.1.md](benchmarks/20261227-v0.2.1.md)）**：
  - 原生 `xml.etree.ElementTree`（單核純 XML）：**62.12 秒**（19,675 nodes/s）。
  - `lxml.etree`（單核純 XML）：**28.25 秒**（43,264 nodes/s；優化前原版為 **31.15 秒**）。
  - 新版 `fast-stream` 單程序（`-j 1`）：**14.06–14.18 秒**（~86,000 nodes/s，`lxml` 與純標準函式庫速度相同）。
  - 新版 `fast-stream` 平行模式（`-j 8`）：**2.04–2.09 秒**（~586,000–599,000 nodes/s，相較原生 XML 加速約 **30 倍**、相較 `lxml` 加速約 **13.5–13.8 倍**）。
  - 新版 `fast-stream` 預設平行模式（核心數 − 2，本機為 `-j 14`）：**1.34–1.50 秒**（~815,000–912,000 nodes/s，主程序峰值記憶體約 66–75 MB；冷快取外接硬碟讀取時約 5.15 秒）。
- **逐位元組一致性與冪等性**：
  - 完整 756 MB 輸出檔與 `output/<檔名>-error-log.txt`（296 筆）經 `cmp` 驗證與原版 XML 解析器輸出 **100% 逐位元組完全一致**。
  - 對 756 MB 輸出檔重複執行第二次轉換（耗時 1.45 秒），變更筆數為 0 且與第一次輸出完全一致。
- **邊界案例與相容性**：
  - 於 `lxml` 與純標準函式庫 `ElementTree` 雙環境下驗證：單／多區塊平行切分、繁體中文與 CJK Extension B 擴充漢字（`𥕢`、`𨰻`）、全形空白、UTF-8 BOM 與 CRLF、XML 特殊字元實體（`&amp;`、`&lt;`、`&gt;`、`&quot;`）、單引號與反序屬性、重複標籤、既有多種 `action` 屬性、自閉合 `<node/>`、無／空白 `addr:full`、`<way>` 與 `<relation>` 保留、含 XML 註解與單行壓縮 XML 的完整 fallback 皆與 XML parser 結果一致。
