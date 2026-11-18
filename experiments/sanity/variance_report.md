# 采样方差实验（同一视频 / 同一 prompt × 3 遍）

- 模型 mimo-v2.6-flash；与消融实验同一套 judge 与清洗，温度取网关默认
- 样本：BV1Nrn86JEou-dfd6a622、BV1PznU6YEZE-21ea7f4f；成功 45，失败 0

## BV1Nrn86JEou-dfd6a622

| 维度 | 均值 | 标准差 | 最小 | 最大 | 极差 |
|---|---|---|---|---|---|
| faithfulness | 4.19 | 0.50 | 3 | 5 | 2 |
| grounding | 4.57 | 0.58 | 3 | 5 | 2 |
| style | 4.52 | 0.59 | 3 | 5 | 2 |
| 字数 | 482 | 80 | 303 | 662 | 359 |
| 来源绑定数 | 3.7 | 1.5 | 1 | 7 | 6 |

不稳定节（任一维度 3 遍极差 ≥ 2）：1/7

- `s4` grounding 极差 2，style 极差 2；judge 批注示例：遗漏转写末尾'终端毁伤机制完全不同'这一最根本原因结论，及'连音速都达不到'等限定

## BV1PznU6YEZE-21ea7f4f

| 维度 | 均值 | 标准差 | 最小 | 最大 | 极差 |
|---|---|---|---|---|---|
| faithfulness | 4.67 | 0.47 | 4 | 5 | 1 |
| grounding | 4.71 | 0.45 | 4 | 5 | 1 |
| style | 4.92 | 0.28 | 4 | 5 | 1 |
| 字数 | 710 | 236 | 361 | 1229 | 868 |
| 来源绑定数 | 4.9 | 1.6 | 2 | 9 | 7 |

不稳定节（任一维度 3 遍极差 ≥ 2）：0/8


## 与消融实验 baseline 的横向对照

| run | 维度 | 消融 baseline 均分 | 本次 3 遍均分 |
|---|---|---|---|
| BV1Nrn86JEou… | faithfulness | 4.29 | 4.19 |
| BV1Nrn86JEou… | grounding | 4.43 | 4.57 |
| BV1Nrn86JEou… | style | 5.00 | 4.52 |
| BV1PznU6YEZE… | faithfulness | 4.75 | 4.67 |
| BV1PznU6YEZE… | grounding | 4.50 | 4.71 |
| BV1PznU6YEZE… | style | 5.00 | 4.92 |

