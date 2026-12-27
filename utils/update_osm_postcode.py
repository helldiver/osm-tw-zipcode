#!/usr/bin/env python3

import argparse
import multiprocessing
import os
import re
import sys
import time
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from xml.sax.saxutils import quoteattr

__version__ = "0.2.1"

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"
OUTPUT_DIR = PROJECT_ROOT / "output"
ZIPCODETW_DIR = PROJECT_ROOT / "zipcodetw"
README_PATH = PROJECT_ROOT / "README.md"

# 確保終端輸出在非 UTF-8 語系環境（如 Windows cp950）下不會因中文字元噴錯
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

# 優先使用 lxml.etree（C/libxml2 實作，作為非標準格式與異常節點的 fallback 解析器）；
# 若環境未安裝 lxml，則自動降級使用 Python 標準函式庫 xml.etree.ElementTree。
try:
    from lxml import etree as ET

    USING_LXML = True
except ImportError:
    import xml.etree.ElementTree as ET

    USING_LXML = False

# 去掉開頭舊的郵遞區號（含可能存在的空白），重複執行才不會一直疊加
POSTCODE_PREFIX_RE = re.compile(r"^\d+\s*(?=\D{2}[縣市])")
IO_BUFFER_SIZE = 1024 * 1024  # 1 MB
CHUNK_SIZE = 2 * 1024 * 1024  # 2 MB（實測速度與 4 MB 相同，主程序在途緩衝記憶體大幅降低）
PARALLEL_MIN_SIZE = 8 * 1024 * 1024  # 小於 8 MB 採單程序，避免 worker 啟動開銷
RESERVED_CPU_CORES = 2  # 預設保留不使用的核心數，避免佔滿整台機器
XML_DECLARATION = b"<?xml version='1.0' encoding='UTF-8'?>\n"
UTF8_BOM = b"\xef\xbb\xbf"

ADDR_FULL_MARKER = b'k="addr:full" v="'
ADDR_FULL_MARKER_LEN = len(ADDR_FULL_MARKER)
ADDR_POSTCODE_MARKER = b'k="addr:postcode" v="'
ADDR_POSTCODE_MARKER_LEN = len(ADDR_POSTCODE_MARKER)
NODE_END_TAG = b"</node>"
NODE_END_TAG_LEN = len(NODE_END_TAG)
ACTION_MODIFY_BYTES = b' action="modify"'

XML_ENCODING_RE = re.compile(rb'encoding\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE)
CHUNK_BOUNDARY_RE = re.compile(
    rb"(?:</(?:node|way|relation)>[ \t]*\r?\n)|(?:\r?\n(?=[ \t]*<(?:node|way|relation)[ \t>]))"
)

# Worker 進程內共用的查詢函式與清理函式（由 _worker_init 初始化）
_WORKER_FIND = None
_WORKER_CLOSE = None
_WORKER_PATH: str | None = None
_WORKER_FD: int | None = None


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

    使用 Directory(..., keep_alive=True) 共用單一 SQLite 連線。
    因 OSM 地址資料中超過 99.99% 為唯一地址，不套用大型 LRU cache 以避免雜湊與淘汰開銷，
    僅保留相鄰重複地址的單筆快取以低成本處理連續同址節點（如大樓同址多戶）。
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

    last_addr = ""
    last_result = ""

    def find_postcode(address: str) -> str:
        nonlocal last_addr, last_result
        if address == last_addr:
            return last_result
        result = raw_find(address)
        last_addr = address
        last_result = result
        return result

    return find_postcode, close_fn


def strip_postcode_prefix(raw_full: str) -> str:
    """移除地址開頭既有的郵遞區號（非 ASCII 數字開頭時直接跳過正規表達式）。"""
    if raw_full and "0" <= raw_full[0] <= "9":
        return POSTCODE_PREFIX_RE.sub("", raw_full)
    return raw_full


def is_valid_3_plus_3(postcode: str) -> bool:
    """判斷是否為完整的 6 碼 ASCII 3+3 郵遞區號。"""
    return len(postcode) == 6 and postcode.isascii() and postcode.isdigit()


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
            key = child.get("k")
            if key == "addr:full":
                full_addr_tag = child
            elif key == "addr:postcode":
                postcode_tag = child

    if full_addr_tag is None:
        return "no_address", None

    raw_full = (full_addr_tag.get("v") or "").strip()
    if not raw_full:
        return "no_address", None

    address = strip_postcode_prefix(raw_full)

    # 直接查完整地址：里是判斷郵遞區號的依據，不可刪除；鄰由 zipcodetw 自行忽略
    postcode = find_postcode(address)
    # 僅接受完整的 3+3（6 碼）郵遞區號，避免寫入不完整的 1~5 碼前綴
    if not is_valid_3_plus_3(postcode):
        return "unresolved", f"{postcode or ''}{address}"

    new_full = postcode + address
    changed = False

    if full_addr_tag.get("v") != new_full:
        full_addr_tag.set("v", new_full)
        changed = True

    if postcode_tag is not None:
        if postcode_tag.get("v") != postcode:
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


def _process_node_xml_fallback(
    node_bytes: bytes, find_postcode, has_indent: bool
) -> tuple[bytes, str, str | None]:
    """對不符標準快速路徑格式的單一 <node> 使用 XML parser 精確處理。"""
    elem = ET.fromstring(node_bytes)
    status, unresolved_entry = process_node(elem, find_postcode)
    if status != "modified":
        return node_bytes, status, unresolved_entry

    elem.tail = None
    if has_indent:
        ET.indent(elem, space="  ", level=1)
    return ET.tostring(elem, encoding="utf-8"), status, unresolved_entry


def _has_non_subkey_ref(data: bytes, name: bytes, start: int, end: int) -> bool:
    """判斷 [start, end) 內是否出現 name 且其後並非緊接 ':'（即並非 addr:full:en 這類子鍵）。

    子鍵為獨立的標籤，不影響快速路徑；其餘出現形式（重複標籤、單引號或反序屬性等）
    一律視為需要交由 XML parser 處理。
    """
    name_len = len(name)
    pos = data.find(name, start, end)
    while pos != -1:
        after = pos + name_len
        if after >= end or data[after] != 58:  # ':'
            return True
        pos = data.find(name, after, end)
    return False


def process_fast_chunk(
    data: bytes, find_postcode
) -> tuple[bool, bytes, int, int, int, int, list[str]]:
    """以位元組快速路徑處理單一 OSM 區塊，保留未修改標籤的原始 UTF-8 位元組。

    若區塊內出現註解、CDATA、處理指令或無法安全切分的結構，回傳 ok=False 觸發全檔 XML fallback。
    個別非標準格式的 <node>（例如含 XML 實體、單引號屬性、v 在 k 前、非 modify action、重複標籤）
    會自動對該單一節點呼叫 XML parser，不影響其餘節點的快速路徑；addr:full:en 等子鍵不視為重複標籤。
    """
    if b"<!--" in data or b"<![CDATA[" in data or b"<?" in data:
        return False, b"", 0, 0, 0, 0, []

    if b"\r" in data:
        data = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")

    data_len = len(data)
    out_parts: list[bytes] = []
    last_copied = 0
    pos = 0

    total_nodes = 0
    modified_nodes = 0
    unchanged_nodes = 0
    unresolved_nodes = 0
    unresolved_entries: list[str] = []

    has_indent = hasattr(ET, "indent")
    find_bytes = data.find
    rfind_bytes = data.rfind
    prefix_sub = POSTCODE_PREFIX_RE.sub

    while True:
        node_start = find_bytes(b"<node", pos)
        if node_start == -1:
            break

        after_name = node_start + 5
        if after_name >= data_len:
            return False, b"", 0, 0, 0, 0, []
        next_ch = data[after_name]
        # 確保匹配到的是 <node ...> / <node> / <node/>，而非 <nodefoo>
        if next_ch not in (32, 9, 10, 62, 47):  # ' ', '\t', '\n', '>', '/'
            pos = after_name
            continue

        open_end = find_bytes(b">", after_name)
        if open_end == -1:
            return False, b"", 0, 0, 0, 0, []

        # 自閉合 <node .../>：無子標籤，直接計數並跳過
        if data[open_end - 1] == 47:  # '/'
            total_nodes += 1
            pos = open_end + 1
            continue

        close_pos = find_bytes(NODE_END_TAG, open_end + 1)
        if close_pos == -1:
            return False, b"", 0, 0, 0, 0, []

        node_end = close_pos + NODE_END_TAG_LEN
        total_nodes += 1
        body_start = open_end + 1
        pos = node_end

        # 尋找標準格式 <tag k="addr:full" v="..."/>
        af_pos = find_bytes(ADDR_FULL_MARKER, body_start, close_pos)
        if af_pos == -1:
            if not _has_non_subkey_ref(data, b"addr:full", body_start, close_pos):
                continue
            # 含 addr:full 但為非標準屬性格式 → 單節點 XML fallback
            try:
                replaced, status, unresolved_entry = _process_node_xml_fallback(
                    data[node_start:node_end], find_postcode, has_indent
                )
            except ET.ParseError:
                return False, b"", 0, 0, 0, 0, []
            if status == "modified":
                modified_nodes += 1
                out_parts.append(data[last_copied:node_start])
                out_parts.append(replaced)
                last_copied = node_end
            elif status == "unchanged":
                unchanged_nodes += 1
            elif status == "unresolved" and unresolved_entry is not None:
                unresolved_nodes += 1
                unresolved_entries.append(unresolved_entry)
            continue

        # 驗證緊接在 <tag 後且沒有重複 addr:full
        val_start = af_pos + ADDR_FULL_MARKER_LEN
        val_end = find_bytes(b'"', val_start, close_pos)
        use_node_fallback = (
            val_end == -1
            or af_pos < body_start + 5
            or data[af_pos - 5 : af_pos] != b"<tag "
            or (
                find_bytes(b"addr:full", val_end + 1, close_pos) != -1
                and _has_non_subkey_ref(data, b"addr:full", val_end + 1, close_pos)
            )
        )
        raw_full_bytes = b"" if use_node_fallback else data[val_start:val_end]
        if not use_node_fallback and (
            b"&" in raw_full_bytes or b"\n" in raw_full_bytes
        ):
            use_node_fallback = True

        if not use_node_fallback:
            try:
                raw_full_str = raw_full_bytes.decode("utf-8")
            except UnicodeDecodeError:
                return False, b"", 0, 0, 0, 0, []
            raw_full = raw_full_str.strip()
            if not raw_full:
                continue

            if "0" <= raw_full[0] <= "9":
                address = prefix_sub("", raw_full)
            else:
                address = raw_full

            postcode = find_postcode(address)
            if len(postcode) != 6 or not (postcode.isascii() and postcode.isdigit()):
                unresolved_nodes += 1
                unresolved_entries.append(f"{postcode or ''}{address}")
                continue

            postcode_bytes = postcode.encode("ascii")
            new_full_bytes = postcode_bytes + address.encode("utf-8")
            full_changed = raw_full_bytes != new_full_bytes

            # 尋找 addr:postcode
            pc_pos = find_bytes(ADDR_POSTCODE_MARKER, body_start, close_pos)
            pc_val_start = -1
            pc_val_end = -1
            if pc_pos == -1:
                if _has_non_subkey_ref(
                    data, b"addr:postcode", body_start, close_pos
                ):
                    use_node_fallback = True
                else:
                    pc_changed = True
            else:
                pc_val_start = pc_pos + ADDR_POSTCODE_MARKER_LEN
                pc_val_end = find_bytes(b'"', pc_val_start, close_pos)
                if (
                    pc_val_end == -1
                    or pc_pos < body_start + 5
                    or data[pc_pos - 5 : pc_pos] != b"<tag "
                    or (
                        find_bytes(b"addr:postcode", pc_val_end + 1, close_pos) != -1
                        and _has_non_subkey_ref(
                            data, b"addr:postcode", pc_val_end + 1, close_pos
                        )
                    )
                ):
                    use_node_fallback = True
                else:
                    old_pc_bytes = data[pc_val_start:pc_val_end]
                    if b"&" in old_pc_bytes:
                        use_node_fallback = True
                    else:
                        pc_changed = old_pc_bytes != postcode_bytes

        if not use_node_fallback:
            if not full_changed and not pc_changed:
                unchanged_nodes += 1
                continue

            # 檢查 <node ...> 屬性是否已有 action=...
            need_action = True
            if find_bytes(b"action=", after_name, open_end) != -1:
                # 若已有 action="modify" 則免再插入；其他 action 值（如 create）退回 XML 替換
                if (
                    find_bytes(b' action="modify"', after_name, open_end) != -1
                    or find_bytes(b'\taction="modify"', after_name, open_end) != -1
                    or find_bytes(b'\naction="modify"', after_name, open_end) != -1
                ):
                    need_action = False
                else:
                    use_node_fallback = True

            # 若需新增 <tag k="addr:postcode" .../>，檢查 </node> 前是否為獨立縮排行
            insert_at = -1
            node_indent = b""
            if not use_node_fallback and pc_pos == -1:
                nl = rfind_bytes(b"\n", open_end, close_pos)
                if nl == -1:
                    use_node_fallback = True
                else:
                    node_indent = data[nl + 1 : close_pos]
                    if node_indent.strip():
                        use_node_fallback = True
                    else:
                        insert_at = nl + 1

        if use_node_fallback:
            try:
                replaced, status, unresolved_entry = _process_node_xml_fallback(
                    data[node_start:node_end], find_postcode, has_indent
                )
            except ET.ParseError:
                return False, b"", 0, 0, 0, 0, []
            if status == "modified":
                modified_nodes += 1
                out_parts.append(data[last_copied:node_start])
                out_parts.append(replaced)
                last_copied = node_end
            elif status == "unchanged":
                unchanged_nodes += 1
            elif status == "unresolved" and unresolved_entry is not None:
                unresolved_nodes += 1
                unresolved_entries.append(unresolved_entry)
            continue

        # 快速路徑就地組裝修改後的切片（維持原始位元組順序）
        modified_nodes += 1
        if need_action:
            out_parts.append(data[last_copied:open_end])
            out_parts.append(ACTION_MODIFY_BYTES)
            last_copied = open_end

        if pc_pos != -1 and pc_changed and full_changed:
            if val_start < pc_val_start:
                out_parts.append(data[last_copied:val_start])
                out_parts.append(new_full_bytes)
                out_parts.append(data[val_end:pc_val_start])
                out_parts.append(postcode_bytes)
                last_copied = pc_val_end
            else:
                out_parts.append(data[last_copied:pc_val_start])
                out_parts.append(postcode_bytes)
                out_parts.append(data[pc_val_end:val_start])
                out_parts.append(new_full_bytes)
                last_copied = val_end
        else:
            if full_changed:
                out_parts.append(data[last_copied:val_start])
                out_parts.append(new_full_bytes)
                last_copied = val_end
            if pc_pos != -1:
                if pc_changed:
                    out_parts.append(data[last_copied:pc_val_start])
                    out_parts.append(postcode_bytes)
                    last_copied = pc_val_end
            else:
                out_parts.append(data[last_copied:insert_at])
                out_parts.append(
                    node_indent
                    + b'  <tag k="addr:postcode" v="'
                    + postcode_bytes
                    + b'"/>\n'
                )
                last_copied = insert_at

    if last_copied == 0:
        out_bytes = data
    else:
        out_parts.append(data[last_copied:])
        out_bytes = b"".join(out_parts)

    return (
        True,
        out_bytes,
        total_nodes,
        modified_nodes,
        unchanged_nodes,
        unresolved_nodes,
        unresolved_entries,
    )


def _inspect_osm_envelope(input_path: Path) -> tuple[bytes, int, int, bytes] | None:
    """檢查輸入檔是否符合標準 UTF-8 OSM XML 外框，回傳 (header_bytes, body_start, body_end, footer_bytes)。

    若不符合（如非 UTF-8 編碼、含註解／DOCTYPE、自閉合 <osm/>、格式不規則），回傳 None 並由完整 XML 解析器處理。
    """
    file_size = input_path.stat().st_size
    if file_size == 0:
        return None

    head_len = min(file_size, 8192)
    tail_len = min(file_size, 8192)

    with open(input_path, "rb") as f:
        head = f.read(head_len)
        f.seek(file_size - tail_len)
        tail = f.read(tail_len)

    offset = 0
    if head.startswith(UTF8_BOM):
        offset = len(UTF8_BOM)

    # 跳過開頭空白
    while offset < len(head) and head[offset] in (32, 9, 10, 13):
        offset += 1

    # 檢查選用的 XML 宣告與編碼
    if head.startswith(b"<?xml", offset):
        decl_end = head.find(b"?>", offset + 5)
        if decl_end == -1:
            return None
        decl_bytes = head[offset : decl_end + 2]
        enc_match = XML_ENCODING_RE.search(decl_bytes)
        if enc_match:
            encoding = enc_match.group(1).decode("ascii", errors="ignore").lower()
            if encoding not in ("utf-8", "utf8"):
                return None
        offset = decl_end + 2
        while offset < len(head) and head[offset] in (32, 9, 10, 13):
            offset += 1

    # 若檔頭含註解、DOCTYPE 或其他處理指令，交由完整 XML 解析器處理
    if not head.startswith(b"<osm", offset):
        return None
    after_osm = offset + 4
    if after_osm >= len(head) or head[after_osm] not in (32, 9, 10, 13, 62, 47):
        return None

    osm_end = head.find(b">", after_osm)
    if osm_end == -1 or head[osm_end - 1] == 47:  # 自閉合 <osm .../>
        return None

    # 解析 <osm ...> 起始標籤，確保輸出檔頭與 XML 解析器一致
    osm_start_bytes = head[offset : osm_end + 1]
    try:
        root_elem = ET.fromstring(osm_start_bytes + b"</osm>")
    except ET.ParseError:
        return None

    body_start = osm_end + 1
    if body_start < len(head) and head[body_start] == 13:  # '\r'
        body_start += 1
    if body_start < len(head) and head[body_start] == 10:  # '\n'
        body_start += 1

    # 在檔尾定位 </osm>
    close_rel = tail.rfind(b"</osm>")
    if close_rel == -1:
        return None
    if tail[close_rel + 6 :].strip():
        return None

    body_end = (file_size - tail_len) + close_rel
    if body_end < body_start:
        return None

    header_bytes = XML_DECLARATION + format_start_tag_bytes(
        root_elem.tag, root_elem.attrib
    )
    footer_bytes = f"</{root_elem.tag}>\n".encode("utf-8")
    return header_bytes, body_start, body_end, footer_bytes


def _plan_byte_chunks(
    input_path: Path, body_start: int, body_end: int, chunk_size: int = CHUNK_SIZE
) -> list[tuple[int, int]]:
    """將 [body_start, body_end) 依頂層元素邊界切分為 (start, end) 位元組區段清單。"""
    if body_start >= body_end:
        return []
    if body_end - body_start <= chunk_size:
        return [(body_start, body_end)]

    chunks: list[tuple[int, int]] = []
    cur = body_start
    scan_window = 64 * 1024  # 64 KB 邊界掃描視窗

    with open(input_path, "rb") as f:
        while cur < body_end:
            target = cur + chunk_size
            if target >= body_end:
                chunks.append((cur, body_end))
                break

            split_pos = None
            scan_pos = target
            while scan_pos < body_end:
                read_len = min(scan_window, body_end - scan_pos)
                f.seek(scan_pos)
                buf = f.read(read_len)
                if not buf:
                    break
                match = CHUNK_BOUNDARY_RE.search(buf)
                if match is not None:
                    split_pos = scan_pos + match.end()
                    break
                # 保留重疊區避免邊界字串跨視窗被切斷
                if scan_pos + read_len >= body_end:
                    break
                scan_pos += max(1, read_len - 32)

            if split_pos is None or split_pos >= body_end:
                chunks.append((cur, body_end))
                break

            chunks.append((cur, split_pos))
            cur = split_pos

    return chunks


def _worker_init() -> None:
    """在每個子進程初始化獨立的 zipcodetw 查詢實例（避免跨 fork 共用 SQLite 連線）。"""
    global _WORKER_FIND, _WORKER_CLOSE
    _WORKER_FIND, _WORKER_CLOSE = create_postcode_finder()


def _worker_process_range(
    task: tuple[str, int, int],
) -> tuple[bool, bytes, int, int, int, int, list[str]]:
    """子進程工作函式：直接讀取指定位元組區段並以快速路徑轉換。"""
    global _WORKER_PATH, _WORKER_FD
    path_str, start, end = task
    if _WORKER_PATH != path_str or _WORKER_FD is None:
        if _WORKER_FD is not None:
            try:
                os.close(_WORKER_FD)
            except OSError:
                pass
        _WORKER_FD = os.open(path_str, os.O_RDONLY)
        _WORKER_PATH = path_str

    length = end - start
    if hasattr(os, "pread"):
        chunks = []
        remaining = length
        offset = start
        while remaining > 0:
            part = os.pread(_WORKER_FD, remaining, offset)
            if not part:
                break
            chunks.append(part)
            got = len(part)
            offset += got
            remaining -= got
        data = chunks[0] if len(chunks) == 1 else b"".join(chunks)
    else:
        with open(path_str, "rb") as f:
            f.seek(start)
            data = f.read(length)

    return process_fast_chunk(data, _WORKER_FIND)


def _write_error_log(error_log_path: Path, unresolved_entries: list[str]) -> None:
    if unresolved_entries:
        error_log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(error_log_path, "w", encoding="utf-8", newline="\n") as log_f:
            log_f.write("\n".join(unresolved_entries))
            log_f.write("\n")


def convert_osm_xml(
    input_path: Path,
    output_path: Path,
    error_log_path: Path,
    find_postcode,
) -> tuple[int, int, int, int, list[str]]:
    """以完整 XML 串流解析並寫出 UTF-8 OSM XML（作為非標準格式的 fallback，維持常數級記憶體用量）。"""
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
                out.write(b"  " + ET.tostring(elem, encoding="utf-8") + b"\n")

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

    _write_error_log(error_log_path, unresolved_entries)

    return (
        total_nodes,
        modified_nodes,
        unchanged_nodes,
        unresolved_nodes,
        unresolved_entries,
    )


def _convert_osm_fast(
    input_path: Path,
    output_path: Path,
    error_log_path: Path,
    find_postcode,
    *,
    workers: int = 1,
    executor: ProcessPoolExecutor | None = None,
    finder_factory=None,
) -> tuple[bool, int, int, int, int, list[str], int]:
    """嘗試以快速位元組串流（單程序或多進程切塊）轉換 OSM 檔。

    回傳 (succeeded, total_nodes, modified_nodes, unchanged_nodes, unresolved_nodes,
    unresolved_entries, actual_workers)。若檔案不適用快速路徑則回傳 succeeded=False。
    """
    envelope = _inspect_osm_envelope(input_path)
    if envelope is None:
        return False, 0, 0, 0, 0, [], 1

    header_bytes, body_start, body_end, footer_bytes = envelope
    chunks = _plan_byte_chunks(input_path, body_start, body_end, CHUNK_SIZE)

    use_parallel = (
        workers > 1
        and len(chunks) > 1
        and (body_end - body_start) >= PARALLEL_MIN_SIZE
    )
    actual_workers = min(workers, len(chunks)) if use_parallel else 1

    if not use_parallel and find_postcode is None:
        if finder_factory is None:
            return False, 0, 0, 0, 0, [], 1
        find_postcode = finder_factory()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    total_nodes = 0
    modified_nodes = 0
    unchanged_nodes = 0
    unresolved_nodes = 0
    seen_unresolved: set[str] = set()
    unresolved_entries: list[str] = []

    def accumulate_unresolved(entries: list[str]) -> None:
        for entry in entries:
            if entry not in seen_unresolved:
                seen_unresolved.add(entry)
                unresolved_entries.append(entry)

    last_byte = b"\n"
    with open(output_path, "wb", buffering=IO_BUFFER_SIZE) as out:
        out.write(header_bytes)

        if not use_parallel:
            with open(input_path, "rb") as fin:
                for start, end in chunks:
                    fin.seek(start)
                    data = fin.read(end - start)
                    (
                        ok,
                        out_bytes,
                        c_total,
                        c_mod,
                        c_unch,
                        c_unres,
                        c_entries,
                    ) = process_fast_chunk(data, find_postcode)
                    if not ok:
                        return False, 0, 0, 0, 0, [], 1
                    if out_bytes:
                        out.write(out_bytes)
                        last_byte = out_bytes[-1:]
                    total_nodes += c_total
                    modified_nodes += c_mod
                    unchanged_nodes += c_unch
                    unresolved_nodes += c_unres
                    if c_entries:
                        accumulate_unresolved(c_entries)
        else:
            path_str = str(input_path)
            own_executor = executor is None
            if own_executor:
                mp_ctx = multiprocessing.get_context("spawn")
                pool = ProcessPoolExecutor(
                    max_workers=actual_workers,
                    mp_context=mp_ctx,
                    initializer=_worker_init,
                )
            else:
                pool = executor

            # 限制同時在途區塊數，維持有界記憶體並讓主程序即時循序寫入磁碟
            max_in_flight = max(actual_workers * 2, 4)
            pending: deque = deque()
            chunk_iter = iter(chunks)

            try:
                for _ in range(min(max_in_flight, len(chunks))):
                    start, end = next(chunk_iter)
                    pending.append(
                        pool.submit(_worker_process_range, (path_str, start, end))
                    )

                while pending:
                    fut = pending.popleft()
                    (
                        ok,
                        out_bytes,
                        c_total,
                        c_mod,
                        c_unch,
                        c_unres,
                        c_entries,
                    ) = fut.result()

                    nxt = next(chunk_iter, None)
                    if nxt is not None:
                        pending.append(
                            pool.submit(_worker_process_range, (path_str, nxt[0], nxt[1]))
                        )

                    if not ok:
                        for remaining in pending:
                            remaining.cancel()
                        return False, 0, 0, 0, 0, [], 1

                    if out_bytes:
                        out.write(out_bytes)
                        last_byte = out_bytes[-1:]
                    total_nodes += c_total
                    modified_nodes += c_mod
                    unchanged_nodes += c_unch
                    unresolved_nodes += c_unres
                    if c_entries:
                        accumulate_unresolved(c_entries)
            finally:
                if own_executor:
                    pool.shutdown(wait=True)

        if last_byte != b"\n":
            out.write(b"\n")
        out.write(footer_bytes)

    _write_error_log(error_log_path, unresolved_entries)
    return (
        True,
        total_nodes,
        modified_nodes,
        unchanged_nodes,
        unresolved_nodes,
        unresolved_entries,
        actual_workers,
    )


def convert_osm(
    input_path: Path,
    output_path: Path,
    error_log_path: Path,
    find_postcode,
    *,
    workers: int = 1,
    executor: ProcessPoolExecutor | None = None,
) -> tuple[int, int, int, int, list[str]]:
    """轉換 OSM 檔：優先使用快速位元組串流（大檔自動多進程平行處理），必要時自動降級為完整 XML 串流解析。"""
    (
        ok,
        total_nodes,
        modified_nodes,
        unchanged_nodes,
        unresolved_nodes,
        unresolved_entries,
        _,
    ) = _convert_osm_fast(
        input_path,
        output_path,
        error_log_path,
        find_postcode,
        workers=workers,
        executor=executor,
    )
    if ok:
        return (
            total_nodes,
            modified_nodes,
            unchanged_nodes,
            unresolved_nodes,
            unresolved_entries,
        )
    return convert_osm_xml(input_path, output_path, error_log_path, find_postcode)


def default_output_path(input_path: Path) -> Path:
    """將輸出檔案預設放置於專案 output/ 目錄下，檔名為 <原檔名>-output<副檔名>。"""
    return OUTPUT_DIR / f"{input_path.stem}-output{input_path.suffix}"


def default_error_log_path(input_path: Path) -> Path:
    """將查無 3+3 郵遞區號的紀錄輸出於專案 output/ 目錄下，檔名為 <原檔名>-error-log.txt。"""
    return OUTPUT_DIR / f"{input_path.stem}-error-log.txt"


def default_worker_count() -> int:
    """預設平行 worker 數量：自動偵測系統核心數並保留 RESERVED_CPU_CORES 個核心不使用（至少 1）。"""
    cpu = os.cpu_count() or 1
    return max(1, cpu - RESERVED_CPU_CORES)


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


def parse_args(argv: list[str]) -> tuple[list[tuple[Path, Path]], int]:
    """解析命令列參數，回傳 ((input_path, output_path) 清單, workers)。"""
    parser = argparse.ArgumentParser(
        prog=argv[0],
        description="將 OSM XML 檔案中的 addr:full 與 addr:postcode 補齊／更新為台灣 3+3 郵遞區號。",
    )
    parser.add_argument(
        "paths",
        nargs="*",
        help="可省略（批次轉換 src/*.osm）、指定 <input.osm>，或指定 <input.osm> <output.osm>",
    )
    parser.add_argument(
        "-j",
        "--workers",
        type=int,
        default=default_worker_count(),
        help=f"大檔平行處理的 worker 數量（1 表示單程序；預設：{default_worker_count()}）",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    args = parser.parse_args(argv[1:])

    if args.workers < 1:
        parser.error("--workers 必須為大於等於 1 的整數")

    jobs = resolve_jobs([argv[0], *args.paths])
    return jobs, args.workers


def resolve_jobs(argv: list[str]) -> list[tuple[Path, Path]]:
    """解析位置參數，回傳 (input_path, output_path) 清單。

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
    jobs, workers = parse_args(sys.argv)
    xml_engine = "lxml.etree" if USING_LXML else "xml.etree.ElementTree"

    # 預先驗證輸入檔存在與 zipcodetw 可用，避免建立 worker pool 後才失敗
    for input_path, _ in jobs:
        if not input_path.is_file():
            print(f"錯誤：找不到輸入檔案：{input_path}", file=sys.stderr)
            sys.exit(1)

    load_zipcodetw()

    # 若有多個大檔，共用同一個 ProcessPoolExecutor 避免重複啟動與載入 DB
    needs_pool = workers > 1 and any(
        input_path.stat().st_size >= PARALLEL_MIN_SIZE for input_path, _ in jobs
    )
    shared_pool: ProcessPoolExecutor | None = None
    find_postcode = None
    close_finder = lambda: None

    def get_local_finder():
        nonlocal find_postcode, close_finder
        if find_postcode is None:
            find_postcode, close_finder = create_postcode_finder()
        return find_postcode

    try:
        if needs_pool:
            mp_ctx = multiprocessing.get_context("spawn")
            shared_pool = ProcessPoolExecutor(
                max_workers=workers,
                mp_context=mp_ctx,
                initializer=_worker_init,
            )

        for input_path, output_path in jobs:
            t0 = time.perf_counter()
            error_log_path = default_error_log_path(input_path)

            # 小檔或單程序模式才需要在主程序建立本地 finder
            will_use_local = (
                workers == 1 or input_path.stat().st_size < PARALLEL_MIN_SIZE
            )
            local_finder = get_local_finder() if will_use_local else None

            (
                ok,
                total_nodes,
                modified_nodes,
                unchanged_nodes,
                unresolved_nodes,
                unresolved_entries,
                actual_workers,
            ) = _convert_osm_fast(
                input_path,
                output_path,
                error_log_path,
                local_finder,
                workers=workers,
                executor=shared_pool,
                finder_factory=get_local_finder,
            )

            if ok:
                if actual_workers > 1:
                    engine = f"fast-stream（{actual_workers} workers，fallback: {xml_engine}）"
                else:
                    engine = f"fast-stream（單程序，fallback: {xml_engine}）"
            else:
                (
                    total_nodes,
                    modified_nodes,
                    unchanged_nodes,
                    unresolved_nodes,
                    unresolved_entries,
                ) = convert_osm_xml(
                    input_path, output_path, error_log_path, get_local_finder()
                )
                engine = xml_engine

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
        if shared_pool is not None:
            shared_pool.shutdown(wait=True)
        close_finder()


if __name__ == "__main__":
    main()
