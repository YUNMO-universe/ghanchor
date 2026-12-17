"""补充核心逻辑的单元测试（全部离线，不依赖真实网络）。"""

from __future__ import annotations

import pathlib
import tempfile
import unittest

from ghanchor import hosts
from ghanchor.dns import build_query, parse_wire
from ghanchor.probe import ProbeResult, rank_results
from ghanchor.relay import Mapping


class HostsBlockTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = pathlib.Path(tempfile.mkdtemp()) / "hosts"
        self.tmp.write_text("127.0.0.1 localhost\n# user comment\n", encoding="utf-8")

    def test_apply_parse_remove_roundtrip(self) -> None:
        mapping = {"github.com": "140.82.112.3", "raw.githubusercontent.com": "185.199.108.133"}
        self.assertTrue(hosts.apply(mapping, path=self.tmp))
        text = self.tmp.read_text(encoding="utf-8")
        self.assertTrue(hosts.has_block(text))
        self.assertEqual(hosts.parse_block(text), mapping)
        self.assertIn("127.0.0.1 localhost", text)
        self.assertIn("# user comment", text)

        # 再次 apply 相同映射不应产生变化
        self.assertFalse(hosts.apply(mapping, path=self.tmp))

        self.assertTrue(hosts.remove(path=self.tmp))
        cleaned = self.tmp.read_text(encoding="utf-8")
        self.assertFalse(hosts.has_block(cleaned))
        self.assertIn("127.0.0.1 localhost", cleaned)
        self.assertEqual(hosts.parse_block(cleaned), {})

    def test_strip_only_managed_block(self) -> None:
        text = (
            "127.0.0.1 localhost\n"
            f"{hosts.BEGIN_MARK}\n1.1.1.1 github.com\n{hosts.END_MARK}\n"
            "10.0.0.1 internal.example\n"
        )
        out = hosts.strip_block(text)
        self.assertNotIn("github.com", out)
        self.assertIn("internal.example", out)
        self.assertIn("localhost", out)


class DnsWireTest(unittest.TestCase):
    def test_build_query_contains_qname(self) -> None:
        pkt = build_query("github.com")
        self.assertIn(b"\x06github\x03com\x00", pkt)
        self.assertEqual(pkt[-4:], b"\x00\x01\x00\x01")

    def test_parse_wire_a_record(self) -> None:
        # 手工构造：header + question(github.com A) + answer(A 20.205.243.166)
        header = b"\x12\x34\x81\x80\x00\x01\x00\x01\x00\x00\x00\x00"
        question = b"\x06github\x03com\x00\x00\x01\x00\x01"
        answer = b"\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04" + bytes([20, 205, 243, 166])
        self.assertEqual(parse_wire(header + question + answer), ["20.205.243.166"])


class ScoringTest(unittest.TestCase):
    def test_edge_response_ranks_before_non_edge(self) -> None:
        edge = ProbeResult(ip="1.1.1.1", domain="github.com", ok=True, latency_ms=100.0, edge=True)
        non_edge = ProbeResult(ip="2.2.2.2", domain="github.com", ok=True, latency_ms=90.0, edge=False)
        ordered = rank_results([non_edge, edge])
        self.assertEqual(ordered[0].ip, "1.1.1.1")

    def test_failed_is_last(self) -> None:
        ok = ProbeResult(ip="1.1.1.1", domain="github.com", ok=True, latency_ms=500.0, edge=True)
        bad = ProbeResult(ip="2.2.2.2", domain="github.com", ok=False, error="超时")
        ordered = rank_results([bad, ok])
        self.assertTrue(ordered[0].ok)
        self.assertEqual(ordered[0].score, 500.0)


class MappingTest(unittest.TestCase):
    def test_subdomain_fallback(self) -> None:
        m = Mapping({"github.com": "1.2.3.4"})
        self.assertEqual(m.lookup("api.github.com"), "1.2.3.4")
        self.assertEqual(m.lookup("github.com"), "1.2.3.4")
        self.assertIsNone(m.lookup("raw.githubusercontent.com"))
        self.assertIsNone(m.lookup("example.com"))


if __name__ == "__main__":
    unittest.main()
