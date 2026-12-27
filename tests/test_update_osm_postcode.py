"""update_osm_postcode 快速路徑的回歸測試（不需 zipcodetw 索引；pytest 與 unittest 皆可執行）。"""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "utils"))

import update_osm_postcode as uop  # noqa: E402

POSTCODE = "805001"


def fake_find(address: str) -> str:
    return POSTCODE


def build_node(*tags: str) -> bytes:
    lines = ['  <node id="1" lat="22.6" lon="120.3">']
    lines.extend(f"    {tag}" for tag in tags)
    lines.append("  </node>\n")
    return "\n".join(lines).encode("utf-8")


class SubKeyFastPathTest(unittest.TestCase):
    """addr:full:en 等子鍵不應被誤判為重複的 addr:full / addr:postcode。"""

    def run_without_fallback(self, data: bytes) -> tuple:
        with mock.patch.object(
            uop,
            "_process_node_xml_fallback",
            side_effect=AssertionError("不應走單節點 XML fallback"),
        ):
            return uop.process_fast_chunk(data, fake_find)

    def test_addr_full_subkey_after_addr_full_stays_on_fast_path(self) -> None:
        data = build_node(
            '<tag k="addr:full" v="高雄市旗津區振興里19鄰廟前路42巷18號"/>',
            '<tag k="addr:full:en" v="No. 18, Lane 42, Miaoqian Road"/>',
            '<tag k="addr:postcode" v="805"/>',
        )
        expected = (
            b'  <node id="1" lat="22.6" lon="120.3" action="modify">\n'
            + '    <tag k="addr:full" v="805001高雄市旗津區振興里19鄰廟前路42巷18號"/>\n'.encode()
            + b'    <tag k="addr:full:en" v="No. 18, Lane 42, Miaoqian Road"/>\n'
            b'    <tag k="addr:postcode" v="805001"/>\n'
            b"  </node>\n"
        )

        ok, out, total, modified, *_ = self.run_without_fallback(data)

        self.assertTrue(ok)
        self.assertEqual((total, modified), (1, 1))
        self.assertEqual(out, expected)

    def test_addr_postcode_subkey_stays_on_fast_path(self) -> None:
        data = build_node(
            '<tag k="addr:full" v="高雄市旗津區振興里廟前路1號"/>',
            '<tag k="addr:postcode" v="805"/>',
            '<tag k="addr:postcode:source" v="survey"/>',
        )

        ok, out, total, modified, *_ = self.run_without_fallback(data)

        self.assertTrue(ok)
        self.assertEqual((total, modified), (1, 1))
        self.assertIn(b'<tag k="addr:postcode" v="805001"/>', out)
        self.assertIn(b'<tag k="addr:postcode:source" v="survey"/>', out)

    def test_only_subkey_without_addr_full_is_left_untouched(self) -> None:
        data = build_node('<tag k="addr:full:en" v="No. 18, Miaoqian Road"/>')

        ok, out, total, modified, *_ = self.run_without_fallback(data)

        self.assertTrue(ok)
        self.assertEqual((total, modified), (1, 0))
        self.assertEqual(out, data)


class DuplicateKeyFallbackTest(unittest.TestCase):
    """真正重複或非標準格式的鍵仍須交由 XML parser 處理。"""

    def assert_uses_fallback(self, data: bytes) -> None:
        with mock.patch.object(
            uop,
            "_process_node_xml_fallback",
            wraps=uop._process_node_xml_fallback,
        ) as fallback:
            ok, *_ = uop.process_fast_chunk(data, fake_find)
        self.assertTrue(ok)
        self.assertEqual(fallback.call_count, 1)

    def test_duplicate_addr_full_uses_fallback(self) -> None:
        self.assert_uses_fallback(
            build_node(
                '<tag k="addr:full" v="高雄市旗津區振興里廟前路1號"/>',
                '<tag k="addr:full" v="高雄市旗津區振興里廟前路2號"/>',
            )
        )

    def test_single_quoted_duplicate_addr_full_uses_fallback(self) -> None:
        self.assert_uses_fallback(
            build_node(
                '<tag k="addr:full" v="高雄市旗津區振興里廟前路1號"/>',
                "<tag k='addr:full' v='高雄市旗津區振興里廟前路2號'/>",
            )
        )

    def test_reversed_attribute_addr_postcode_uses_fallback(self) -> None:
        self.assert_uses_fallback(
            build_node(
                '<tag k="addr:full" v="高雄市旗津區振興里廟前路1號"/>',
                '<tag v="805" k="addr:postcode"/>',
            )
        )


if __name__ == "__main__":
    unittest.main()
