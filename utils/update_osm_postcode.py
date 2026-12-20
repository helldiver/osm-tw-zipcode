#!/usr/bin/env python3

import os
import re
import sys
import time
from functools import lru_cache
from pathlib import Path
from xml.sax.saxutils import quoteattr

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"
OUTPUT_DIR = PROJECT_ROOT / "output"
ZIPCODETW_DIR = PROJECT_ROOT / "zipcodetw"
README_PATH = PROJECT_ROOT / "README.md"

# 確保終端輸出在非 UTF-8 語系環境（如 Windows cp950）下不會因中文字元噴錯
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

# 優先使用 lxml.etree（C/libxml2 實作，解析與序列化較快）；
# 若環境未安裝 lxml，則自動降級使用 Python 標準函式庫 xml.etree.ElementTree。
try:
    from lxml import etree as ET

    USING_LXML = True
except ImportError:
    import xml.etree.ElementTree as ET

    USING_LXML = False

# 去掉開頭舊的郵遞區號（含可能存在的空白），重複執行才不會一直疊加
POSTCODE_PREFIX_RE = re.compile(r"^\d+\s*(?=\D{2}[縣市])")
POSTCODE_3_PLUS_3_RE = re.compile(r"^\d{6}$")
IO_BUFFER_SIZE = 1024 * 1024  # 1 MB
XML_DECLARATION = b"<?xml version='1.0' encoding='UTF-8'?>\n"


def load_zipcodetw(local_dir: Path = ZIPCODETW_DIR):
    """載入 zipcodetw 模組：優先使用專案根目錄下的 zipcodetw/，不存在時才改找全域環境。

    若兩者皆找不到（或本地索引檔尚未建立），輸出錯誤訊息並引導查看 README.md。
    """
    local_pkg_init = local_dir / "zipcodetw" / "__init__.py"
    if local_pkg_init.is_file():
        local_dir_str = str(local_dir)
        if local_dir_str not in sys.path:
            sys.path.insert(0, local_dir_str)

    try:
        import zipcodetw
    except ImportError:
        zipcodetw = None

    # 避免 CWD 下的空目錄或外部資料夾被 Python 3 誤認為無 find() 的 namespace package
    if zipcodetw is None or not callable(getattr(zipcodetw, "find", None)):
        print(
            "錯誤：找不到 zipcodetw 模組（專案目錄 zipcodetw/ 與全域 Python 環境皆未找到）。\n"
            f"請參閱 {README_PATH} 的「環境準備：拉取新版 zipcodetw 原始碼」章節，"
            "拉取最新版 zipcodetw 並建立 SQLite 索引後再執行。",
            file=sys.stderr,
        )
        sys.exit(1)

    db_path = getattr(zipcodetw, "_db_path", None)
    if db_path and not Path(db_path).is_file():
        print(
            f"錯誤：找不到 zipcodetw SQLite 索引檔：{db_path}\n"
            f"請參閱 {README_PATH} 的「環境準備：拉取新版 zipcodetw 原始碼」章節，"
            "執行 `python3 -m zipcodetw.builder` 建立索引後再試。",
            file=sys.stderr,
        )
        sys.exit(1)

    return zipcodetw


def create_postcode_finder():
    """建立郵遞區號查詢函式與清理函式。

    使用 Directory(..., keep_alive=True) 共用單一 SQLite 連線，並搭配 LRU 快取，
    避免每筆地址重複開關資料庫連線。
    """
    zipcodetw = load_zipcodetw()
    db_path = getattr(zipcodetw, "_db_path", None)
    if db_path:
        from zipcodetw.util import Directory

        directory = Directory(db_path, keep_alive=True)
        raw_find = directory.find
        close_fn = directory.close
    else:
        raw_find = zipcodetw.find
        close_fn = lambda: None

    @lru_cache(maxsize=65536)
    def cached_find(address: str) -> str:
        return raw_find(address)

    return cached_find, close_fn


def process_node(node, find_postcode) -> tuple[str, str | None]:
    """更新單一 <node> 的 addr:full（加上 3+3 郵遞區號）與 addr:postcode（填入 3+3 郵遞區號）。

    回傳 (status, unresolved_entry)：
    - ("modified", None): 成功查得 6 碼（3+3）郵遞區號並更新節點
    - ("unchanged", None): 已有相同 6 碼郵遞區號，無需變更
    - ("no_address", None): 節點缺少 addr:full 或值為空
    - ("unresolved", "<postcode><address>"): 查無完整 6 碼（3+3）郵遞區號，回傳待寫入 error log 的字串
    """
    full_addr_tag = None
    postcode_tag = None

    for child in node:
        if child.tag == "tag":
            key = child.attrib.get("k")
            if key == "addr:full":
                full_addr_tag = child
            elif key == "addr:postcode":
                postcode_tag = child

    if full_addr_tag is None:
        return "no_address", None

    raw_full = (full_addr_tag.attrib.get("v") or "").strip()
    if not raw_full:
        return "no_address", None

    address = POSTCODE_PREFIX_RE.sub("", raw_full)

    # 直接查完整地址：里是判斷郵遞區號的依據，不可刪除；鄰由 zipcodetw 自行忽略
    postcode = find_postcode(address)
    # 僅接受完整的 3+3（6 碼）郵遞區號，避免寫入不完整的 1~5 碼前綴
    if not postcode or not POSTCODE_3_PLUS_3_RE.fullmatch(postcode):
        return "unresolved", f"{postcode or ''}{address}"

    new_full = postcode + address
    changed = False

    if full_addr_tag.attrib.get("v") != new_full:
        full_addr_tag.set("v", new_full)
        changed = True

    if postcode_tag is not None:
        if postcode_tag.attrib.get("v") != postcode:
            postcode_tag.set("v", postcode)
            changed = True
    else:
        ET.SubElement(node, "tag", {"k": "addr:postcode", "v": postcode})
        changed = True

    if changed:
        node.set("action", "modify")
        return "modified", None
    return "unchanged", None


def format_start_tag_bytes(tag: str, attrib: dict) -> bytes:
    attrs = "".join(f" {k}={quoteattr(v)}" for k, v in attrib.items())
    return f"<{tag}{attrs}>\n".encode("utf-8")


def default_output_path(input_path: Path) -> Path:
    """將輸出檔案預設放置於專案 output/ 目錄下，檔名為 <原檔名>-output<副檔名>。"""
    return OUTPUT_DIR / f"{input_path.stem}-output{input_path.suffix}"


def default_error_log_path(input_path: Path) -> Path:
    """將查無 3+3 郵遞區號的紀錄輸出於專案 output/ 目錄下，檔名為 <原檔名>-error-log.txt。"""
    return OUTPUT_DIR / f"{input_path.stem}-error-log.txt"


def format_size(num_bytes: int) -> str:
    """將位元組數格式化為易讀的檔案大小（B / KB / MB / GB）。"""
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(size)} B"
            if size >= 100:
                return f"{size:.0f} {unit}"
            if size >= 10:
                return f"{size:.1f} {unit}"
            return f"{size:.2f} {unit}"
        size /= 1024
    return f"{num_bytes} B"


def format_duration(seconds: float) -> str:
    """格式化耗時，超過 60 秒時附加「約 X 分 Y 秒」。"""
    if seconds < 60:
        return f"{seconds:.2f} 秒"
    total_sec = round(seconds)
    minutes, rem_sec = divmod(total_sec, 60)
    if minutes < 60:
        return f"{seconds:.2f} 秒（約 {minutes} 分 {rem_sec} 秒）"
    hours, rem_min = divmod(minutes, 60)
    return f"{seconds:.2f} 秒（約 {hours} 小時 {rem_min} 分 {rem_sec} 秒）"


def display_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(PROJECT_ROOT))
    except ValueError:
        return str(path)


def print_report(
    *,
    input_path: Path,
    output_path: Path,
    error_log_path: Path,
    engine: str,
    total_nodes: int,
    modified_nodes: int,
    unchanged_nodes: int,
    unresolved_nodes: int,
    unresolved_entries: list[str],
    elapsed: float,
) -> None:
    """在終端機印出結構化的轉換結果報告。"""
    in_size = format_size(input_path.stat().st_size)
    out_size = format_size(output_path.stat().st_size)
    mod_pct = (modified_nodes / total_nodes * 100) if total_nodes else 0.0

    lines = [
        "=" * 60,
        "執行統計",
        "-" * 60,
        f"- 輸入檔案：{display_path(input_path)}（{in_size}）",
        f"- 使用引擎：{engine}",
        f"- 總節點數：{total_nodes:,} 筆",
        f"- 成功更新 3+3 郵遞區號：{modified_nodes:,} 筆（{mod_pct:.2f}%）",
    ]
    if unchanged_nodes > 0:
        unchanged_pct = unchanged_nodes / total_nodes * 100
        lines.append(
            f"- 已有相同 3+3（未變更）：{unchanged_nodes:,} 筆（{unchanged_pct:.2f}%）"
        )
    lines.append(
        f"- 查無完整 3+3 郵遞區號：{unresolved_nodes:,} 筆（去重後 {len(unresolved_entries):,} 筆）"
    )
    lines.append(f"- 總耗時：{format_duration(elapsed)}")
    lines.extend(
        [
            "",
            "產出檔案",
            "-" * 60,
            f"1. {display_path(output_path)}（{out_size}）",
        ]
    )

    if unresolved_entries:
        log_size = format_size(error_log_path.stat().st_size)
        lines.append(
            f"2. {display_path(error_log_path)}（{log_size}，{len(unresolved_entries):,} 筆）"
        )
        preview = unresolved_entries[:3]
        lines.append(f"   前 {len(preview)} 筆範例：")
        for entry in preview:
            lines.append(f"     {entry}")

    lines.append("=" * 60)
    print("\n".join(lines), flush=True)


def convert_osm(
    input_path: Path,
    output_path: Path,
    error_log_path: Path,
    find_postcode,
) -> tuple[int, int, int, int, list[str]]:
    """以串流方式解析並寫出 UTF-8 OSM XML，維持常數級記憶體用量。

    全程以 binary 模式讀寫 UTF-8 bytes（搭配 encoding="utf-8" 序列化），
    確保中文字與擴充漢字（如 CJK Extension B）直接以原生 UTF-8 輸出，
    不會被轉義為 &#...; 數字實體，也不受系統預設編碼影響。
    若有查無完整 3+3（6 碼）郵遞區號的地址，則將去重後的 `<postcode><address>` 寫入 error_log_path。
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    total_nodes = 0
    modified_nodes = 0
    unchanged_nodes = 0
    unresolved_nodes = 0
    seen_unresolved: set[str] = set()
    unresolved_entries: list[str] = []
    depth = 0
    root_elem = None
    has_indent = hasattr(ET, "indent")

    with (
        open(input_path, "rb") as fin,
        open(output_path, "wb", buffering=IO_BUFFER_SIZE) as out,
    ):
        out.write(XML_DECLARATION)

        for event, elem in ET.iterparse(fin, events=("start", "end")):
            if event == "start":
                if depth == 0:
                    root_elem = elem
                    out.write(format_start_tag_bytes(elem.tag, elem.attrib))
                depth += 1
                continue

            # event == "end"
            depth -= 1
            if depth == 1:
                if elem.tag == "node":
                    total_nodes += 1
                    status, unresolved_entry = process_node(elem, find_postcode)
                    if status == "modified":
                        modified_nodes += 1
                    elif status == "unchanged":
                        unchanged_nodes += 1
                    elif status == "unresolved" and unresolved_entry is not None:
                        unresolved_nodes += 1
                        if unresolved_entry not in seen_unresolved:
                            seen_unresolved.add(unresolved_entry)
                            unresolved_entries.append(unresolved_entry)

                elem.tail = None
                if has_indent:
                    ET.indent(elem, space="  ", level=1)
                out.write(b"  ")
                out.write(ET.tostring(elem, encoding="utf-8"))
                out.write(b"\n")

                # 即時釋放已寫出的元素，避免記憶體隨檔案大小線性成長
                elem.clear()
                if USING_LXML:
                    parent = elem.getparent()
                    if parent is not None:
                        while elem.getprevious() is not None:
                            del parent[0]
                elif root_elem is not None:
                    root_elem.remove(elem)
            elif depth == 0:
                out.write(f"</{elem.tag}>\n".encode("utf-8"))

    if unresolved_entries:
        error_log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(error_log_path, "w", encoding="utf-8", newline="\n") as log_f:
            log_f.write("\n".join(unresolved_entries))
            log_f.write("\n")

    return (
        total_nodes,
        modified_nodes,
        unchanged_nodes,
        unresolved_nodes,
        unresolved_entries,
    )


def resolve_jobs(argv: list[str]) -> list[tuple[Path, Path]]:
    """解析命令列參數，回傳 (input_path, output_path) 清單。

    - 無參數：批次轉換 src/ 目錄下所有 *.osm 至 output/<檔名>-output.osm
    - 1 個參數：轉換指定 <input.osm> 至 output/<檔名>-output<副檔名>
    - 2 個參數：轉換指定 <input.osm> 至指定 <output.osm>
    """
    if len(argv) == 1:
        if not SRC_DIR.is_dir():
            print(f"錯誤：找不到來源目錄：{SRC_DIR}", file=sys.stderr)
            sys.exit(1)
        osm_files = sorted(SRC_DIR.glob("*.osm"))
        if not osm_files:
            print(
                f"提示：{SRC_DIR} 目錄下沒有找到任何 .osm 檔案。\n"
                f"請將待轉換的 .osm 檔放入 src/，或直接指定檔案路徑：\n"
                f"  python3 {argv[0]} <input.osm> [output.osm]",
                file=sys.stderr,
            )
            sys.exit(1)
        return [(p, default_output_path(p)) for p in osm_files]

    if len(argv) == 2:
        input_path = Path(argv[1])
        return [(input_path, default_output_path(input_path))]

    if len(argv) == 3:
        return [(Path(argv[1]), Path(argv[2]))]

    print(f"用法：python3 {argv[0]} [input.osm [output.osm]]", file=sys.stderr)
    sys.exit(1)


def main() -> None:
    jobs = resolve_jobs(sys.argv)
    engine = "lxml.etree" if USING_LXML else "xml.etree.ElementTree"
    find_postcode, close_finder = create_postcode_finder()

    try:
        for input_path, output_path in jobs:
            if not input_path.is_file():
                print(f"錯誤：找不到輸入檔案：{input_path}", file=sys.stderr)
                sys.exit(1)

            t0 = time.perf_counter()
            error_log_path = default_error_log_path(input_path)
            (
                total_nodes,
                modified_nodes,
                unchanged_nodes,
                unresolved_nodes,
                unresolved_entries,
            ) = convert_osm(
                input_path, output_path, error_log_path, find_postcode
            )
            elapsed = time.perf_counter() - t0
            print_report(
                input_path=input_path,
                output_path=output_path,
                error_log_path=error_log_path,
                engine=engine,
                total_nodes=total_nodes,
                modified_nodes=modified_nodes,
                unchanged_nodes=unchanged_nodes,
                unresolved_nodes=unresolved_nodes,
                unresolved_entries=unresolved_entries,
                elapsed=elapsed,
            )
    finally:
        close_finder()


if __name__ == "__main__":
    main()
