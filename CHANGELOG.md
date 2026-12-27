# 更新日誌

本專案的重要變更皆記錄於此。格式依循 [Keep a Changelog](https://keepachangelog.com/zh-TW/1.1.0/)，版本號採用[語意化版本](https://semver.org/lang/zh-TW/)。

## [Unreleased]

### Added

- 新增 `pyproject.toml` 專案中繼資料，版本號動態讀取自腳本的 `__version__`。
- 新增 `CHANGELOG.md` 與版本一致性測試，並補上歷史版本的 Git tag。

## [0.2.1] - 2026-12-27

### Added

- 新增 `--version` 參數與 `__version__`。
- 新增快速路徑與 XML fallback 的回歸測試。

### Changed

- 切塊大小由 4 MB 改為 2 MB：耗時不變，主程序峰值記憶體由約 335–345 MB 降至約 64–83 MB。
- 預設 worker 數改為系統核心數減 2（至少 1），取代原本的固定上限 12。

### Fixed

- `addr:full:en`、`addr:postcode:*` 等子鍵不再被誤判為重複標籤，`lxml` 與標準函式庫 `ElementTree` 的輸出逐位元組一致。

## [0.2.0] - 2026-12-27

### Added

- 新增位元組快速串流（`fast-stream`），就地更新 `action`、`addr:full` 與 `addr:postcode`，並於遇到非標準節點或檔案時自動降級至 XML 解析。
- 新增大檔多進程切塊平行處理與 `-j / --workers` 參數。

### Changed

- 以相鄰同址單筆快取取代命中率極低的 `lru_cache`。

## [0.1.0] - 2026-12-21

### Added

- 初始版本：以 XML 串流解析補齊／更新 OSM 檔案的台灣 3+3 郵遞區號，支援批次與單檔轉換，並輸出查無完整 3+3 的 error log。

[Unreleased]: https://github.com/helldiver/osm-tw-zipcode/compare/v0.2.1...HEAD
[0.2.1]: https://github.com/helldiver/osm-tw-zipcode/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/helldiver/osm-tw-zipcode/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/helldiver/osm-tw-zipcode/releases/tag/v0.1.0
