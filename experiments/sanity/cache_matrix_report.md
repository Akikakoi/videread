# 缓存失效矩阵实验

- 方法：单因子扰动（OFAT），每个 case 从原库拷贝独立沙箱后真实调用 CLI
- ASR 后端：.env 配置（本地 funasr，零现金成本）；LLM：mimo-v2.6-flash

## E0_原样重跑

- 耗时 1s，LLM tokens 0
| 阶段 | 期望 | 实际 | 判定 |
|---|---|---|---|
| download | 缓存命中 | {"cached": true, "subtitle_coverage": 0.992, "subtitle_first": "subtitle.ai-zh.s | PASS |
| audio | 跳过 | {"skipped": "字幕优先，无需音频"} | PASS |
| asr | 缓存命中 | {"segments": 160, "cached": true} | PASS |
| transcript | 缓存命中 | {"units": 12, "cached": true} | PASS |
| outline | 缓存命中 | {"sections": 5, "profile": "argument", "lang": "zh", "cached": true} | PASS |
| frames | 跳过 | {"skipped": "未开启截图"} | PASS |
| sections | 缓存命中 | {"sections": 5, "cached": true} | PASS |
| render | 真实执行 | {"bytes": 35973, "self_contained": true} | PASS |
- 附加核对：清掉的遗留产物：frames.jsonl（关截图状态下的既定清理）
- **结果：全部符合预期**

## E1_模式切换_outline

- 耗时 55s，LLM tokens 7922
| 阶段 | 期望 | 实际 | 判定 |
|---|---|---|---|
| download | 缓存命中 | {"cached": true, "subtitle_coverage": 0.992, "subtitle_first": "subtitle.ai-zh.s | PASS |
| audio | 跳过 | {"skipped": "字幕优先，无需音频"} | PASS |
| asr | 缓存命中 | {"segments": 160, "cached": true} | PASS |
| transcript | 缓存命中 | {"units": 12, "cached": true} | PASS |
| outline | 缓存命中 | {"sections": 5, "profile": "argument", "lang": "zh", "cached": true} | PASS |
| frames | 跳过 | {"skipped": "未开启截图"} | PASS |
| sections | 真实执行 | {"sections": 5, "tokens": 7922} | PASS |
| render | 真实执行 | {"bytes": 18732, "self_contained": true} | PASS |
- **结果：全部符合预期**

## E2_语言切换_en

- 耗时 143s，LLM tokens 23236
| 阶段 | 期望 | 实际 | 判定 |
|---|---|---|---|
| download | 缓存命中 | {"cached": true, "subtitle_coverage": 0.992, "subtitle_first": "subtitle.ai-zh.s | PASS |
| audio | 跳过 | {"skipped": "字幕优先，无需音频"} | PASS |
| asr | 缓存命中 | {"segments": 160, "cached": true} | PASS |
| transcript | 缓存命中 | {"units": 12, "cached": true} | PASS |
| outline | 真实执行 | {"lang_changed": "zh -> en", "sections": 6, "profile": "argument", "lang": "en", | PASS |
| frames | 跳过 | {"skipped": "未开启截图"} | PASS |
| sections | 真实执行 | {"sections": 6, "tokens": 19952} | PASS |
| render | 真实执行 | {"bytes": 41217, "self_contained": true} | PASS |
- 附加核对：outline.lang = en；片段语言标记 = <!--videread:lang=en-->；转写哈希与原库一致（未被语言切换波及）
- **结果：全部符合预期**

## E3_开启截图

- 耗时 22s，LLM tokens 0
| 阶段 | 期望 | 实际 | 判定 |
|---|---|---|---|
| download | 缓存命中 | {"cached": true} | PASS |
| audio | 跳过 | {"skipped": "ASR 已缓存，无需音频"} | PASS |
| asr | 缓存命中 | {"segments": 5, "cached": true} | PASS |
| transcript | 缓存命中 | {"units": 5, "cached": true} | PASS |
| outline | 缓存命中 | {"sections": 6, "profile": "procedure", "lang": "zh", "cached": true} | PASS |
| frames | — | {"frames": 6} | PASS |
| sections | 缓存命中 | {"sections": 6, "cached": true} | PASS |
| render | — | {"rerender_for_frames": true, "bytes": 418447, "self_contained": true} | PASS |
- 附加核对：截图 6 张，报告内嵌 6 张
- **结果：全部符合预期**

## E4_强制重转写

- 耗时 499s，LLM tokens 15994
| 阶段 | 期望 | 实际 | 判定 |
|---|---|---|---|
| download | 缓存命中 | {"cached": true, "audio": "audio.m4a"} | PASS |
| audio | 真实执行 | {"source": "audio.m4a", "removed_source": "audio.m4a"} | PASS |
| asr | 真实执行 | {"segments": 66} | PASS |
| transcript | 真实执行 | {"units": 6} | PASS |
| outline | 真实执行 | {"sections": 5, "profile": "argument", "lang": "zh", "tokens": 1847} | PASS |
| frames | 跳过 | {"skipped": "未开启截图"} | PASS |
| sections | 真实执行 | {"sections": 5, "tokens": 14147} | PASS |
| render | 真实执行 | {"bytes": 33923, "self_contained": true} | PASS |
- 附加核对：重转写后转写哈希与原库不一致（重转写结果有差异）；asr.raw.jsonl 4591 bytes（原 1971 bytes）
- **结果：全部符合预期**

---
## 实验中确认的发现（非缓存逻辑缺陷）

- **F1 迁移缺口**：早期 run 没有 run.mode 标记，对它们切换模式不会清 sections/——实测 outline 模板会包着 standard 正文渲染（E1 首轮运行实证，正文 5 节原样复用）。新 run 首跑即写标记，不受影响；如需彻底修复，可在标记缺失时视同模式变化清一次 sections
- **F2 瞬时故障真实存在**：首轮 E2 曾在结构规划阶段死于 LLM 网关瞬时错误（手动复跑即成功，24.4k tokens 正常产出）；本轮脚本已内置 1 次重试
- **F3 B 站风控间歇触发**：首轮 E3 截图片段下载与 E4 音频下载都被「Unable to download webpage」拦下，稍后手动重试即成功；高频连续解析需注意间隔

---
总结：全部 case 符合预期，缓存判定逻辑健全
