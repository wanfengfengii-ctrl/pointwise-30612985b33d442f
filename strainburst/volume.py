"""应变校准数据卷（source volume）的字节格式与校验。

源卷是一个自描述的小端字节镜像，布局固定为::

    偏移   长度  字段
    0      4     标识 magic，固定 b"SB01"
    4      2     点数 N，u16 小端，取值 1..32768
    6      2N    N 个有符号样点 i16 小端，每个取值 -2048..2047
    6+2N   4     CRC32（u32 小端），覆盖其之前的全部字节
                 （magic + 点数 + 样点区，共 6+2N 字节）

整卷长度恰为 10 + 2N 字节，不允许截断或尾随。

线格式（u16 字流）就是把整卷字节按小端每两个字节组成一个 u16 线字，
不另加帧头：线字总数 L = N + 5，满足“好卷实收线字 <= 点数 + 64”。
详见仓库根目录 ``LINE_FORMAT.md``。
"""

from __future__ import annotations

import struct
import zlib
from typing import Optional, Tuple

MAGIC: bytes = b"SB01"
MAGIC_WORDS: Tuple[int, int] = struct.unpack("<2H", MAGIC)  # (0x4253, 0x3130)

MIN_POINTS: int = 1
MAX_POINTS: int = 32768

SAMPLE_MIN: int = -2048
SAMPLE_MAX: int = 2047

#: link.push 单次接受的最大 u16 字数（题面契约）。
PUSH_WORDS_MAX: int = 4095
#: 输入 bytes 分片的最大字节数（题面契约）。
CHUNK_BYTES_MAX: int = 4096

#: 除样点区外的线字开销：magic 2 字 + 点数 1 字 + CRC 2 字。
LINE_OVERHEAD_WORDS: int = 5

_CRC_INIT = 0
_U16_MAX = 0xFFFF


def crc32(data: bytes) -> int:
    """返回 IEEE/CRC-32（与 zlib/PNG 同多项式）的无符号 32 位值。"""
    return zlib.crc32(data, _CRC_INIT) & 0xFFFFFFFF


def build_volume(samples) -> bytes:
    """按源卷格式构造一个合法卷。

    ``samples`` 为可迭代的整数样点，每个必须在 -2048..2047，
    点数必须在 1..32768。供 demo / verify 与板端造数使用。
    """
    sample_list = [int(v) for v in samples]
    n = len(sample_list)
    if not (MIN_POINTS <= n <= MAX_POINTS):
        raise ValueError(f"点数非法: {n}（允许 1..{MAX_POINTS}）")
    for v in sample_list:
        if not (SAMPLE_MIN <= v <= SAMPLE_MAX):
            raise ValueError(f"样点越界: {v}（允许 {SAMPLE_MIN}..{SAMPLE_MAX}）")
    body = MAGIC + struct.pack("<H", n) + struct.pack("<%dh" % n, *sample_list)
    return body + struct.pack("<I", crc32(body))


def volume_word_count(n: int) -> int:
    """点数 N 对应的线字总数（N + 5）。"""
    return n + LINE_OVERHEAD_WORDS


def bytes_to_words(data: bytes) -> list[int]:
    """把偶数字节卷镜像按小端解释为 u16 线字列表。"""
    if len(data) % 2 != 0:
        raise ValueError("卷字节长度为奇数，无法按 u16 对齐")
    return list(struct.unpack("<%dH" % (len(data) // 2), data))


def words_to_bytes(words) -> bytes:
    """把 u16 线字列表按小端还原为字节镜像。"""
    words = list(words)
    return struct.pack("<%dH" % len(words), *words)


def decode_volume(data) -> Optional[Tuple[int, bytes, Tuple[int, ...]]]:
    """完整校验一个卷字节镜像。

    成功返回 ``(点数 N, 样点区原始字节(小端 i16), 样点元组)``；
    坏标识、非法点数、非法样值、截断、尾随或 CRC 错一律返回 ``None``。

    本函数是 send 与 Receiver 共用的唯一卷验真入口，保证两处判定一致。
    """
    try:
        buf = bytes(data)
    except (TypeError, ValueError):
        return None

    # 至少要能放下 magic(4) + 点数(2)；连头都不够按坏标识/截断处理。
    if len(buf) < len(MAGIC) + 2:
        return None
    if buf[0:4] != MAGIC:
        return None

    n = struct.unpack_from("<H", buf, 4)[0]
    if not (MIN_POINTS <= n <= MAX_POINTS):
        return None

    total = 6 + 2 * n + 4  # magic + count + samples + crc
    if len(buf) != total:
        # 短于 total 为截断，长于 total 为尾随；二者都拒绝。
        return None

    sample_bytes = buf[6:6 + 2 * n]
    samples = struct.unpack("<%dh" % n, sample_bytes)
    for v in samples:
        if v < SAMPLE_MIN or v > SAMPLE_MAX:
            return None

    stored_crc = struct.unpack_from("<I", buf, 6 + 2 * n)[0]
    if crc32(buf[:6 + 2 * n]) != stored_crc:
        return None

    return n, bytes(sample_bytes), samples


def status_pair(count_mod256, last_word) -> Tuple[int, int]:
    """规范化 link.status() 读数为 ``(0..255, 0..65535)``。"""
    return (int(count_mod256) & 0xFF, int(last_word) & _U16_MAX)
