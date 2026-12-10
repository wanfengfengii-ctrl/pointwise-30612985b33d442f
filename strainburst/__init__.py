"""strainburst —— 应变校准复测数据卷的发送与接收库。

公开接口
--------
``send(chunks, link)``
    单遍读取 <=4096B 的 bytes 分片源卷，验真后经 ``link`` 以 u16 线字
    短推友好地发往旧采集板链路；好卷返回点数，坏卷返回 None 且零 push。

``Receiver``
    只通过 ``feed(words)`` 接收实际交付字流；``end()`` 在卷界验真，
    成功返回 ``(按序小端 i16 样点原样 bytes, 有符号最大值-最小值)``，
    失败返回 None；拒后同一实例可续收。

参考链路见 :mod:`strainburst.link`（``Link`` / ``ScriptedShortPolicy``），
仅用于演示与核验；``send`` 接受任何实现 ``status()/push()`` 契约的对象。

线格式（u16 字流 = 源卷字节小端两两成字）的完整公布见仓库
``LINE_FORMAT.md``。
"""

from __future__ import annotations

from .link import Link, ScriptedShortPolicy
from .receiver import Receiver
from .sender import send
from .volume import (
    CHUNK_BYTES_MAX,
    MAGIC,
    MAX_POINTS,
    MIN_POINTS,
    PUSH_WORDS_MAX,
    SAMPLE_MAX,
    SAMPLE_MIN,
    build_volume,
    bytes_to_words,
    crc32,
    decode_volume,
    volume_word_count,
    words_to_bytes,
)

__version__ = "1.0.0"

__all__ = [
    "send",
    "Receiver",
    "Link",
    "ScriptedShortPolicy",
    "build_volume",
    "decode_volume",
    "bytes_to_words",
    "words_to_bytes",
    "volume_word_count",
    "crc32",
    "MAGIC",
    "MIN_POINTS",
    "MAX_POINTS",
    "SAMPLE_MIN",
    "SAMPLE_MAX",
    "PUSH_WORDS_MAX",
    "CHUNK_BYTES_MAX",
    "__version__",
]
