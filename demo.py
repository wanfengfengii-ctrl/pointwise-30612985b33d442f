#!/usr/bin/env python3
"""strainburst 终端演示（Pointwise demo 入口）。

依次实演题面要求的三件事，并打印真实处理结果：
  1. 公布线格式（源卷字节 <-> u16 小端线字）；
  2. 拒件：坏头/非法点数/非法样值/截断/尾随/CRC 错 -> send 返 None、
     零 push；Receiver 对坏线件 end() 返 None；
  3. 短推：ScriptedShortPolicy 编排“只交付前缀”（含零收），send 凭
     status() 读数续发，Receiver 完整读回；含 32768 点卷 <=12 次 push；
  4. 同板（同一 Link、累计计数初值任意）与同一 Receiver 拒后续收读回，
     全程无需复位。

任何一步与契约不符都以非零码退出。运行：``python3 -B demo.py``。
"""

from __future__ import annotations

import os
import random
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from strainburst import (  # noqa: E402
    Link,
    Receiver,
    ScriptedShortPolicy,
    build_volume,
    bytes_to_words,
    crc32,
    send,
)


def line(title: str) -> None:
    print("\n" + "=" * 72)
    print(title)
    print("=" * 72)


def check(condition: bool, message: str) -> None:
    if not condition:
        print(f"[DEMO 失败] {message}")
        sys.exit(1)
    print(f"  [OK] {message}")


def main() -> int:
    print("strainburst 应变校准复测卷 · 拒件 / 短推 / 同板续收 实演")

    # ------------------------------------------------------------------ #
    line("[1] 公布线格式：源卷字节 -> u16 小端线字")
    print("  源卷布局(小端):")
    print("    SB01(4B 标识) | u16 点数 N(1..32768) | N×i16 样点(-2048..2047)")
    print("    | u32 CRC32(覆盖 magic+点数+样点区 共 6+2N 字节)")
    print("  线格式: 整卷字节按小端每 2 字节组成 1 个 u16 线字, 不另加帧头;")
    print("          线字数 L = N + 5 (<= 点数 + 64); link.push 每批 1..4095 字。")
    canon = [-2048, 2047]
    canon_vol = build_volume(canon)
    canon_words = bytes_to_words(canon_vol)
    print(f"  题例卷 N=2 样点 {canon}:")
    print(f"    源卷字节 : {canon_vol.hex()}")
    print("    线字(u16): " + " ".join(f"{w:04x}" for w in canon_words))
    check(canon_vol.hex() == "53423031020000f8ff0795684b31", "题例卷字节与 CRC 常量一致")

    # ------------------------------------------------------------------ #
    line("[2] 拒件：坏卷在验真阶段被拒，send 返回 None 且零 push")
    base_samples = [0, 1, -1, 2047, -2048, 123, -77, 2046]
    base = build_volume(base_samples)
    n_base = len(base_samples)
    bad_cases = [
        ("坏标识 SB01", b"XX01" + base[4:]),
        ("非法点数 N=0", base[:4] + struct.pack("<H", 0) + base[6:]),
        ("非法点数 N=32769", base[:4] + struct.pack("<H", 32769) + base[6:]),
        ("非法样值 -2049",
         (lambda b: b + struct.pack("<I", crc32(b)))(
             b"SB01" + struct.pack("<H", 1) + struct.pack("<h", -2049))),
        ("非法样值 2048",
         (lambda b: b + struct.pack("<I", crc32(b)))(
             b"SB01" + struct.pack("<H", 1) + struct.pack("<h", 2048))),
        ("截断(缺 CRC 尾字节)", base[:-1]),
        ("截断(缺整个 CRC)", base[:6 + 2 * n_base]),
        ("尾随多余字节", base + b"\x00"),
        ("CRC 校验错", base[:-1] + bytes([base[-1] ^ 0xFF])),
    ]
    for name, bad in bad_cases:
        link = Link()
        result = send([bad[i:i + 4096] for i in range(0, len(bad), 4096)], link)
        print(f"  - {name:<22} -> send={result!s:<5} push={link.push_count}")
        check(result is None and link.push_count == 0, f"{name} 被拒且零 push")

    # Receiver 对坏线件同样受控拒绝。
    rx_bad = Receiver()
    bad_line = list(canon_words)
    bad_line[-1] ^= 0xFFFF
    rx_bad.feed(bad_line)
    check(rx_bad.end() is None, "Receiver 对 CRC 错线件 end() 返回 None")
    rx_bad.feed([0x0000, 0x0000])
    check(rx_bad.end() is None, "Receiver 对坏标识/截断线件 end() 返回 None")

    # ------------------------------------------------------------------ #
    line("[3] 短推：link 只交付前缀，send 按 status() 读数续发，原样读回")
    rx = Receiver()
    # 初值任意（累计计数基值与末字都非零），验证 send 不依赖初值为 0。
    link = Link(count_initial=0x01020304, last_initial=0xABCD,
                policy=ScriptedShortPolicy([2, 0]), tap=rx.feed)
    print("  题例卷脚本短推: 第1次 push 只交前 2 字; 第2次零收(两项不变); 之后全交")
    n = send(iter([canon_vol[i:i + 4096] for i in range(0, len(canon_vol), 4096)]),
             link)
    print(f"  send 返回点数 N={n}; 实际 push 次数={link.push_count}")
    for j, (offered, prefix) in enumerate(zip(link.offered, link.delivered), 1):
        print(f"    push#{j}: 批 {len(offered)} 字, 实交前缀 {len(prefix)} 字"
              + (f", 末字=0x{prefix[-1]:04x}" if prefix else ", 零收(读数不变)"))
    result = rx.end()
    check(n == 2, "好卷返回点数 2")
    check(result is not None, "短推续发后 Receiver 验真成功")
    out_bytes, span = result
    print(f"  读回样点原样字节 = {out_bytes.hex()}")
    print(f"  有符号极差 max-min = {span}")
    check(out_bytes.hex() == "00f8ff07", "−2048、2047 读回 00f8ff07")
    check(span == 4095, "极差为 4095")

    # 32768 点最大卷：任意合规短推（<=2 次未收齐）下 <=12 次 push 交齐。
    rng = random.Random(20261210)
    big_samples = [rng.randint(-2048, 2047) for _ in range(32768)]
    big_vol = build_volume(big_samples)
    big_words = bytes_to_words(big_vol)
    check(len(big_words) == 32773 and len(big_words) <= 32768 + 64,
          "32768 点卷线字 32773 = N+5 <= N+64")

    rx2 = Receiver()
    big_link = Link(count_initial=rng.randrange(1 << 30),
                    last_initial=rng.randrange(65536),
                    policy=ScriptedShortPolicy([4095, 1234, 0, 3000]),
                    tap=rx2.feed)
    # 源分片故意切成不均匀的小块并夹带空片（单遍读取、忽略空片）。
    chunks = [b""]
    i = 0
    steps = [4096, 1, 4095, 7, 4096, 333]
    k = 0
    while i < len(big_vol):
        step = steps[k % len(steps)]
        chunks.append(big_vol[i:i + step])
        i += step
        k += 1
    chunks.append(b"")
    n_big = send(iter(chunks), big_link)
    big_result = rx2.end()
    expected_bytes = struct.pack("<%dh" % 32768, *big_samples)
    expected_span = max(big_samples) - min(big_samples)
    print(f"  32768 点卷: send N={n_big}, push 次数={big_link.push_count} "
          f"(上限 12), 实收线字={len(big_link.delivered_words())}")
    print(f"  读回样点字节数={len(big_result[0]) if big_result else 0} "
          f"(期望 65536), 极差={big_result[1] if big_result else None} "
          f"(期望 {expected_span})")
    check(n_big == 32768, "32768 点卷返回点数 32768")
    check(big_link.push_count <= 12, "合规短推下 32768 点卷 <=12 次 push 交齐")
    check(big_result == (expected_bytes, expected_span), "32768 点卷原样读回且极差正确")

    # ------------------------------------------------------------------ #
    line("[4] 同板 + 同一接收实例：拒后无需复位，续收复测卷并读回")
    board = Link(count_initial=0x778899AA, last_initial=0x0000, tap=rx.feed)
    # 注意：上面的 rx 已结算题例卷；这里复用同一个 Receiver 实例继续。
    print("  复用同一 Link(旧板, 累计计数初值任意) 与同一 Receiver 实例")

    # 4a) 板上先提交一个坏源卷 -> 拒件零 push。
    bad_board_vol = b"SB01" + struct.pack("<H", 1) + struct.pack("<h", 1024)
    bad_board_vol = bad_board_vol + struct.pack("<I", crc32(bad_board_vol))
    bad_board_vol = bad_board_vol[:-1] + bytes([bad_board_vol[-1] ^ 0x01])
    rj = send([bad_board_vol], board)
    check(rj is None and board.push_count == 0, "同板续收前的坏卷被拒且零 push")

    # 4b) 同一 Receiver 直接收到一条坏线件并 end() 拒真。
    rx.feed(bytes_to_words(build_volume([42]))[:-1] + [0x1234])
    check(rx.end() is None, "同一接收实例拒掉坏线件")

    # 4c) 不复位，直接续收新的好复测卷（带短推），读回成功。
    retry_samples = [-2048, -1024, 0, 1024, 2047]
    retry_vol = build_volume(retry_samples)
    board.policy = ScriptedShortPolicy([3, 1])
    n_retry = send([retry_vol[i:i + 4096] for i in range(0, len(retry_vol), 4096)],
                   board)
    retry_result = rx.end()
    check(n_retry == len(retry_samples), "续收好卷返回点数 5")
    expected_retry_bytes = struct.pack("<%dh" % len(retry_samples), *retry_samples)
    check(retry_result == (expected_retry_bytes,
                           max(retry_samples) - min(retry_samples)),
          "拒后同一 Receiver 续收读回正确（无需复位）")
    print(f"  续收卷样点={retry_samples}")
    print(f"  续收读回字节={retry_result[0].hex()} 极差={retry_result[1]}")
    print(f"  该板累计 push={board.push_count}，"
          f"status 读数=({board.status()[0]}, 0x{board.status()[1]:04x})")

    line("DEMO OK：拒件受控返回 None/零 push；短推完整恢复；同板同实例拒后续收读回正确")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as exc:  # 演示中任何意外都以非零码传播
        print(f"[DEMO 异常] {type(exc).__name__}: {exc}")
        raise
