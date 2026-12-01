# WgIme 总体架构文档

> 版本：2026-12-01　范围：全仓库两条实现线（C# 版 / 纯 Python 版）；TSF spike 已放弃，见 §5。
> 定位：**跨实现**的架构总览。单一实现的行为细节见 `docs/WGIME_技术文档.md`（C# 版 §12 也概述了 Python 版）、
> `docs/WGIME_CHAT_技术文档.md`、`docs/WGIME_插件规范.md`、`docs/WGIME_窗体设计语言.md`；
> 维护者约束与踩坑规则见 `AGENTS.md` / `AGENTS-DETAIL.md`。

## 1. 系统全景

WgIme 是一个**免安装、免注册、单文件分发的覆盖层（overlay）中文输入法**，同时每个分发文件内置
第二种运行形态：**托盘工具箱**（原 WgTray，2026-09 收敛为 `config.txt mode = ime|tray` 运行模式）。

```
                        ┌──────────────────────── 用户 ────────────────────────┐
                        │  键盘输入        托盘菜单          config/tools/插件   │
                        └──────┬──────────────┬──────────────────┬─────────────┘
                               │              │                  │
              ┌────────────────▼──────────────▼──────────────────▼─────────────┐
              │                    WgIme 单文件分发（三选一，功能对齐）           │
              │  ┌──────────────┐  ┌──────────────┐  ┌──────────────────────┐  │
              │  │ wgime.bat    │  │ WgIme.ps1    │  │ wgime-py.py (纯 Py)  │  │
              │  │ cmd引导+内嵌  │  │ PS引导+内嵌   │  │ 单文件, 内嵌模块+    │  │
              │  │ C#+瘦DLL+码表 │  │ 完整DLL+码表  │  │ 第三方zip, 零.NET    │  │
              │  │  ~3.4MB      │  │  ~38MB       │  │  ~587KB              │  │
              │  └──────┬───────┘  └──────┬───────┘  └──────────┬───────────┘  │
              └─────────┼─────────────────┼─────────────────────┼──────────────┘
                        │        共享架构（同一套设计契约）        │
        ┌───────────────▼─────────────────────────────────────────▼────────────┐
        │  键盘钩子 → 编码缓冲 → 候选管线（词典/简拼/模糊音/整句/启动器）          │
        │  → 候选条渲染 → 上屏注入（SendInput Unicode / 剪贴板 / per-app 覆盖）    │
        └───────────────┬──────────────────────────────────────────┬───────────┘
                        │                                          │
        ┌───────────────▼───────────┐              ┌───────────────▼───────────┐
        │  词典数据层                 │              │  扩展层                     │
        │  内嵌码表+目录txt+导入+用户词 │              │  应用启动器/工具箱/插件/     │
        │  +词频/联想/二进制缓存        │              │  内置工具(剪贴板/便签/取色/  │
        │                            │              │  网络工具/计算器) + 语音输入  │
        └────────────────────────────┘              └────────────────────────────┘

        （TSF 系统级输入法路线已于 2026-12-01 放弃，spike 代码已删，见 §5）
```

### 三种分发形态对比

| 形态 | 载体 | 运行时 | 载荷机制 | 适用场景 |
|---|---|---|---|---|
| `wgime.bat` | cmd→PowerShell 5.1 引导 | .NET Framework 4.x | 内嵌 C# 源码 + **瘦 DLL**（纯 WordBoard，~550KB）+ `###WGIME_DATA###` 码表数据块；首选加载 DLL，失败回退内存编译 | 双击即用；杀软对"内嵌源码+内存编译"误报面较大 |
| `WgIme.ps1` | `powershell -File` | .NET Framework 4.x | 内嵌 base64 **完整 DLL**（含码表常量 + WgImeLauncher + deflate trailer，~28MB）；命令行无 `Add-Type`/`.dll` 明文 | 规避 EDR 对"隐藏 PowerShell 加载 DLL"命令行的告警（公司机） |
| `wgime-py.py` | Python 3.12+ | CPython 标准库 ctypes + tkinter | 单文件内嵌全部模块源码 + 第三方包 zip（pystray/pypdf/six），运行时解到 `%LOCALAPPDATA%\wgime-py\site` 后 zipimport | 零 .NET、零 pip 依赖；功能与 C# 对齐且部分更优（词频三因子、语音、密码框自动英文等） |

两版 C# 共用同一份 C# 源码（真身在 `wgime.bat` 的 `$cs` here-string），由 `TrayMode` 静态标志区分运行模式；
Python 版由 `main.is_tray_mode()` 分支同样处理。

## 2. 分层架构

### 2.1 输入链路（覆盖层核心）

```
物理键盘
   │  SetWindowsHookExW(WH_KEYBOARD_LL)          [C#: KeyBordHook / Py: hook.py]
   ▼
事件队列 ──（钩子线程只入队，主线程 poll 消费；LLKHF_INJECTED 自注入放行防回环）
   ▼
状态机 / 键分派                                 [C#: WordBoard / Py: main.handle()]
   │  模式机: 0混合 1拼音 2五笔 3词典 (+4语音 Py 独有)
   │  吞键次序: 数字选词 → 退格/取消/回车/空格/翻页 → 以词定字 → 全角标点 → Shift透传 → 裸字母入码
   ▼
候选管线                                       [C#: ShowCharatar / Py: engine.candidates + main.refresh]
   │  ① 词典精确/前缀（有序键数组二分）  ② 简拼 acro   ③ 模糊音变体
   │  ④ 扩展候选: rq/sj/xq 动态 / 应用启动器 / 自定义短语 / 五笔 z 通配 / v 模式金额
   │  ⑤ 整句连打: 前缀音节格 + Viterbi（词频一元句子模型）
   │  ⑥ 排序: 语料先验 word_freq + 学习词频 fb×learnk + 近期热度 recent×recentk (Py 版; C# 仅 fb)
   │        + LastPick 上次选择置顶
   ▼
候选条渲染                                     [C#: BarLabel GDI+ / Py: bar.py tkinter Canvas]
   │  无边框置顶不抢焦点; 光标跟随(UIA 三级回退 / Py 版独立 Caret Helper 子进程);
   │  宽度封顶 880px 逐档截断; 彩色 emoji 走内嵌 PNG
   ▼
上屏注入                                       [C#: WordBoard.Send / Py: win.inject]
   │  默认: SendInput KEYEVENTF_UNICODE 逐字符注入（发送队列化, 代理对 4 事件）
   │  回退: 剪贴板粘贴(链式捕获/代际守卫恢复) / SendKeys
   │  per-app 覆盖: pastemode.txt; Qt 陈旧标点修复 keyfix (C# 'X'+BKSP / Py U+200B+BKSP)
   ▼
学习反馈: 词频/LastPick/联想/自动造词(90s 内连续选字) → %LOCALAPPDATA%\wgime[-py]\*.txt
```

### 2.2 词典数据管线

```
数据源（叠加优先级低→高）
  内嵌码表(全单字: 拼音 26,719 / 五笔 17,366) → 目录 py/wb/ec.txt → import_*.txt
  → userwords.txt（用户词, 双注册拼音+五笔构词码） → 运行时词频/LastPick（只影响排序）
        │
        ▼  ParseDict/parse_dict（utf-8-sig→gb18030→gbk 回退; 打包单字拆分）
派生索引：BuildSorted(有序键数组) / BuildCharPy / BuildAcro(简拼) / BuildCharWb /
          BuildRevWb(反查五笔, 后台惰性构建) / ce 反查(en-freq.txt 常用度过滤)
        │
        ▼  原子交换: C# ApplySwap(lock+DictLock) / Py Engine 后台线程构建后整体替换
        ▼  缓存: C# wgime.mb (WGMB4, MD5 失效, deflate 批量块) / Py dict-cache.pkl (CACHE_VER=5, 签名+侧车.sig)
```

### 2.3 线程模型

| 线程 | C# 版 | Python 版 |
|---|---|---|
| 主线程 | PowerShell -STA：消息循环/钩子回调/窗体/托盘/SendKeys | tkinter mainloop：`root.after(8ms, poll)` 消费钩子事件队列 |
| 钩子线程 | 同主线程（低级钩子挂在消息循环） | 独立线程，**只入队** `hook.EVENTS`，绝不碰 UI |
| 词典构建 | 后台 Task + `DictLock` 串行化，`DictsReady` 标志 | 后台线程，`Engine` join 后才 `set_active(starton)` |
| 辅助子进程 | — | Caret Helper / 密码框 UIA Helper / whisper·sherpa 常驻 ASR 助手 / PDF WinRT 助手（全部源码走环境变量、JSONL IPC、主进程绝不初始化 COM/UIA） |
| 插件执行 | `[csharp]` 插件专用 STA 线程（WgImePlugins） | `[python]` 块走子进程 + `@wgime <json>` 行协议 |

### 2.4 配置与扩展体系

- **config.txt**（`键 = 值`）：模式/开关（白名单/黑名单两套取值语义，与 C# 逐键对齐）/双拼/模糊音/
  自定义短语/应用启动器 `app = 码 名称 命令`/全部快捷键 `hotkey_*`/`key_*`/语音后端 `voice_*`。
- **tools.txt**：多标签工具箱 DSL —— `[tab]`/`[cols]`/`[按钮]` + 步骤动词
  （`msg/confirm/run/start/shell/shellx/open/kill/wait/reg-set/reg-del/file-del/mkdir`）+
  多行块 `[shell]/[powershell]/[shellx]/[psx]`（及 cmd 别名）。
- **plugins\**：三种插件 —— ① 步骤 DSL `*.txt`（同 tools DSL + Manifest `code/name/desc/perm`）；
  ② `[csharp]` 块（CodeDom 内存编译，契约 `public static void Run()`）；
  ③ Python 插件 `*.py`（模块级 CODE/NAME/… + `run()`；`STANDALONE=True` 支持独立运行；
  Qt 重依赖插件用 `build-wrap-qt-plugin.py` 做"程序体缩进进 `_app_main()`"的单文件双模包装）。
- **权限模型**：`perm` 逗号多值（`network,run` 等），命中敏感权限运行前弹确认；破坏性动词
  （file-del/reg-set/reg-del/kill）强制确认。

### 2.5 数据目录

| 位置 | 内容 |
|---|---|
| 程序目录 | `config.txt` `tools.txt` `plugins\` `py/wb/ec/trad/import_*.txt` `en-freq.txt` |
| `%LOCALAPPDATA%\wgime\`（C#） | `wgime.mb` 缓存、`WgIme.<hash>.dll` 载荷、词频/lastpick/userwords/pos/pastemode/notes、provisioned.done 哨兵 |
| `%LOCALAPPDATA%\wgime-py\`（Py） | dict-cache、词频/联想、`site\`（内嵌第三方解压 + pip 私有目录）、runtime\icons、deps-state.txt；Store Python 虚拟化时自动切 `~\wgime-py` |

## 3. 分发与构建链

```
bat\wgime.bat（C# 源码真身 + 瘦 DLL 载荷 + 码表数据块）
   │  tests\rebuild-wgime-bat-payload.ps1   ← 改 $cs 后必跑（重编译瘦 DLL）
   ▼  ps1\build-wgime-dll.ps1               ← 编译完整 DLL（含码表+launcher+trailer；码表读 shared\）
ps1\WgIme.ps1 ← ps1\build-wgime-ps1.ps1（提取 C# → 编译 → base64 嵌入）→ 同步 release\
   （WgIme.ps1 与 release\ 均为构建产物，git 不跟踪；分发走 GitHub Releases zip）

wgime-py-pure\*.py（模块源码）
   │  build-wgime-pure.py（收集模块+插件+第三方 zip，构建期 verify_thirdparty_isolation）
   ▼  build-package.ps1（重建 dist + 组装 package\；码表/config/插件读 shared\）
dist\wgime-py.py + package\（生产目录）

tools\sync-dist.ps1：shared\（config/tools/插件/码表/README.release）+ bat\wgime.bat + docs → release\
发版：tests\build-release-assets.ps1 -Version X → tests\publish-release.ps1
     → 预检 release-assets-check.py（28 项）→ 发布后回验（SHA256/内层一致性/tag）
```

## 4. 质量保障体系

- **测试规模**：Python 侧 35 个测试文件（纯逻辑/AST 结构断言/真窗口行为三层），PowerShell 侧 19 个脚本，
  其中 `pure-state-harness.py`（67 项）对真实 engine+状态机做 headless 回归；单项测试最大 78 项（pdf）。
- **测试纪律**（AGENTS.md §4/§5）：测试自足不依赖现场、副作用出口一律打桩、用户真实数据目录绝不读写、
  "一个不会失败的测试等于没写"（新回归须先对修前代码验证会红）。
- **静态守卫**：`undefined-globals.py`（symtable 版 mini-pyflakes）、行尾/BOM/编码硬断言、
  dist 与磁盘逐字节一致性校验、DSL 动词表两侧不漂移断言。

## 5. TSF 路线（❎ 已放弃，2026-12-01）

覆盖层架构的两个根治目标：UIPI 管理员窗口不可用、注入类兼容问题（微信 4.x 等）。
TSF TIP 是进程内 COM 服务器 DLL，驻留每个文本应用进程，天然绕过这两个限制。
曾用 Rust + windows-rs 0.58 做 spike（`wgime-tsf/`），完成里程碑①（COM 加载 S_OK）与
②（`ITfTextInputProcessor(Ex)`/`ITfKeyEventSink` 绑定 + 三层注册脚本），**里程碑③
（notepad 打字回调→组合串→上屏）未做即决定放弃**：

1. 落地后要把 engine/候选/词频整套移植 Rust = 第三条长期对齐的实现线，双实现对齐成本已经很高；
2. 目标问题已被 keyfix / 剪贴板 / per-app 覆盖大幅兜底，剩余场景（管理员窗口）有「以管理员运行」逃生通道；
3. UWP 进程照样进不去（盲区不消失），EDR 对「DLL 驻留所有进程」（红队持久化手法）告警面反而更大。

**决策**：`wgime-tsf/` 与 `tests/python-spike/` 已从工作区删除（git 历史保留）；
两份评估文档（`WGIME_TSF评估.md` / `WGIME_TSF_语言选型.md`）作为调研存档保留。
覆盖层的已知边界即终态，不再追求系统级输入法形态。

## 6. 设计要点索引（为什么是现在的形状）

| 决策 | 原因 | 出处 |
|---|---|---|
| 单文件分发、不落 exe、不注册自启 | 免安装目标 + 减少 EDR 告警面 | README |
| 钩子线程只入队、主线程 poll | 钩子回调做 UI/慢操作会被系统摘钩、卡全局输入 | AGENTS §6 |
| 主进程绝不初始化 COM/UIA | helper 崩溃不拖垮键盘钩子 | AGENTS §17 |
| 候选排序三因子（Py 有意胜 C#） | 语料先验 + 学习 + 近期热度优于纯学习词频 | AGENTS §14 |
| keyfix 全局默认开（X/U+200B+退格自我中和） | Qt 应用 VK_PACKET 陈旧标点错位，白名单维护不可行 | 技术文档 §3.4 |
| 词典缓存 MD5/签名失效 + 原子交换 | 全量重建 2.8~5.8s → 缓存命中秒开 | 技术文档 §4 |
| 固化码表烘焙回 bat 数据块 | 单文件自包含，可删 txt 源文件；滚动 7 份备份 | 技术文档 §6 |
