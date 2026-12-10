# strainburst

应变校准员用旧采集板提交复测数据卷的 Python 库：**短推也要读到完整原样**。

纯 Python 标准库实现，无需安装依赖（Python 3.9+，开发与核验环境为 3.11）。

## 业务契约（摘要）

- **源卷**（小端字节）：`SB01` + `u16` 点数 `N`（1..32768）+ `N` 个
  `i16` 样点（−2048..2047）+ 覆盖此前全部字节的 `u32 CRC32`。
- **线格式**：源卷字节按小端每 2 字节组成一个 u16 线字，线字总数 `N+5`
  （≤ `N+64`）。完整公布见 [`LINE_FORMAT.md`](LINE_FORMAT.md)。
- **`strainburst.send(chunks, link)`**：单遍读取每片 ≤4096B 的 bytes
  分片、忽略空片；坏头/非法点数或样值/截断/尾随/CRC 错返回 `None` 且
  零 push；好卷返回点数 `N`，并按 `link` 读数从短推前缀中断点续发。
- **`link.status()`** 返回 `(累计实收字数 mod 256, 末个实收 u16 字)`，
  初值任意；**`link.push(words)`** 接受 1..4095 个 u16 字、只交付前缀并
  返回交付后读数；零收时两项不变。`N=32768` 在合规短推（每卷至多两次
  未收齐）下 ≤12 次 push 交齐。
- **`Receiver()`** 只经 `feed(words)` 接收实际交付字流（分片边界无关）；
  `end()` 在卷界验真，成功返回 `(按序小端 i16 原样 bytes, 有符号最大值−最小值)`，
  线件坏标识/非法长度/截断/尾随/校验错返回 `None`；同一实例拒后可续收，
  无需复位。题例 −2048、2047 读回 `00f8ff07`、极差 `4095`。

## 快速使用

```python
from strainburst import send, Receiver, Link, build_volume

# 造一卷复测数据（demo/核验中也可用真实 chunks）
volume = build_volume([-2048, 2047])
chunks = [volume[i:i + 4096] for i in range(0, len(volume), 4096)]

rx = Receiver()
link = Link(tap=rx.feed)          # 参考链路；真实板只需实现 status/push
n = send(chunks, link)            # -> 2
sample_bytes, span = rx.end()     # -> (b"\x00\xf8\xff\x07", 4095)
print(sample_bytes.hex(), span)  # 00f8ff07 4095
```

对任意符合契约的 `link`（包括自带短推脚本的板端双件），`send` 都只依赖
`status()`/`push()` 鸭子接口；`strainburst.Link` 与
`ScriptedShortPolicy` 仅作为可编排短推的参考实现与测试工具。

## 运行核验与演示

```bash
python3 -B verify.py   # 20 组检查：契约/拒件零 push/短推矩阵+fuzz/Receiver/同板续收/清单/demo 子进程；失败退出非零
python3 -B demo.py     # 终端实演拒件、短推（含 32768 点 ≤12 push）、同板同实例续收读回
```

Pointwise 运行清单见 [`.pointwise-runtime.json`](.pointwise-runtime.json)：

```json
{ "version": 1, "kind": "cli", "setup": [],
  "verify": ["python3", "-B", "verify.py"],
  "demo": ["python3", "-B", "demo.py"] }
```

`setup` 为空表示无安装步骤（仅用标准库）。

## 目录

```
strainburst/
  __init__.py    公开导出
  volume.py      源卷格式、CRC32、编解码与共用验真
  sender.py      send() 单遍读取 + 验真 + 短推确认续发
  receiver.py    Receiver.feed/end
  link.py        参考 Link / ScriptedShortPolicy（演示与核验）
verify.py        单一核验入口（unittest，失败非零）
demo.py          业务场景实演
LINE_FORMAT.md   线格式公布（含布局、读数恢复、错误分类、题例）
```
