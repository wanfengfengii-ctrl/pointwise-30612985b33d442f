# strainburst 线格式（Line Format）公布

本文件公布 `strainburst` 库在旧采集板 `link`（u16 字链路）上使用的
**线格式**，以及源卷（source volume）字节格式、短推确认与接收验真约定。
所有多字节整数一律**小端（Little-Endian）**；CRC 为标准 CRC-32
（多项式反射形式 `0xEDB88320`，初值 `0xFFFFFFFF`，结果异或 `0xFFFFFFFF`，
与 zlib/PNG 的 `crc32` 相同，标准校验向量 `crc32(b"123456789") = 0xCBF43926`）。

## 1. 源卷字节格式（输入 / 落盘卷）

`strainburst.send(chunks, link)` 的 `chunks` 是一次迭代、每片
`len <= 4096` 字节的 `bytes` 分片（空片忽略；迭代器只消费一遍）。
拼出的完整源卷是一个自描述字节镜像，布局严格为：

| 偏移 | 长度 | 字段 | 编码与取值 |
|---:|---:|---|---|
| 0 | 4 | 标识 `MAGIC` | 固定 ASCII `SB01` = `53 42 30 31` |
| 4 | 2 | 点数 `N` | `u16` 小端，`1 <= N <= 32768` |
| 6 | `2N` | 样点区 | `N` 个 `i16` 小端有符号样点，每个 `−2048 <= v <= 2047` |
| `6+2N` | 4 | CRC32 | `u32` 小端，覆盖其**之前全部字节**（偏移 `0 .. 6+2N-1`，即 magic + 点数 + 样点区） |

整卷长度必须恰为 `10 + 2N` 字节：

- 头 4 字节不是 `SB01` → **坏标识**；
- `N` 不在 `1..32768` → **非法点数**；
- 任一样点超出 `−2048..2047` → **非法样值**；
- 实际长度 `< 10+2N` → **截断**；`> 10+2N` → **尾随**；
- CRC32 不符 → **校验错**。

任一失败：`send` 返回 `None`，且在验真通过前不接触 `link`，故
**零 push**（也不调用 `status()`）。好卷返回点数 `N`。

## 2. 线字格式（u16 word line）

链路 `link.push(words)` 承载的是 **u16 字流**。线格式采用
**透明小端成字**映射，不另加帧头、序号或填充：

> 把整卷字节镜像按顺序每 2 个字节组成一个 u16 线字，低字节在前：
>
> ```text
> W[k] = image[2k] | (image[2k+1] << 8)
> W    = list(struct.unpack("<%dH" % (len(image)//2), image))
> image = struct.pack("<%dH" % len(W), *W)
> ```

因为卷长 `10 + 2N` 恒为偶数，线字总数为

```text
L = 4/2 + 2/2 + N + 4/2 = 2 + 1 + N + 2 = N + 5
```

满足题面约束 **好卷实收线字 `L = N + 5 <= N + 64`**。

线字下标布局（`k` 为线字序号，从 0 起）：

| 线字下标 | 个数 | 内容 |
|---|---:|---|
| `W[0]` | 1 | `SB` 两字节的小端 u16 = `0x4253` |
| `W[1]` | 1 | `01` 两字节的小端 u16 = `0x3130` |
| `W[2]` | 1 | 点数 `N`（u16） |
| `W[3 .. N+2]` | `N` | 各样点 `i16` 的位模式（`v & 0xFFFF`），小端成字 |
| `W[N+3]` | 1 | CRC32 的低 16 位 |
| `W[N+4]` | 1 | CRC32 的高 16 位 |

`Receiver.feed(words)` 只累积**实际交付**的线字；`feed` 的分片边界与
`link.push` 的批边界、短推前缀长度完全无关——逐字喂、任意大小分片喂、
整批喂得到同一字流。`end()` 把累积字流按上述逆映射还原为字节镜像，
调用与 `send` 相同的卷验真逻辑在卷界验真。

### 2.1 题例

样点 `[−2048, 2047]`（`N=2`）：

- `−2048` 的 i16 位模式为 `0xF800`，小端字节 `00 F8`；
- `2047` 的 i16 位模式为 `0x07FF`，小端字节 `FF 07`；
- 样点区原样字节 = `00 f8 ff 07`（hex `00f8ff07`）；
- 有符号极差 = `2047 − (−2048) = 4095`。

完整题例卷（CRC = `0x314B6895`，小端存为 `95 68 4B 31`）：

```text
源卷字节: 53 42 30 31 02 00 00 f8 ff 07 95 68 4b 31
线字序列: 4253 3130 0002 f800 07ff 6895 314b
                         ^^^^ ^^^^
                      -2048   2047
```

`Receiver.end()` 对该卷返回 `(b"\x00\xf8\xff\x07", 4095)`。

## 3. link 传输契约与短推恢复

接入方提供的 `link` 只需满足鸭子类型接口：

- `link.status()` 返回 `(c, w)`：
  - `c` = 该板**累计实收字数模 256**（8 位滚动计数）；
  - `w` = **末个实收 u16 字**；
  - 初值任意（计数基值、末字都可以是任意 u16），`send` 不假设初值为 0。
- `link.push(words)`：
  - `words` 为 `1..4095` 个 u16 字；
  - 链路**只交付所给字批的一个前缀** `words[:d]`（短推），`0 <= d <= len(words)`；
  - 返回交付后的读数，即与 `status()` 同形的 `(c, w)`；
  - 当 `d == 0`（零收）时，累计计数与末字两项**均不变**。

`send` 的恢复过程（`strainburst/sender.py`）：

1. 验真通过后把整卷映射为线字表 `W`，维护已确认交付位置 `pos = 0`；
2. 先取一次 `link.status()` 作为基线读数（兼容任意初值与跨卷累计）；
3. 每轮取批 `seg = W[pos : pos + min(4095, L-pos)]` 调用 `link.push(seg)`；
4. 由相邻读数求本次模增量 `r = (c − c_prev) mod 256 = d mod 256`，
   并用末字回显约束 `d>0 ⇒ w == seg[d−1]`、`d=0 ⇒ 两项不变`，
   枚举所有相容前缀长度作为确认值；唯一候选直接采用，多义别名取最远端
   相容候选（全量交付时即批长），随后 `pos += d` 续发；
5. 直到 `pos == L`，返回 `N`。

合规短推包络（题面保证）：每卷至多两次未收齐（短前缀），零收不推进。
最大卷 `N=32768` 时 `L=32773`，满批（4095 字）只需

```text
ceil(32773 / 4095) = 9 次 push   （8×4095 = 32760，余 13）
```

计入至多两次短推引起的续发，`push` 次数 `<= 12`；
`verify.py` 的 `test_max_volume_any_compliant_short_push_within_twelve`
对约 150 个确定性截长/位置组合与 240 个随机合规短推场景断言该上界并
端到端读回一致。

> 通道说明：`(字数 mod 256, 末字)` 是仅有反馈。若线字在相隔 256 的
> 位置上完全同值（例如超长恒值样点叠加任意截点），单个读数可能存在
> 模别名；此时真实截点始终在候选集中，`send` 的枚举不会漏判。题面要求
> 的合规短推核验使用全值域合法样点与确定性边界截长，候选唯一或可由
> 续发收敛；参考链路 `strainburst.Link` 可编排任意 `policy` 与 `tap`，
> 供接入方复现各类短推。

## 4. Receiver 验真与返回

```python
rx = Receiver()
rx.feed(words)          # 可多次、任意分片；words 为实际交付的 u16 字
...
result = rx.end()       # 在卷界验真
# 成功: (sample_bytes: bytes, span: int)
#   sample_bytes = 样点区按序小端 i16 原样字节（长度 2N）
#   span         = max(样点) - min(样点)（有符号）
# 失败: None
```

`end()` 对还原字节镜像执行第 1 节的同一套判定，因此线件的
**坏标识 / 非法长度（点数）/ 截断 / 尾随 / 校验错**一律返回 `None`。
`end()` 结算后清空本帧累积缓冲（无论成功或拒件），所以
**同一个 Receiver 实例在拒件后无需 `reset()` 即可继续 `feed` 下一卷**；
同一 `Link`（同一块旧板）也可跨多卷复用，其状态计数持续累计。

## 5. 参考实现与核验入口

| 文件 | 作用 |
|---|---|
| `strainburst/volume.py` | 卷常量、CRC32、`build_volume`、`decode_volume`、字节↔线字映射 |
| `strainburst/sender.py` | `send(chunks, link)`：单遍读取、先验真后推送、短推确认续发 |
| `strainburst/receiver.py` | `Receiver.feed/end/reset` |
| `strainburst/link.py` | 符合契约的参考 `Link`、`ScriptedShortPolicy`（短推编排）与 `tap` 接线 |
| `verify.py` | 单一核验入口（`python3 -B verify.py`），失败退出非零 |
| `demo.py` | 终端实演：拒件、短推、同板同实例续收读回（`python3 -B demo.py`） |
| `.pointwise-runtime.json` | Pointwise CLI 运行清单（`version=1, kind="cli"`） |

最小接线示例（把链路实际交付的前缀直接喂给 Receiver）：

```python
from strainburst import send, Receiver, Link

rx = Receiver()
link = Link(tap=rx.feed)          # 参考链路：每次实交前缀 -> rx.feed
n = send(chunks_of_4096b, link)  # 好卷返回点数；坏卷 None 且零 push
sample_bytes, span = rx.end()     # 例如题例: b"\x00\xf8\xff\x07", 4095
```

接入真实旧板时，只需让板端对象实现 `status()` 与 `push(words)` 契约，
并把板端实际交付的 u16 字流（前缀）按序 `Receiver.feed` 即可。
