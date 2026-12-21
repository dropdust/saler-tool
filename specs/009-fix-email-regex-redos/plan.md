# Implementation Plan: 修复联系方式抽取正则灾难性回溯导致挖掘任务卡死

**Branch**: `009-fix-email-regex-redos` | **Date**: 2026-12-21 | **Spec**: [spec.md](./spec.md)

## Summary

把 `backend/src/saler/core/leads/extractor.py` 中的 `EMAIL_RE` 改为带后行边界、标签式域名的低回溯正则；把 `OBS_AT` / `OBS_DOT` 的 `\s*` 前缀改为「后行断言 + 占有量词」，消除二次方回溯。补充对抗性性能单测与行为回归测试。

## 根因

- 旧：`EMAIL_RE = [A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}`。域名字符类包含点号且后面还要求 `\.[A-Za-z]{2,}`，在长文本/大量点号时回溯爆炸；叠加无边界导致每个起始位置重复扫描，1.5MB 文本可占满单核数分钟，阻塞 asyncio 事件循环（/health 超时），对账将任务收口为 interrupted。
- 旧：`OBS_AT` / `OBS_DOT` 以 `\s*` 开头，遇到长空白串时每个起始位置都贪婪扫描一遍，呈二次方耗时（实测 4 万空格约 8s）。
- 证据：`/tmp/saler-stacks.txt` 主线程停在 `extractor.py:182`。

## 技术方案

1. `EMAIL_RE`：
   ```python
   EMAIL_RE = re.compile(
       r"(?<![A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}"
   )
   ```
   - 后行断言保证同一 token 只尝试一次；域名改为逐标签结构（标签不含点，消除歧义回溯）。
2. `OBS_AT` / `OBS_DOT`：
   ```python
   OBS_AT = re.compile(r"(?<!\s)\s*+(?:\(at\)|\[at\]|\{at\})\s*+", re.IGNORECASE)
   OBS_DOT = re.compile(r"(?<!\s)\s*+(?:\(dot\)|\[dot\]|\{dot\})\s*+", re.IGNORECASE)
   ```
   - `(?<!\s)` 使匹配器只在非空白起点尝试一次；占有量词避免回溯。
3. 复核其余抽取正则（`MAILTO_RE`、`TEL_RE`、`INTL_PHONE_RE`、`JS_*_RE`、社媒正则）均带字面前缀或有界量词，实测 36KB 文本 2ms，保持不动。

## 验证

- 新增/扩展 `backend/tests/unit/test_extractor.py`：
  - 1.5MB 对抗性输入（`a`*N、`a.`*N、长 local+`@`+`a.`*N、空白*N）耗时 ≤ 2s；
  - 正常邮箱 / 句末句号 / 反混淆 / 无效域名回归。
- 运行 `pytest tests/unit/test_extractor.py` 与全量 `tests/unit`。
- 重启 saler-tool 服务后 `jobs continue 15`，确认越过此前卡点继续推进。
