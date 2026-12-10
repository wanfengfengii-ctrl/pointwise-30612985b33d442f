#!/usr/bin/env python3
"""strainburst 工程核验入口（Pointwise verify）。

运行：``python3 -B verify.py``（仓库根目录）。
全部检查通过退出 0；任一失败退出非零（unittest 传播）。

覆盖题面要求：
  * 源卷 SB01 / u16 点数 1..32768 / 等数 i16 样点 -2048..2047 /
    覆盖全前缀的 u32 CRC32，小端；
  * send 单遍读取 <=4096B 分片、忽略空片；坏头/非法点数/非法样值/
    截断/尾随/校验错 -> None 且零 push；好卷返点数；
  * link.status()=(累计实收字数 mod256, 末个实收 u16 字)，初值任意；
    push 1..4095 字、只交付前缀、返回交付后读数；零收两项不变；
  * 好卷线字 N+5 <= N+64；N=32768 任意合规短推（每卷至多两次未收齐）
    push 次数 <=12，端到端读回正确；
  * Receiver 任意 feed 分片、end() 卷界验真，返 (小端 i16 原样 bytes,
    有符号极差)；各类线件坏 -> None；同一实例拒后可续收；
  * 题例 -2048/2047 -> 00f8ff07 / 4095；
  * .pointwise-runtime.json 清单 schema 与真实入口；
  * 实跑 demo.py，检查拒件/短推/同板续收与题例输出。
"""

from __future__ import annotations

import json
import os
import random
import struct
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import strainburst as sb  # noqa: E402
from strainburst import (  # noqa: E402
    Link,
    Receiver,
    ScriptedShortPolicy,
    build_volume,
    bytes_to_words,
    crc32,
    decode_volume,
    send,
    volume_word_count,
)
from strainburst.sender import _candidate_delivered_lengths  # noqa: E402

RUNTIME_JSON = os.path.join(HERE, ".pointwise-runtime.json")
DEMO_PY = os.path.join(HERE, "demo.py")

CANONICAL_SAMPLES = [-2048, 2047]
CANONICAL_HEX = "53423031020000f8ff0795684b31"
CANONICAL_SAMPLE_BYTES = bytes.fromhex("00f8ff07")
CANONICAL_SPAN = 4095


def sample_bytes(samples) -> bytes:
    return struct.pack("<%dh" % len(samples), *samples)


def run_pipeline(volume: bytes, policy=None, count_initial=0, last_initial=0,
                 chunk_sizes=None, rng=None, receiver=None):
    """用参考 Link + Receiver 跑一次 send 全链路，返回 (n, result, link, rx)。"""
    rx = receiver if receiver is not None else Receiver()
    link = Link(count_initial=count_initial, last_initial=last_initial,
                policy=policy, tap=rx.feed)
    if chunk_sizes is None:
        chunks = [volume[i:i + 4096] for i in range(0, len(volume), 4096)]
    else:
        chunks = []
        i = 0
        for size in chunk_sizes(volume, rng) if callable(chunk_sizes) else chunk_sizes:
            chunks.append(volume[i:i + size])
            i += size
        if i != len(volume):
            chunks.append(volume[i:])
    n = send(iter(chunks), link)
    result = rx.end()
    return n, result, link, rx


class TestVolumeContract(unittest.TestCase):
    def test_crc32_variant_is_standard_ieee(self):
        # CRC-32/ISO-HDLC 标准校验向量，锁定“u32 CRC32”的多项式/初值/异或。
        self.assertEqual(crc32(b"123456789"), 0xCBF43926)

    def test_canonical_edge_volume_bytes_and_words(self):
        vol = build_volume(CANONICAL_SAMPLES)
        self.assertEqual(vol.hex(), CANONICAL_HEX)
        self.assertEqual(len(vol), 14)
        words = bytes_to_words(vol)
        self.assertEqual(words, [0x4253, 0x3130, 0x0002, 0xF800, 0x07FF,
                                 0x6895, 0x314B])
        n, sb_bytes, samples = decode_volume(vol)
        self.assertEqual(n, 2)
        self.assertEqual(sb_bytes, CANONICAL_SAMPLE_BYTES)
        self.assertEqual(tuple(samples), (-2048, 2047))
        self.assertEqual(max(samples) - min(samples), CANONICAL_SPAN)

    def test_point_and_sample_boundaries(self):
        for samples in ([ -2048], [2047], [-2048, 2047],
                        [(-2048 if i % 2 == 0 else 2047) for i in range(32768)]):
            vol = build_volume(samples)
            n, sb_bytes, decoded = decode_volume(vol)
            self.assertEqual(n, len(samples))
            self.assertEqual(sb_bytes, sample_bytes(samples))
            self.assertEqual(len(vol), 10 + 2 * len(samples))
            self.assertEqual(volume_word_count(n), n + 5)
            self.assertLessEqual(volume_word_count(n), n + 64)
            rx = Receiver()
            rx.feed(bytes_to_words(vol))
            got = rx.end()
            self.assertIsNotNone(got)
            out_bytes, span = got
            self.assertEqual(out_bytes, sample_bytes(samples))
            self.assertEqual(span, max(samples) - min(samples))

    def test_build_volume_rejects_illegal_inputs(self):
        with self.assertRaises(ValueError):
            build_volume([])
        with self.assertRaises(ValueError):
            build_volume([0] * 32769)
        with self.assertRaises(ValueError):
            build_volume([-2049])
        with self.assertRaises(ValueError):
            build_volume([2048])
        with self.assertRaises(ValueError):
            build_volume([-32768])
        with self.assertRaises(ValueError):
            build_volume([32767])


class TestSendRejectionZeroPush(unittest.TestCase):
    BASE_SAMPLES = [0, 1, -1, 2047, -2048, 123, -77]

    def _bad_volumes(self):
        base = build_volume(self.BASE_SAMPLES)
        n = len(self.BASE_SAMPLES)
        out = {}
        out["bad_header"] = b"XX01" + base[4:]
        out["count_zero"] = base[:4] + struct.pack("<H", 0) + base[6:]
        out["count_32769"] = base[:4] + struct.pack("<H", 32769) + base[6:]
        out["count_65535"] = base[:4] + struct.pack("<H", 65535) + base[6:]
        # 非法样值但 CRC 自洽（构造器层允许打包 i16，校验层必须拒）。
        bad1 = b"SB01" + struct.pack("<H", 1) + struct.pack("<h", -2049)
        out["sample_minus_2049"] = bad1 + struct.pack("<I", crc32(bad1))
        bad2 = b"SB01" + struct.pack("<H", 1) + struct.pack("<h", 2048)
        out["sample_2048"] = bad2 + struct.pack("<I", crc32(bad2))
        bad3 = b"SB01" + struct.pack("<H", 2) + struct.pack("<2h", -32768, 32767)
        out["sample_i16_extremes"] = bad3 + struct.pack("<I", crc32(bad3))
        out["truncated_last_crc_byte"] = base[:-1]
        out["truncated_no_crc"] = base[:6 + 2 * n]
        out["truncated_mid_sample"] = base[:6 + 2 * n - 1]
        out["trailing_one_byte"] = base + b"\x00"
        out["trailing_magic"] = base + b"SB01"
        out["bad_crc_last_byte"] = base[:-1] + bytes([base[-1] ^ 0xFF])
        out["bad_crc_sample_flip"] = base[:6] + bytes([base[6] ^ 0x01]) + base[7:]
        return out

    def test_each_defect_returns_none_and_zero_push(self):
        for name, bad in self._bad_volumes().items():
            with self.subTest(defect=name):
                link = Link()
                iters = {"n": 0}

                class OneShot:
                    def __iter__(self):
                        iters["n"] += 1
                        yield bad

                result = send(OneShot(), link)
                self.assertIsNone(result, f"{name} 必须返回 None")
                self.assertEqual(link.push_count, 0, f"{name} 不得 push")
                self.assertEqual(link.status_calls, 0,
                                 f"{name} 验真失败不应触碰 link.status")
                self.assertEqual(iters["n"], 1, "chunks 必须单遍读取")

    def test_empty_chunks_ignored_and_generator_single_pass(self):
        vol = build_volume(self.BASE_SAMPLES)
        consumed = []

        def gen():
            consumed.append("start")
            yield b""
            yield b""
            for i in range(0, len(vol), 4096):
                yield vol[i:i + 4096]
            yield b""
            consumed.append("end")

        rx = Receiver()
        link = Link(tap=rx.feed)
        n = send(gen(), link)
        self.assertEqual(n, len(self.BASE_SAMPLES))
        self.assertEqual(consumed, ["start", "end"])
        result = rx.end()
        self.assertIsNotNone(result)
        self.assertEqual(result[0], sample_bytes(self.BASE_SAMPLES))


class TestLinkStatusContract(unittest.TestCase):
    def test_status_initial_arbitrary_and_zero_receipt_unchanged(self):
        for c0, w0 in [(0, 0), (255, 0xFFFF), (0x12345678, 0xABCD), (1, 7)]:
            link = Link(count_initial=c0, last_initial=w0)
            before = link.status()
            self.assertEqual(before[0], c0 & 0xFF)
            self.assertEqual(before[1], w0 & 0xFFFF)
            # 一次零收 push（策略返回 0）。
            link.policy = lambda ci, words: 0
            reading = link.push([0x1234])
            after = link.status()
            self.assertEqual(reading, before)
            self.assertEqual(after, before, "零收时两项读数必须不变")
            self.assertEqual(link.push_count, 1)

    def test_push_batch_limits_enforced_by_reference_link(self):
        link = Link()
        with self.assertRaises(ValueError):
            link.push([])
        with self.assertRaises(ValueError):
            link.push([0] * 4096)
        link.push([0] * 4095)  # 边界合法

    def test_perpetual_zero_link_fails_fast_instead_of_hanging(self):
        class AlwaysZero:
            def __init__(self):
                self.calls = 0

            def status(self):
                return (0, 0)

            def push(self, words):
                self.calls += 1
                return (0, 0)  # 每次零收，读数恒定

        vol = build_volume([1, 2, 3])
        with self.assertRaises(RuntimeError):
            send([vol], AlwaysZero())


class TestShortPushRecovery(unittest.TestCase):
    def test_canonical_volume_scripted_short_matrix(self):
        vol = build_volume(CANONICAL_SAMPLES)
        # 每次调用的截长脚本（None/超长 -> 全量）；覆盖零收与各种短前缀。
        scripts = [
            [], [0], [1], [2], [3], [6], [0, 0], [2, 0], [0, 2],
            [1, 1], [3, 0], [0, 1, 0],
        ]
        for cuts in scripts:
            with self.subTest(cuts=cuts):
                n, result, link, _ = run_pipeline(
                    vol, policy=ScriptedShortPolicy(cuts),
                    count_initial=0x9E3779B9, last_initial=0x5A5A)
                self.assertEqual(n, 2)
                self.assertEqual(result, (CANONICAL_SAMPLE_BYTES, CANONICAL_SPAN))
                # 7 个线字；脚本里每次短收至多引入一次续发，调用数很小。
                self.assertLessEqual(link.push_count, 2 + len(cuts) + 1)

    def test_known_mod_alias_candidates_always_contain_true_length(self):
        # 白盒：构造相隔 256 的同字别名，验证候选枚举包含真实 d。
        seg = [0x07FF] * 4095
        true_d = 382
        prev = (0x10, 0x1111)
        c = (prev[0] + true_d) & 0xFF
        reading = (c, seg[true_d - 1])
        cands = _candidate_delivered_lengths(seg, prev, reading)
        self.assertIn(true_d, cands)
        self.assertGreater(len(cands), 1)  # 确实存在别名歧义

    def test_max_volume_full_delivery_needs_nine_pushes(self):
        samples = [((i * 1103515245 + 12345) & 0xFFFF) for i in range(32768)]
        # 映射到合法样点区间：取模 4096 再平移。
        samples = [((i * 37 + (i >> 3)) % 4096) - 2048 for i in range(32768)]
        vol = build_volume(samples)
        self.assertEqual(len(bytes_to_words(vol)), 32773)
        n, result, link, _ = run_pipeline(vol)
        self.assertEqual(n, 32768)
        self.assertEqual(link.push_count, 9)  # ceil(32773/4095)
        self.assertEqual(result, (sample_bytes(samples), max(samples) - min(samples)))

    def test_max_volume_any_compliant_short_push_within_twelve(self):
        rng = random.Random(77123)
        samples = [rng.randint(-2048, 2047) for _ in range(32768)]
        vol = build_volume(samples)
        expected = (sample_bytes(samples), max(samples) - min(samples))

        # 确定性截长矩阵：覆盖 0、255/256/257 模边界、大截短与批尾。
        cut_choices = [0, 1, 2, 127, 128, 255, 256, 257, 511, 512, 1000,
                        2048, 3000, 3828, 4094]
        scenarios = []
        # 单个短推发生在第 0..8 次调用位置，截长遍历关键值。
        for call_at in range(9):
            for cut in cut_choices:
                cuts = [None] * call_at + [cut]
                scenarios.append(("single", cuts))
        # 两个短推（题面上限）的若干组合。
        for a in range(0, 6):
            for b in range(a + 1, 8):
                cuts = [None] * (b + 1)
                cuts[a] = rng.choice(cut_choices)
                cuts[b] = rng.choice(cut_choices)
                scenarios.append(("double", cuts))

        for idx, (_kind, cuts) in enumerate(scenarios):
            with self.subTest(scenario=idx, cuts=cuts):
                n, result, link, _ = run_pipeline(
                    vol, policy=ScriptedShortPolicy(cuts),
                    count_initial=rng.randrange(1 << 30),
                    last_initial=rng.randrange(65536))
                self.assertEqual(n, 32768)
                self.assertLessEqual(link.push_count, 12,
                                     f"短推脚本 {cuts} 用了 {link.push_count} 次 push")
                self.assertEqual(result, expected,
                                 f"短推脚本 {cuts} 读回不一致")

    def test_randomized_compliant_short_fuzz(self):
        rng = random.Random(20261210)
        for t in range(240):
            npts = rng.choice([1, 2, 3, 255, 256, 257, 1000, 5000, 32767, 32768])
            samples = [rng.randint(-2048, 2047) for _ in range(npts)]
            vol = build_volume(samples)
            shorts_left = [2]

            def policy(ci, words, shorts_left=shorts_left, rng=rng):
                if shorts_left[0] > 0 and rng.random() < 0.5:
                    shorts_left[0] -= 1
                    return rng.randint(0, len(words))
                return len(words)

            chunk_sizes = lambda volume, rng=rng: iter(  # noqa: E731
                rng.choice([1, 2, 3, 16, 255, 256, 257, 1000, 4095, 4096])
                for _ in range(len(volume) // 1 + 1))
            n, result, link, _ = run_pipeline(
                vol, policy=policy,
                count_initial=rng.randrange(1 << 30),
                last_initial=rng.randrange(65536),
                chunk_sizes=chunk_sizes, rng=rng)
            self.assertEqual(n, npts, f"fuzz t={t}")
            self.assertEqual(result,
                             (sample_bytes(samples), max(samples) - min(samples)),
                             f"fuzz t={t} N={npts} pushes={link.push_count}")
            if npts == 32768:
                self.assertLessEqual(link.push_count, 12)


class TestReceiverSemantics(unittest.TestCase):
    def test_direct_feed_canonical_and_arbitrary_fragmentation(self):
        vol = build_volume(CANONICAL_SAMPLES)
        words = bytes_to_words(vol)
        # 整批喂入。
        rx = Receiver()
        rx.feed(words)
        self.assertEqual(rx.end(), (CANONICAL_SAMPLE_BYTES, CANONICAL_SPAN))
        # 逐字喂入。
        rx = Receiver()
        for w in words:
            rx.feed([w])
        self.assertEqual(rx.end(), (CANONICAL_SAMPLE_BYTES, CANONICAL_SPAN))
        # 随机奇数边界分片（边界与 push 无关）。
        rng = random.Random(99)
        for _ in range(20):
            rx = Receiver()
            i = 0
            while i < len(words):
                step = rng.randint(1, 5)
                rx.feed(words[i:i + step])
                i += step
            self.assertEqual(rx.end(), (CANONICAL_SAMPLE_BYTES, CANONICAL_SPAN))

    def test_line_defects_return_none(self):
        good = bytes_to_words(build_volume([0, 1, -1, 2047]))
        defects = {
            "empty": [],
            "bad_identifier": [good[0] ^ 0xFFFF] + good[1:],
            "bad_identifier_2": good[:1] + [good[1] ^ 0x00FF] + good[2:],
            "illegal_count_zero": good[:2] + [0] + good[3:],
            "illegal_count_32769": good[:2] + [32769] + good[3:],
            "truncated": good[:-1],
            "truncated_header": good[:2],
            "trailing": good + [0x1234],
            "bad_crc": good[:-1] + [good[-1] ^ 0x0001],
        }
        for name, stream in defects.items():
            with self.subTest(defect=name):
                rx = Receiver()
                rx.feed(stream)
                self.assertIsNone(rx.end(), f"线件缺陷 {name} 必须返 None")
                self.assertEqual(rx.word_count(), 0, "end 结算后应清帧")

    def test_same_instance_continues_after_rejection(self):
        rx = Receiver()
        bad = bytes_to_words(build_volume([1, 2, 3]))
        bad[-1] ^= 0xFFFF  # 校验错
        rx.feed(bad)
        self.assertIsNone(rx.end())
        # 拒后同一实例续收题例卷。
        good = bytes_to_words(build_volume(CANONICAL_SAMPLES))
        rx.feed(good)
        self.assertEqual(rx.end(), (CANONICAL_SAMPLE_BYTES, CANONICAL_SPAN))
        # 再拒再收，多轮循环。
        for k in range(3):
            rx.feed(bad)
            self.assertIsNone(rx.end())
            vol = build_volume([-2048 + k, 2047 - k])
            rx.feed(bytes_to_words(vol))
            got = rx.end()
            self.assertIsNotNone(got)
            samples = [-2048 + k, 2047 - k]
            self.assertEqual(got, (sample_bytes(samples), max(samples) - min(samples)))

    def test_two_good_volumes_on_one_receiver(self):
        rx = Receiver()
        for samples in ([-2048, 2047], [100, -100, 2047]):
            rx.feed(bytes_to_words(build_volume(samples)))
            got = rx.end()
            self.assertEqual(got, (sample_bytes(samples), max(samples) - min(samples)))


class TestSameBoardContinuationIntegration(unittest.TestCase):
    def test_reject_shortpush_and_same_board_readback(self):
        rx = Receiver()
        link = Link(count_initial=0x01020304, last_initial=0x00FF, tap=rx.feed)

        # 1) 坏源卷：send 拒件且零 push（同一块板尚未被使用）。
        bad = b"SB01" + struct.pack("<H", 1) + struct.pack("<h", 999)
        bad = bad + struct.pack("<I", crc32(bad))  # 样值合法；再制造 CRC 错
        bad = bad[:-1] + bytes([bad[-1] ^ 0xFF])
        self.assertIsNone(send([bad], link))
        self.assertEqual(link.push_count, 0)

        # 2) 接收实例直接收到一条坏线件 -> end None（拒件演示）。
        rx.feed([0xDEAD, 0xBEEF, 0x0001, 0x0000])
        self.assertIsNone(rx.end())

        # 3) 同板 + 同接收实例收题例好卷（带短推）。
        vol_a = build_volume(CANONICAL_SAMPLES)
        link.policy = ScriptedShortPolicy([2, 0])
        n_a = send([vol_a[i:i + 4096] for i in range(0, len(vol_a), 4096)], link)
        self.assertEqual(n_a, 2)
        self.assertEqual(rx.end(), (CANONICAL_SAMPLE_BYTES, CANONICAL_SPAN))
        pushes_after_a = link.push_count
        self.assertGreaterEqual(pushes_after_a, 3)

        # 4) 同板续收第二卷（32768 点，合规短推，<=12 push），无需复位。
        rng = random.Random(555)
        samples_b = [rng.randint(-2048, 2047) for _ in range(32768)]
        vol_b = build_volume(samples_b)
        link.policy = ScriptedShortPolicy([4095, 1234, None, 7])
        n_b = send((vol_b[i:i + 4096] for i in range(0, len(vol_b), 4096)), link)
        self.assertEqual(n_b, 32768)
        self.assertLessEqual(link.push_count - pushes_after_a, 12)
        got = rx.end()
        self.assertEqual(got, (sample_bytes(samples_b), max(samples_b) - min(samples_b)))
        # 板级累计计数持续增长（跨卷同一 link）。
        self.assertGreater(link._count_total, 0)  # noqa: SLF001


class TestRuntimeManifestAndDemo(unittest.TestCase):
    def test_manifest_schema_and_real_entries(self):
        with open(RUNTIME_JSON, "r", encoding="utf-8") as f:
            manifest = json.load(f)
        self.assertEqual(manifest.get("version"), 1)
        self.assertEqual(manifest.get("kind"), "cli")
        self.assertIsInstance(manifest.get("setup"), list)
        for key in ("verify", "demo"):
            argv = manifest.get(key)
            self.assertIsInstance(argv, list)
            self.assertGreaterEqual(len(argv), 1)
            exe = argv[0]
            # 解释器命令（PATH 解析）或工程内真实存在的可执行入口。
            self.assertTrue(
                exe in ("python3", "python")
                or os.path.isabs(exe)
                or os.path.isfile(os.path.join(HERE, exe)),
                f"清单可执行文件无法定位: {exe!r}")
            # 脚本类参数引用的工程内入口必须真实存在。
            for arg in argv[1:]:
                if arg.endswith(".py"):
                    self.assertTrue(os.path.isfile(os.path.join(HERE, arg)),
                                    f"清单入口不存在: {arg}")
        self.assertIn("verify.py", manifest["verify"])
        self.assertIn("demo.py", manifest["demo"])

    def test_demo_runs_and_shows_required_scenarios(self):
        proc = subprocess.run(
            [sys.executable, "-B", DEMO_PY], cwd=HERE,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120)
        output = proc.stdout
        self.assertEqual(proc.returncode, 0, f"demo 退出码非零:\n{output}")
        for marker in ("拒件", "短推", "续收", "00f8ff07", "4095", "32768"):
            self.assertIn(marker, output, f"demo 输出缺少关键标记 {marker!r}:\n{output}")


if __name__ == "__main__":
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromModule(sys.modules[__name__])
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
