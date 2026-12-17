# 真机 capture 夹具

把真机 `tern capture` / `hc read` 的屏幕原文存成文件，回归测试直接读这里
（`tests/test_agentmsg.py:fixture()`），不再硬编码在测试方法里——
真机形态一变，改夹具即可，测试逻辑不动。

| 文件 | 来源 | 用途 |
|---|---|---|
| `claude_bypass.txt` | 2026-12-17 soak，claude 2.1.337，cap-final-A/B 尾部 | 正向白名单：bypass permissions 空闲输入框必须判 safe |
| `claude_auto.txt` | 同批，capG-auto 尾部 | 正向白名单：auto mode 空闲输入框必须判 safe |
| `whiptail_neutral.txt` | 4a-v2-capture-before.txt（事故样本） | 中性审批框：黑名单漏、白名单必须拦住 |
| `claude_trust_screen.txt` | claude 启动信任屏 | 白名单：审批屏不得判 safe |
| `devin_idle.txt` | tern capture window2 block 1683627180061 | devin 空闲输入框应识别 |
| `omp_blank.txt` | 0 字节 | 钉住「omp 原生形态 capture 恒 0 字节」这个前提（走进程证据） |

更新夹具时：只改对应 `.txt`，并在本表补一行来源（时间 + 从哪个 capture 裁的）。
