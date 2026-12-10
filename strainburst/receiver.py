"""``Receiver`` —— 只从 ``feed(words)`` 接收“实际交付的 u16 字流”。

``feed`` 的分片边界与 ``link.push`` 的批边界、短推前缀都无关：接收端
只是把收到的线字依次累积。``end()`` 在卷界对累积字流做一次完整验真
（与 :func:`strainburst.send` 同一套 :func:`decode_volume` 判定）。

成功时返回::

    (sample_bytes, span)

* ``sample_bytes``：按序小端 i16 原样样点字节（长度 2N），例如
  样点 -2048、2047 对应 ``b"\\x00\\xf8\\xff\\x07"``（hex ``00f8ff07``）；
* ``span``：有符号样点最大值减最小值（上例 2047 - (-2048) = 4095）。

线件坏标识、非法长度/点数、截断、尾随或校验错时 ``end()`` 返回
``None``。无论成功还是拒件，``end()`` 都会消费当前这一帧缓冲，因此
同一个 Receiver 实例在拒件后无需复位即可继续 ``feed`` 下一卷并
再次 ``end()``（同一板/同一接收实例续收）。
"""

from __future__ import annotations

import struct
from typing import Optional, Tuple

from .volume import decode_volume


class Receiver:
    """累积实际交付字流并在卷界验真的接收端。"""

    def __init__(self) -> None:
        self._words: list[int] = []

    def feed(self, words) -> None:
        """接收一批实际交付的 u16 字（可任意分片、可重复调用）。"""
        for w in words:
            # 线字契约为 u16；归一化到 0..65535，非法值会在 end() 验真时
            # 因结构/CRC 不符而被拒绝。
            self._words.append(int(w) & 0xFFFF)

    def word_count(self) -> int:
        """当前已累积、尚未经 end() 结算的线字数（测试/调试用）。"""
        return len(self._words)

    def end(self) -> Optional[Tuple[bytes, int]]:
        """在卷界验真并返回 ``(样点原样字节, 极差)``；失败返回 ``None``。"""
        words = self._words
        # 消费本帧：拒件后同一实例可直接续收，无需 reset。
        self._words = []

        if not words:
            return None

        try:
            image = struct.pack("<%dH" % len(words), *words)
        except (struct.error, OverflowError, TypeError):
            return None

        decoded = decode_volume(image)
        if decoded is None:
            return None

        _n, sample_bytes, samples = decoded
        span = max(samples) - min(samples)
        return sample_bytes, span

    def reset(self) -> None:
        """显式清空累积字流（通常不需要：end() 已在结算后清帧）。"""
        self._words.clear()
