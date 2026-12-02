# WgIme TODO / 路线图

> 生成：2026-12-01（基于 master HEAD `c37fafd`、v1.2.20）。
> 来源：AGENTS.md「待用户验证」、TSF 里程碑文档、CHANGELOG 待办、全仓库分析（`docs/PROJECT-ANALYSIS.md`）。
> 图例：🔴 高价值/阻塞　🟡 中　🟢 低/打磨　✅ 已完成（留档对照）

## 1. TSF 系统级输入法 —— ❎ 已放弃（2026-12-01 决策）

覆盖层两个固有痛点（UIPI 管理员窗口 / 注入兼容）曾计划由 TSF 根治，spike 完成里程碑①②后
决定不再投入（理由见 `docs/WGIME_TSF评估.md` / `WGIME_TSF_语言选型.md` 头部决策注记）。
`wgime-tsf/` 与 `tests/python-spike/` 已删除（git 历史保留）。

**替代策略（现状即终态）**：
- 注入兼容 → keyfix（默认开）+ 剪贴板回退 + per-app 覆盖（`pastemode.txt`）
- UIPI 管理员窗口 → 托盘提示「以管理员运行 wgime」
- 重启此方向前，必须先读完两份存档文档，并回答：为什么当时的三条放弃理由不再成立。

## 2. 待真实环境验证（功能已落地，缺确认）🟡

- [ ] **chat 插件**：PC ↔ Android 真机互通（协议冒烟/互操作测试已过，需联网真机）
- [ ] **语音输入**：中文识别效果（sherpa/whisper 需装模型与 zh-CN 语音包）；stream 后端真实服务联调
- [ ] **词库加载速度**：缓存命中后的冷/暖启动实测（新机器，非开发机）
- [ ] **密码框自动英文**（`password_en`/`password_uia`）：浏览器/Electron 真实密码框批量验证
- [ ] **deps 自检安装**：干净机器（无 pip 包）首启一次问询 → 安装 → 插件可用的端到端

## 3. C# 版与 Python 版收敛策略 —— ✅ 已拍板（2026-12-01）

**决策：双线保留，C# 进入维护冻结，Python 是演进主线。**

- **为什么双线都要留**：bat/ps1 是唯一**零依赖**路径（Windows 自带 PowerShell 5.1 + .NET 4.x，
  裸机双击即用）；Python 版需要用户装 Python 3.12+。两线覆盖的是不同的分发目标，不是冗余。
- **冻结含义**：C# 版只修 bug、不加特性；新特性一律 Python 版先行；AGENTS §27 反向差异清单
  不再视为"待补齐"。
- 收尾项：
  - [ ] README 明示"新特性 Python 版优先，C# 版维护冻结"
  - [ ] `followcaret` 默认值统一为关（C# 侧代码默认仍为开，Py 已默认关）
  - [ ] 发布卫生收尾：CHANGELOG 第九十四轮遗留——确认 v1.2.18/19 资产不一致已由 v1.2.20 流程覆盖，
        或补发带资产表 SHA256 的 body

## 4. 工程加固 🟢

- [x] **目录重组**（2026-12-01）：`bat/` `ps1/` `wgime-py-pure/` 三版分目录 + `shared/` 共享构建源 +
      `tools/`；`release/` 与 `ps1/WgIme.ps1` 停止跟踪（构建产物），`.git` 停止继续膨胀
- [x] **历史体积清洗**（2026-12-02）：`git filter-repo` 清掉历史里的 WgIme.ps1/release/wg-all/
      wgime-dll/根目录码表旧版/wgtray 退役文件；`.git` 478MB → 69MB；全部 SHA 重写 + force-push；
      备份 `C:\wg\wgime-backup-20261202.git`（确认远端稳定后可删）；其他克隆需重新 clone
- [ ] **构建可复现**：`build-package.ps1` 内嵌 zip 去时间戳（SOURCE_DATE_EPOCH 或固定 dos时间），
      使 dist 字节级可复现，消除"发了另一个本地构建"的事故面
- [ ] **构建脚本中文坑**：把"改 .py 只准用显式 UTF-8 API"沉淀为 lint（CI/预提交钩子检查 .ps1 是否含
      `Get-Content.*Set-Content` 改写 .py 的模式）
- [ ] **CI 化**：目前测试全手工本机跑；至少 `undefined-globals` / `pure-state-harness` /
      `embedded-isolation-test` / `test_bar_render` 可无桌面跑，值得挂 GitHub Actions
- [ ] **bat/wgime.bat 14.6 万行单文件**：评估把 `$cs` 拆出为 `src/*.cs` 由构建脚本注入
      （保留单文件分发，但源码可编译器检查/IDE 导航）——收益大但触碰 §3 整链，需专项评估
- [ ] **release/docs 同步**：新文档 `docs/ARCHITECTURE.md`、`docs/PROJECT-ANALYSIS.md` 待下次
      `tools\sync-dist.ps1` 时纳入分发文档清单（当前只同步 `WGIME_*.md`）

## 5. 功能候选（来自文档"已知局限"与自然演进）🟢

- [ ] `.scel`（搜狗二进制词库）等二进制格式导入
- [ ] 简繁转换词组级消歧（发/干/后等上下文相关字）
- [ ] 候选词条内嵌空格支持（当前格式限制，导入时已跳过并计数）
- [ ] 游戏全屏输入（注入限制，文档已声明不支持——决定"不做"也是结论）
- [ ] PyShot 上游（ogowoo/pyshot）例行同步流程（一条命令已有，缺定期执行）
- [ ] `en-freq.txt` / 词库上游更新机制

## 6. 近期发布节奏备忘

- 版本号规则：单文件 `VERSION` == 发布 tag；抠版本只认顶层 `WGIME_VERSION`
- 发版前必跑：`release-assets-check.py`（28 项预检）；发布**后**必回验（SHA256/内层一致/body 无 `?`/tag=HEAD）
- 发版前备份 `package\config.txt`（用户活配置，打包会被模板覆盖）
