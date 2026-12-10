"""符合题面契约的参考 ``link`` 实现（测试/演示用）。

业务库 ``strainburst.send`` 只依赖鸭子类型接口：

* ``status() -> (累计实收字数 mod 256, 末个实收 u16 字)``，初值任意；
* ``push(words) -> 读数元组``：接受 1..4095 个 u16 字，只交付所给
  字批的一个前缀，并返回交付后的读数；零收时两项读数不变。

``Link`` 额外提供：

* ``policy``：按“第几次 push、本批 words”决定本次交付前缀长度的回调，
  缺省全量交付；可用来精确编排零收、任意长度短推；
* ``tap``：若设置为可调用对象，每次实际交付的前缀会原样
  ``tap(prefix_words)`` 出去——演示/核验中把它接成 ``Receiver.feed``，
  即可还原“Receiver 只收到实际交付字流”的真实接线；
* ``push_count`` / ``status_calls`` 计数，供核验断言 push 次数与
  “坏卷零 push”。

同一 ``Link`` 实例可跨多卷复用（同一块旧板），累计计数持续增长、
初值可任意指定，正对应“同一板和接收实例拒后可续收”。
"""

from __future__ import annotations

from typing import Callable, Optional, Sequence, Tuple

from .volume import PUSH_WORDS_MAX, status_pair

Reading = Tuple[int, int]
Policy = Callable[[int, Sequence[int]], int]


def full_policy(call_index: int, words: Sequence[int]) -> int:
    """全量交付策略。"""
    return len(words)


class Link:
    """可编排短推行为的合规链路双件。"""

    def __init__(
        self,
        count_initial: int = 0,
        last_initial: int = 0,
        policy: Optional[Policy] = None,
        tap: Optional[Callable[[list[int]], None]] = None,
    ) -> None:
        # 内部保留完整累计计数；对外只暴露 mod 256 读数。初值任意。
        self._count_total = int(count_initial)
        self._last = int(last_initial) & 0xFFFF
        self.policy: Policy = policy or full_policy
        self.tap = tap

        self.push_count: int = 0
        self.status_calls: int = 0
        #: 每次 push 实际交付的前缀（按调用顺序拼接即真实线流）。
        self.delivered: list[list[int]] = []
        #: 每次 push 交出的完整批次（核验批长 <=4095 等）。
        self.offered: list[list[int]] = []

    def status(self) -> Reading:
        self.status_calls += 1
        return (self._count_total & 0xFF, self._last & 0xFFFF)

    def push(self, words: Sequence[int]) -> Reading:
        words = list(words)
        n = len(words)
        if not (1 <= n <= PUSH_WORDS_MAX):
            raise ValueError(f"link.push 只接受 1..{PUSH_WORDS_MAX} 个字，收到 {n}")
        for w in words:
            if not (0 <= int(w) <= 0xFFFF):
                raise ValueError(f"link.push 收到非 u16 字: {w!r}")

        call_index = self.push_count
        self.push_count += 1
        self.offered.append(words)

        d = int(self.policy(call_index, words))
        if d < 0:
            d = 0
        elif d > n:
            d = n

        prefix = words[:d]
        self.delivered.append(prefix)

        if d > 0:
            # 零收（d==0）时两项保持不变——题面契约。
            self._count_total += d
            self._last = prefix[-1]

        if self.tap is not None and prefix:
            self.tap(prefix)

        return status_pair(self._count_total, self._last)

    # -- 便于测试/演示的辅助 -------------------------------------------------

    def delivered_words(self) -> list[int]:
        """所有实际交付前缀按序拼接的完整字流。"""
        out: list[int] = []
        for prefix in self.delivered:
            out.extend(prefix)
        return out


class ScriptedShortPolicy:
    """按调用序号编排“短推截长”的策略。

    ``cuts`` 是一个序列：第 i 次 push 交付
    ``min(cuts[i], len(words))`` 个字；超出序列后的调用全量交付。
    用 ``None`` 表示该次全量。要模拟“每卷至多两次未收齐”，
    只需让一个卷的调用序列里至多两个 cut 小于当批长度。
    """

    def __init__(self, cuts: Sequence[Optional[int]]) -> None:
        self.cuts = list(cuts)

    def __call__(self, call_index: int, words: Sequence[int]) -> int:
        if call_index >= len(self.cuts) or self.cuts[call_index] is None:
            return len(words)
        return min(int(self.cuts[call_index]), len(words))
