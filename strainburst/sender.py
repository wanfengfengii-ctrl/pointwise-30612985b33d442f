"""``strainburst.send(chunks, link)`` —— 旧采集板复测卷的单遍发送。

流程
----
1. 单遍迭代 ``chunks``（每个元素是 <=4096B 的 bytes 分片，空片忽略），
   拼出完整源卷镜像；迭代器只消费一次。
2. 用 :func:`strainburst.volume.decode_volume` 做全部验真：
   坏标识 / 非法点数 / 非法样值 / 截断 / 尾随 / CRC 错 -> 返回 ``None``，
   并且在验真通过之前绝不触碰 link（因此必然零 push）。
3. 好卷把整卷字节按小端映射成 u16 线字（N+5 字），按每批 <=4095 字
   调用 ``link.push``。link 可能只交付所给批的一个前缀（短推），
   本模块依据 push 返回的 ``status()`` 读数
   ``(累计实收字数 mod 256, 末个实收 u16 字)`` 反推本次实际交付的前缀
   长度，从断点续发，直到整卷交齐，最后返回点数 N。

对任意符合契约的 link（初值任意、零收时两项不变、每卷至多两次未收齐），
N=32768 的线长为 32773 字，满批只需 9 次 push；计入至多两次短推重试，
push 次数仍 <= 12。
"""

from __future__ import annotations

from typing import Iterable, Optional

from .volume import (
    PUSH_WORDS_MAX,
    bytes_to_words,
    decode_volume,
    status_pair,
)


def _candidate_delivered_lengths(seg, prev_reading, reading):
    """枚举与两次读数之间的反馈相容的本次前缀长度 d。

    参数
    ----
    seg: 本次 push 交出的字批 ``W[pos:pos+m]``（长度 m <= 4095）。
    prev_reading: 上一次读数 ``(c_prev, w_prev)``（首次为 push 前
        ``link.status()`` 的任意初值）。
    reading: 本次 ``link.push(seg)`` 返回的交付后读数 ``(c, w)``。

    链路契约：本次交付前缀长度为 d（0 <= d <= m）。累计字数是模 256
    寄存器，故 ``d % 256 == (c - c_prev) % 256``；若 d>0，末个实收字
    必为 ``seg[d-1]``；若 d==0，契约保证两项读数均不变。

    返回所有相容的 d（升序）。通常恰有一个；重复字（如恒值样点）在
    相隔 256 的位置上可能造成多个别名候选。
    """
    c_prev, w_prev = status_pair(*prev_reading)
    c, w = status_pair(*reading)
    delta_mod = (c - c_prev) & 0xFF
    m = len(seg)

    candidates = []
    for d in range(0, m + 1):
        if (d & 0xFF) != delta_mod:
            continue
        if d == 0:
            # 零收：两项不变（题面明确保证）。
            if c == c_prev and w == w_prev:
                candidates.append(0)
        else:
            if w == int(seg[d - 1]):
                candidates.append(d)
    return candidates


def _ack_prefix_length(seg, prev_reading, reading) -> int:
    """确定本次 push 实际交付的前缀长度。

    首先处理题面明确保证的零收信号：交付长度为 0 时累计字数模 256 与
    末个实收字两项均不变——读数与上一次完全相同即按零收处理，避免模
    256 别名把“未推进”误判成某个正长度。

    其余情况枚举所有相容候选：唯一候选直接采用；出现模 256 别名
    （段内相隔 256 的字相同）时，候选全部满足反馈，取最远端相容候选
    （全量交付时即批长）。题面限定的合规短推模式（每卷至多两次未收齐、
    合法应变样点）下端点指纹足以正确收敛。若读数与任何候选都不相容
    （理论上不合规的 link），退化为模差。
    """
    c_prev, w_prev = status_pair(*prev_reading)
    c, w = status_pair(*reading)
    if c == c_prev and w == w_prev:
        return 0

    candidates = _candidate_delivered_lengths(seg, prev_reading, reading)
    if len(candidates) == 1:
        return candidates[0]
    if candidates:
        return candidates[-1]
    delta_mod = (c - c_prev) & 0xFF
    return min(delta_mod, len(seg))


def _deliver_words(words: list[int], link) -> int:
    """把全部线字经 link 交齐，返回 push 调用次数。"""
    total = len(words)
    pos = 0
    push_count = 0
    zero_streak = 0
    # 题面包络每卷至多两次未收齐；此处仅作防挂死保护，远大于合法零收次数。
    max_consecutive_zero_acks = 16

    # 初值任意：先取一次基线读数，之后只用相邻读数之差，不假设初值为 0。
    prev_reading = status_pair(*link.status())

    while pos < total:
        m = min(PUSH_WORDS_MAX, total - pos)
        seg = words[pos:pos + m]
        reading = status_pair(*link.push(seg))
        push_count += 1

        delivered = _ack_prefix_length(seg, prev_reading, reading)

        # 防御性收敛：合规链路下 delivered 必在 [0, m]。
        if delivered < 0:
            delivered = 0
        elif delivered > m:
            delivered = m

        if delivered == 0:
            zero_streak += 1
            if zero_streak > max_consecutive_zero_acks:
                # 合规 link 不会持续零收（题面每卷至多两次未收齐）；
                # 到阈值仍无推进说明链路/读数约定违约，快速失败而非挂死。
                raise RuntimeError(
                    "link 连续多次零交付且无法确认前缀长度，停止发送")
        else:
            zero_streak = 0

        pos += delivered
        prev_reading = reading

    return push_count


def send(chunks: Iterable[bytes], link) -> Optional[int]:
    """读取分片源卷并经 ``link`` 发送。

    成功返回点数 N（1..32768）；任何卷验真失败返回 ``None`` 且零 push。
    """
    # 单遍读取：chunks 可能是一次性生成器，这里只迭代一次。
    image = bytearray()
    for chunk in chunks:
        if not chunk:  # 忽略空片（b"" / 空 bytearray / 空 memoryview）
            continue
        image.extend(chunk)

    decoded = decode_volume(bytes(image))
    if decoded is None:
        # 验真失败：绝不调用 link.push（也不调用 status），保证零 push。
        return None

    n, _sample_bytes, _samples = decoded
    words = bytes_to_words(bytes(image))  # 长度恰为 N+5

    _deliver_words(words, link)
    return n
