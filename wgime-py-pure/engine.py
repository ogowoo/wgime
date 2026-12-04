# -*- coding: utf-8 -*-
"""wgime-py engine: dict loading, candidate assembly, freq learning.

逐行对齐 C# WordBoard 语义 (wgime.bat):
- 码表格式: "code word1 word2 ..." (小写 code; 文件源不拆 packed chars)
- 候选顺序 (ShowCharatar): exact dict -> prefix 单字 -> 简拼 -> 模糊音 -> 词频排序(稳定) -> lastpick 置顶
- 模式: 0=混合(五笔先) 1=拼音 2=五笔 3=词典(英汉/汉英; 第四十四轮曾取消、第四十六轮按用户要求加回,
        所以 `ime.mode` 是 0..3 而**不是**只剩 0..2)。「译文」选项 (`config trans`) 是**另一个**开关:
        非词典模式给候选挂译文、且仅在本模式零候选时才拿词典结果兜底; 词典模式本身不挂译文。
- 词频: FreqM[mode] 分桶 + Freq 合并视图; userdict_{mix,py,wb}.txt / lastpick_*.txt 与 C# 版同格式
        (读取时按 '\n' 切行后必须 rstrip('\r'): read_text 是二进制解码, CRLF 的 \r 会留在行尾)
"""
import bisect
import gc
import math
import os
import re
import sys
import threading
import time
from collections import deque

RE_CAP = 500      # 近期热度滑动窗口: 最近上屏的 (mode, word) 数, 超出溢出最旧 -> 自动过期
CAND_CAP = 60
PAGE_SIZE = 9
MODE_SUFFIX = ('mix', 'py', 'wb')
FUZZY_PAIRS = (('zh', 'z'), ('ch', 'c'), ('sh', 's'), ('ang', 'an'), ('eng', 'en'), ('ing', 'in'), ('n', 'l'))

# ---------- vf 符号面板数据 (抽自 C# SymCats) ----------
SYM_CAT_NAMES = ['单位符号', '标点符号', '图形符号', '数学符号', '表情emoji']
SYM_CATS = [
    '℃ ℉ ° ′ ″ ‰ ㎎ ㎏ ㎜ ㎝ ㎞ ㎡ ㎥ ㏄ №',
    '… — ～ · § ※ 《 》 〈 〉 「 」 『 』 〔 〕 〖 〗 【 】 ￥',
    '★ ☆ ● ○ ◆ ◇ ■ □ ▲ △ ► ◄ ♥ ♣ ♠ ♦ ♪ ♫ ♀ ♂ ☀ ☁ ☂ ☃ ☺ ☹ ✓ ✔ ✕ ✖ ☑ ➜ → ← ↑ ↓ ↔',
    '± × ÷ ≤ ≥ ≠ ≈ ∞ √ ∑ ∫ ∮ ∂ ∇ ∈ ∉ ⊂ ⊃ ⊆ ∪ ∩ ∅ ∴ ∵ α β γ δ θ λ μ π σ φ ω',
    '😀 😁 😂 🤣 😊 😍 😘 😎 🤔 😴 😢 😭 😡 👍 👎 👌 ✌ 🤝 🙏 💪 👀 🎉 ❤️ 💔 💯 🔥 ⭐ 🚀 🌈 🍀 ⚡ 🌙 ☕',
]

# ---------- 双拼规则 (抽自 C# SpRules; rime preedit_format, $1 -> \g<1>) ----------
def _R(rules):
    return [(re.compile(p), r.replace('$1', '\\g<1>').replace('$2', '\\g<2>')) for p, r in rules]

SP_RULES = [
    _R([  # 1: 小鹤 (flypy)
        (r'([bpmfdtnljqx])n', '$1iao'), (r'(\w)g', '$1eng'), (r'(\w)q', '$1iu'),
        (r'(\w)w', '$1ei'), (r'([dtnlgkhjqxyvuirzcs])r', '$1uan'), (r'(\w)t', '$1ve'),
        (r'(\w)y', '$1un'), (r'([dtnlgkhvuirzcs])o', '$1uo'), (r'(\w)p', '$1ie'),
        (r'([jqx])s', '$1iong'), (r'(\w)s', '$1ong'), (r'(\w)d', '$1ai'),
        (r'(\w)f', '$1en'), (r'(\w)h', '$1ang'), (r'(\w)j', '$1an'),
        (r'([gkhvuirzcs])k', '$1uai'), (r'(\w)k', '$1ing'), (r'([jqxnl])l', '$1iang'),
        (r'(\w)l', '$1uang'), (r'(\w)z', '$1ou'), (r'([gkhvuirzcs])x', '$1ua'),
        (r'(\w)x', '$1ia'), (r'(\w)c', '$1ao'), (r'([dtgkhvuirzcs])v', '$1ui'),
        (r'(\w)b', '$1in'), (r'(\w)m', '$1ian'), (r'([aoe])\1(\w)', '$1$2'),
        (r'^v', 'zh'), (r'^i', 'ch'), (r'^u', 'sh'),
        (r'([jqxy])v', '$1u'), (r'([nl])v', '$1ü'),
    ]),
    _R([  # 2: 自然码
        (r'([bpmnljqxy])n', '$1in'), (r'(\w)g', '$1eng'), (r'(\w)q', '$1iu'),
        (r'([gkhvuirzcs])w', '$1ua'), (r'(\w)w', '$1ia'), (r'([dtnlgkhjqxyvuirzcs])r', '$1uan'),
        (r'(\w)t', '$1ve'), (r'([gkhvuirzcs])y', '$1uai'), (r'(\w)y', '$1ing'),
        (r'([dtnlgkhvuirzcs])o', '$1uo'), (r'(\w)p', '$1un'), (r'([jqx])s', '$1iong'),
        (r'(\w)s', '$1ong'), (r'([jqxnl])d', '$1iang'), (r'(\w)d', '$1uang'),
        (r'(\w)f', '$1en'), (r'(\w)h', '$1ang'), (r'(\w)j', '$1an'),
        (r'(\w)k', '$1ao'), (r'(\w)l', '$1ai'), (r'(\w)z', '$1ei'),
        (r'(\w)x', '$1ie'), (r'(\w)c', '$1iao'), (r'([dtgkhvuirzcs])v', '$1ui'),
        (r'(\w)b', '$1ou'), (r'(\w)m', '$1ian'), (r'([aoe])\1(\w)', '$1$2'),
        (r'^v', 'zh'), (r'^i', 'ch'), (r'^u', 'sh'),
        (r'([jqxy])v', '$1u'), (r'([nl])v', '$1ü'),
    ]),
    _R([  # 3: 微软 (ing 在 ; 键)
        (r'([aoe])(\w)', '0$2'), (r'([bpmnljqxy])n', '$1in'), (r'(\w)g', '$1eng'),
        (r'(\w)q', '$1iu'), (r'([gkhvuirzcs])w', '$1ua'), (r'(\w)w', '$1ia'),
        (r'([dtnlgkhjqxyvuirzcs])r', '$1uan'), (r'0r', 'er'), (r'([dtgkhvuirzcs])v', '$1ui'),
        (r'(\w)v', '$1ve'), (r'(\w)t', '$1ve'), (r'([gkhvuirzcs])y', '$1uai'),
        (r'(\w)y', '$1v'), (r'([dtnlgkhvuirzcs])o', '$1uo'), (r'(\w)p', '$1un'),
        (r'([jqx])s', '$1iong'), (r'(\w)s', '$1ong'), (r'([jqxnl])d', '$1iang'),
        (r'(\w)d', '$1uang'), (r'(\w)f', '$1en'), (r'(\w)h', '$1ang'),
        (r'(\w)j', '$1an'), (r'(\w)k', '$1ao'), (r'(\w)l', '$1ai'),
        (r'(\w)z', '$1ei'), (r'(\w)x', '$1ie'), (r'(\w)c', '$1iao'),
        (r'(\w)b', '$1ou'), (r'(\w)m', '$1ian'), (r'(\w);', '$1ing'),
        (r'0(\w)', '$1'), (r'^v', 'zh'), (r'^i', 'ch'),
        (r'^u', 'sh'), (r'([jqxy])v', '$1u'), (r'([nl])v', '$1ü'),
    ]),
]


def sp_segment(seg, scheme):
    """一个两键音节 -> 全拼 (与 C# SpSegment 一致)"""
    for pat, rep in SP_RULES[scheme - 1]:
        seg = pat.sub(rep, seg)
    if len(seg) == 2 and seg[0] == seg[1] and seg[0] in 'aoe':
        seg = seg[:1]                                # 零声母单韵母: aa/oo/ee -> a/o/e
    if scheme != 1 and seg == 'r':
        seg = 'er'                                   # 自然码/微软: er 单击 r
    return seg.replace('ü', 'v')   # 码表约定: lü->lv, lüe->lve (略/虐); 不要 'üe->ue'(会撞 lue 蓼/庐 码)


def shuangpin_expand(keys, scheme):
    """双拼键串 -> 全拼前缀 (与 C# ShuangpinExpand 一致)"""
    if scheme < 1 or scheme > 3 or not keys:
        return keys
    sb = []
    i = 0
    while i < len(keys):
        n = 2 if i + 1 < len(keys) else 1
        sb.append(sp_segment(keys[i:i + n], scheme))
        i += n
    return ''.join(sb)

CN_DIGIT = '零壹贰叁肆伍陆柒捌玖'
CN_UNIT4 = ('', '拾', '佰', '仟')
CN_BIG = ('', '万', '亿', '兆', '京')


def upper_amount(ds):
    """1234 -> 壹仟贰佰叁拾肆元整 (与 C# UpperAmount 一致); 非数字返回 None (防御: C# 只在校验过数字后调用)"""
    if not ds or not ds.isdigit():
        return None
    s = ds.lstrip('0')
    if not s:
        return '零元整'
    if len(s) > 16:
        return None
    head = len(s) % 4 or 4
    groups = (len(s) - head) // 4 + 1
    sb = []
    pending_zero = False
    for g in range(groups):
        start = 0 if g == 0 else head + (g - 1) * 4
        ln = head if g == 0 else 4
        grp = s[start:start + ln]
        if all(c == '0' for c in grp):
            pending_zero = True
            continue
        if g > 0 and pending_zero and sb:
            sb.append('零')
        pending_zero = False
        grp_zero = False
        for i, ch in enumerate(grp):
            d = ord(ch) - 48
            if d == 0:
                grp_zero = True
                continue
            if grp_zero:
                sb.append('零')
                grp_zero = False
            sb.append(CN_DIGIT[d])
            sb.append(CN_UNIT4[len(grp) - 1 - i])
        if g < groups - 1:
            sb.append(CN_BIG[groups - 1 - g])
    sb.append('元整')
    return ''.join(sb)


def thousands(ds):
    """1234567 -> 1,234,567"""
    s = ds.lstrip('0') or '0'
    out = []
    for i, ch in enumerate(s):
        out.append(ch)
        left = len(s) - 1 - i
        if left > 0 and left % 3 == 0:
            out.append(',')
    return ''.join(out)


def vmode_candidates(code):
    """v+数字 -> [大写金额, 千分位] (与 AddVMode 一致: 大写在前)"""
    if len(code) < 2 or code[0] != 'v':
        return []
    ds = code[1:]
    if not ds.isdigit() or len(ds) > 16:
        return []
    out = []
    up = upper_amount(ds)
    if up is not None:
        out.append(up)
    out.append(thousands(ds))
    return out


def dynamic_candidates(code):
    """rq/sj/xq 动态候选 (与 AddDynamic 一致)"""
    n = time.localtime()
    if code == 'rq':
        return [time.strftime('%Y-%m-%d', n), '%d年%d月%d日' % (n.tm_year, n.tm_mon, n.tm_mday), time.strftime('%Y/%m/%d', n)]
    if code == 'sj':
        return [time.strftime('%H:%M', n), time.strftime('%H:%M:%S', n), time.strftime('%Y-%m-%d %H:%M', n)]
    if code == 'xq':
        w = '日一二三四五六'[(n.tm_wday + 1) % 7]
        return ['星期' + w, '周' + w]
    return []


def is_all_cjk(s):
    return bool(s) and all('\u4e00' <= c <= '\u9fff' for c in s)


# ---------- config.txt (与 C# LoadConfig 同格式) ----------
DEFAULT_LEARN_K = 5000   # 全量学习词频排序权重 (config learnk, 默认)
DEFAULT_RECENT_K = 200   # 近期热度排序权重 (config recentk, 默认)


def load_config(path):
    """解析 config.txt 返回 dict(与 C# LoadConfig 同格式):
    fuzzy/showcode/hideidle/shuangpin/trad/sentence/assoc/starton/apps/paste/keyfix/
    followcaret/theme/learnk/recentk/phrases."""
    cfg = dict(fuzzy=list(FUZZY_PAIRS), showcode=False, hideidle=True, shuangpin=0,
               trad=False, sentence=True, assoc=True, starton=True, apps={},
               paste=3, keyfix=True, followcaret=False, theme='dark', cnpunct=True,
               # followcaret 第六十八轮**默认 0 并冻结**: 用户决定"候选窗固定贴屏幕边缘, 不再跟随光标"。
               # **代码全保留**(helper 子进程/IPC/托盘开关/bar 定位链), `followcaret = 1` 仍可开回。见 AGENTS §17。
               mode='ime', learnk=DEFAULT_LEARN_K, recentk=DEFAULT_RECENT_K,
               # statedot 第六十九轮: 鼠标旁的 12px 状态提示点 (python 独有)。
               # **默认关**(第六十九轮补充): 实测它不抢事件(鼠标穿透、不盖光标), 但"每 32ms 挪一个
               # 置顶窗口"有真实代价, 用户反馈"影响到鼠标移动" —— 想要的自己开
               # (托盘「选项→状态提示点」或 `statedot = 1`)。
               statedot=False,
               trans=True,                     # 「译文」: 候选挂离线词典译文 + 无候选时补词典查询 (第四十四轮)
               # 密码框自动英文 (第九十二轮): 焦点在密码框时钩子一律透传(不组字/不全角标点),
               # 离开即恢复 —— 临时切换, 不改模式。
               #   password_en:  总开关 (默认开)
               #   password_uia: 浏览器/Electron/Qt 的密码框不是独立 HWND, Win32 看不出来,
               #                 打开后由**子进程**问 UIA 的 IsPassword (默认开; 关掉就只认原生文本框)
               password_en=True, password_uia=True,
               voice=False,                    # 语音输入 (第四十七轮): 默认关, 托盘「选项→语音输入」打开
               voice_engine='system',          # system / http / whisper / sherpa / cmd  (后两个是本地离线)
        voice_fallback='',              # 第二引擎: 与主引擎**同时开跑, 谁先成功用谁** (第六十六轮); 空=不用
               voice_auto=False,               # True: 识别完直接上屏; False: 进候选条等空格确认
               # voice_click 第七十四轮: 待确认时**只进剪贴板 + 提示**, 用户点目标输入框再自动 Ctrl+V
               # (进程外工具猜不准目标窗口; "点哪儿粘哪儿"把聚焦那一步交回用户。见 AGENTS §D13)
               voice_click=False,
               voice_lang='',                  # 系统引擎的识别语言 (如 zh-CN); 空=系统默认
               voice_silence=1.2,              # 连续静音多少秒自动停 (0=不自动停)
               voice_max=20,                   # 单次录音上限(秒)
               stt_url='', stt_key='', stt_model='', stt_lang='', stt_cmd='',   # 后两条后端的配置
        stt_proxy='',                                 # 空/auto=先代理后直连, direct=直连, 或指定代理 URL
        stt_retry=3,                                  # 连接层失败时同一条路重试几次 (1~8; 第六十五轮, 坏网络用)
        stt_timeout=15,                               # 单次尝试超时秒数 (5~60; 代理是黑洞时的等待上限)
               stt_device='', stt_compute='', stt_python='', stt_prompt='',     # 本地 whisper 后端 (第六十三轮)
               stt_script='', stt_itn=True, stt_threads=4,                      # 本地 sherpa 后端 (常驻助手)
               stt_prewarm=True, stt_beam=5,   # 启动后台预热 / beam size (1=贪心最快, 5=默认)
               # 自动更新 (第八十五轮, 服务器 = GitHub Releases; 只换单文件 wgime-py.py):
               #   update_auto 启动 +7s 后台查一次(6h 内不重复, 只发托盘提示, 绝不自动重启);
               #   update_repo/update_api 换仓库或自建镜像的 API; update_mirror 给下载 URL 加前缀
               #   (如 https://ghproxy.net/); update_source=raw(仓库原文件 ~1.1MB, 默认)/asset(发行包 ~25MB, 带 sha256)
               update_auto=True, update_repo='ogowoo/wgime', update_api='https://api.github.com',
               update_mirror='', update_source='raw', update_timeout=15,
               hotkeys={}, ckeys={})          # hotkey_* / key_*: 原样收下, 由 hook.configure 解析(缺省在 hook 里)
    try:
        text = read_text(path)                     # 宽松解码: ANSI/GBK 另存的 config.txt 也能读, 不崩
        for raw in text.split('\n'):
            t = raw.strip()
            if not t or t[0] in '#;':
                continue
            eq = t.find('=')
            if eq < 1:
                continue
            k = t[:eq].strip().lower()
            v = t[eq + 1:].strip()
            if k == 'fuzzy':
                if not v or v in ('none', 'off'):
                    cfg['fuzzy'] = []
                else:
                    pairs = []
                    for pair in v.split(','):
                        d = pair.find('-')
                        if 0 < d < len(pair) - 1:
                            pairs.append((pair[:d].strip(), pair[d + 1:].strip()))
                    if pairs:
                        cfg['fuzzy'] = pairs
            elif k == 'showcode':
                cfg['showcode'] = v in ('1', 'on', 'true')
            elif k == 'hideidle':
                cfg['hideidle'] = v in ('1', 'on', 'true')
            elif k == 'shuangpin':
                cfg['shuangpin'] = {'xiaohe': 1, '小鹤': 1, 'flypy': 1, 'ziranma': 2, '自然码': 2,
                                    'zrm': 2, 'ms': 3, '微软': 3, 'mspy': 3}.get(v, 0)
            elif k == 'trad':
                cfg['trad'] = v in ('1', 'on', 'true')
            elif k == 'trans':
                cfg['trans'] = v in ('1', 'on', 'true')     # 白名单语义 (同 showcode/trad): 非法值判"关"
            elif k == 'voice':
                cfg['voice'] = v in ('1', 'on', 'true')     # 语音输入总开关 (白名单, 非法值判"关")
            elif k == 'voice_auto':
                cfg['voice_auto'] = v in ('1', 'on', 'true')    # 识别完直接上屏 (白名单)
            elif k == 'voice_click':
                cfg['voice_click'] = v in ('1', 'on', 'true')   # 点击落点 (白名单, 第七十四轮)
            elif k == 'voice_fallback':
                cfg['voice_fallback'] = v.strip().lower()   # 第二引擎名; 空=回退关闭
            elif k == 'voice_engine':
                cfg['voice_engine'] = (v.strip().lower() or 'system')   # system/http/whisper/cmd
            elif k == 'voice_lang':
                cfg['voice_lang'] = v.strip()               # 系统引擎语言, 如 zh-CN
            elif k in ('voice_silence', 'voice_max'):
                try:
                    cfg[k] = float(v)                       # 秒; 非法值保持缺省
                except ValueError:
                    pass
            elif k in ('stt_url', 'stt_key', 'stt_model', 'stt_lang', 'stt_cmd', 'stt_proxy',
                       'stt_device', 'stt_compute', 'stt_python', 'stt_prompt',
                       'stt_script'):                       # http / whisper / sherpa / cmd 四个后端的配置
                cfg[k] = v.strip()
            elif k == 'stt_prewarm':
                cfg[k] = v in ('1', 'on', 'true')           # 白名单语义 (同 voice/showcode): 非法值判"关"
            elif k == 'stt_itn':
                cfg[k] = v in ('1', 'on', 'true')           # 白名单语义; sherpa 的数字规范化 (三点->3点)
            elif k == 'stt_threads':
                try:
                    cfg[k] = max(1, min(16, int(v)))        # sherpa 建识别器的线程数; 非法值保持缺省
                except ValueError:
                    pass
            elif k == 'stt_beam':
                try:
                    cfg[k] = max(1, min(10, int(v)))        # faster-whisper beam size; 非法值保持缺省
                except ValueError:
                    pass
            elif k == 'stt_retry':
                try:
                    cfg[k] = max(1, min(8, int(v)))         # 连接层重试次数; 非法值保持缺省
                except ValueError:
                    pass
            elif k == 'stt_timeout':
                try:
                    cfg[k] = max(5, min(60, int(v)))        # 单次请求超时(秒)
                except ValueError:
                    pass
            elif k == 'update_auto':
                cfg['update_auto'] = v in ('1', 'on', 'true')    # 白名单 (第八十五轮): 启动后台查一次新版
            elif k in ('update_repo', 'update_api', 'update_mirror'):
                cfg[k] = v.strip()                              # 仓库 / API 基址 / 下载镜像前缀
            elif k == 'update_source':
                cfg['update_source'] = v.strip().lower() if v.strip().lower() in ('raw', 'asset') else 'raw'
            elif k == 'update_timeout':
                try:
                    cfg[k] = max(5, min(60, int(v)))             # 单次请求超时(秒); 非法值保持缺省
                except ValueError:
                    pass
            elif k == 'sentence':
                cfg['sentence'] = v not in ('0', 'off', 'false')
            elif k == 'assoc':
                cfg['assoc'] = v not in ('0', 'off', 'false')
            elif k == 'starton':
                cfg['starton'] = v in ('1', 'on', 'true')
            elif k == 'paste':
                cfg['paste'] = {'on': 1, 'always': 1, 'off': 2, 'key': 3, 'unicode': 3}.get(v, 0)
            elif k == 'keyfix':
                cfg['keyfix'] = v in ('1', 'on', 'true')
            # 密码框自动英文 (第九十二轮, python 独有): 白名单语义 —— 非法值判"关"(保守: 宁可
            # 不检测, 也不要在用户没预期时改变打字行为), 缺省值在 cfg 的 dict 里。
            elif k == 'password_en':
                cfg['password_en'] = v in ('1', 'on', 'true')
            elif k == 'password_uia':
                cfg['password_uia'] = v in ('1', 'on', 'true')
            elif k == 'learnk':
                try:
                    cfg['learnk'] = max(0, int(v))
                except ValueError:
                    pass
            elif k == 'recentk':
                try:
                    cfg['recentk'] = max(0, int(v))
                except ValueError:
                    pass
            elif k == 'followcaret':
                cfg['followcaret'] = v in ('1', 'on', 'true')      # 白名单, 对齐 C# LoadConfig(FollowCaret = 1/on/true)
            elif k == 'statedot':
                cfg['statedot'] = v in ('1', 'on', 'true')         # 白名单 (第六十九轮, 默认关)
            elif k == 'cnpunct':
                cfg['cnpunct'] = v not in ('0', 'off', 'false')
            elif k == 'theme':
                cfg['theme'] = 'light' if v.lower() in ('light', '浅色', '白') else 'dark'
            elif k == 'mode':
                # 运行模式: ime=输入法(默认) / tray=纯托盘工具箱(现 wgtray 行为)
                cfg['mode'] = v.strip().lower() if v.strip().lower() in ('ime', 'tray') else 'ime'
            elif k in ('hotkey_toggle', 'hotkey_mode', 'hotkey_makeword', 'hotkey_trad',
                       'hotkey_voice'):                      # hotkey_voice: 第四十七轮 语音输入
                # 可配置快捷键 (原样收下; hook.configure 用 C# 同名解析器处理, 无效值忽略)
                cfg['hotkeys'][k[len('hotkey_'):]] = v
            elif k in ('key_first', 'key_pageup', 'key_pagedown', 'key_back',
                       'key_cancel', 'key_raw', 'key_pickfirst', 'key_picklast'):
                # 候选操作键 (单个键名; none = 禁用)
                cfg['ckeys'][k[len('key_'):]] = v
            elif k == 'phrase':
                sp = v.find('\t')
                if sp < 1:
                    sp = v.find(' ')
                if sp > 0:
                    cfg.setdefault('phrases', {})[v[:sp].strip().lower()] = v[sp + 1:].strip()
            elif k == 'app':
                ap = v.split('\t')
                if len(ap) >= 3:
                    code, name, cmd = ap[0], ap[1], ap[2]
                    args = ap[3] if len(ap) > 3 else ''
                else:
                    m = re.match(r'^(\S+)\s+(\S+)\s+("(?:[^"]*)"|\'[^\']*\'|\S+)(?:\s+(.*))?$', v)
                    if not m:
                        continue
                    code, name, cmd, args = m.group(1), m.group(2), m.group(3).strip('"\''), m.group(4) or ''
                code = code.strip().lower()
                if code:
                    cfg['apps'][code] = (name.strip(), os.path.expandvars(cmd.strip()), os.path.expandvars(args.strip()))
    except OSError:
        pass
    return cfg


def read_text(path):
    """宽松读文本 (用户可手改的 txt 一定能读进来, 不因编码崩溃):
    先 utf-8-sig(兼容 BOM) -> 再 gbk(中文 Windows 记事本另存 ANSI 的常见结果) -> 最后 utf-8+replace。
    只用 OSError 表示"文件不可读", 编码问题一律降级处理 —— C# 侧 File.ReadAllLines(UTF8) 也是替换式解码, 不会抛。"""
    with open(path, 'rb') as f:
        b = f.read()
    for enc in ('utf-8-sig', 'gbk'):
        try:
            return b.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return b.decode('utf-8', 'replace')


def parse_dict(path):
    """code -> space-joined words (与 AddDictLine 一致: 小写 code, 后段原样).

    码表/导入表是**用户会手改**的文件 (记事本"另存为 ANSI"很常见), 所以:
    ① 快路径用 `utf-8-sig` (顺手吃掉 BOM —— C# 的 ReadAllLines 会吃, 严格 utf-8 会把它留在
       第一行的 code 里, 于是一行都读不进来); ② 解码失败才退回 read_text 宽松解码
       (utf-8-sig -> gbk -> utf-8+replace), 对齐 C# `File.ReadAllLines(UTF8)` 的替换式解码。
    严格 utf-8 会抛 UnicodeDecodeError, 而这个函数在 `Engine._build()` 里 —— 异常会一路冒到
    启动流程, 表现为"启动直接崩, 报一句看不懂的解码错误", 以前就是这样。
    """
    d = {}
    try:
        with open(path, encoding='utf-8-sig') as f:          # 快路径: 正常 UTF-8 文件边读边解析
            for raw in f:
                _add_dict_line(d, raw)
        return d
    except UnicodeDecodeError:
        pass                                                # 用户存成了 ANSI/GBK -> 走宽松解码
    except OSError:
        return d
    try:
        text = read_text(path)
    except OSError:
        return d
    for raw in text.replace('\r\n', '\n').replace('\r', '\n').split('\n'):
        _add_dict_line(d, raw)
    return d


def _add_dict_line(d, raw):
    t = raw.strip()
    if len(t) < 3:
        return
    sp = t.find(' ')
    if sp < 1:
        return
    k = t[:sp].strip().lower()
    v = t[sp + 1:].strip()
    if k and v:
        d[k] = v


def build_sorted(d):
    ks = sorted(d.keys())              # Python str 比较 = ordinal (BMP)
    return ks, [d[k] for k in ks]


def overlay_import(target, imp):
    """C# OverlayImport 语义: 已有候选保持优先, 新候选追加去重 (import_*.txt 叠加)."""
    for k, v in imp.items():
        cur = target.get(k)
        if cur is None:
            target[k] = v
        else:
            existing = set(cur.split(' '))
            for w in v.split(' '):
                if w and w not in existing:
                    cur = cur + ' ' + w
                    existing.add(w)
            target[k] = cur


def build_char_py(py):
    """char -> [pinyin...] (按 key 排序遍历, 与 BuildCharPy 一致)"""
    char_py = {}
    for code in sorted(py.keys()):
        for w in py[code].split(' '):
            if len(w) == 1:
                lst = char_py.setdefault(w, [])
                if code not in lst:
                    lst.append(code)
    return char_py


def build_acro(py, char_py):
    """简拼: 词每字首字母 -> [words] (与 BuildAcro 一致, 每 key 上限 60)"""
    acro = {}
    for code in sorted(py.keys()):
        for w in py[code].split(' '):
            if len(w) < 2:
                continue
            ini = []
            ok = True
            for ch in w:
                ps = char_py.get(ch)
                if ps:
                    ini.append(ps[0][0])
                else:
                    ok = False
                    break
            if not ok:
                continue
            lst = acro.setdefault(''.join(ini), [])
            if len(lst) < 60 and w not in lst:
                lst.append(w)
    return acro


EN_HINT_MAX_RANK = 50000     # 译文只认 en-freq.txt 里最常用的这 N 个英语词 (第四十五轮)


def load_en_rank(dict_dir):
    """英语常用度排名: `en-freq.txt` = "词 频次" 按频次降序 (MIT, Hermit Dave FrequencyWords).

    返回 {小写词: 行号(=排名, 越小越常用)}。**读不到就返回空 dict**: build_reverse 会退回
    "字母序取前 8 个"的旧行为 (不排序不筛), 也就是老版本的样子 —— 宁可回到旧行为, 也不能崩。
    """
    ranks = {}
    try:
        text = read_text(os.path.join(dict_dir, 'en-freq.txt'))
    except OSError:
        return ranks
    for i, ln in enumerate(text.split('\n')):
        w = ln.split(' ', 1)[0].strip().lower()
        if w:
            ranks.setdefault(w, i)
    return ranks


def _en_common(e, ranks):
    """这个英文候选算不算"常用英语词": >=2 字母、纯 ASCII、且在常用表里 (顺序见 EN_HINT_MAX_RANK)。"""
    if len(e) < 2 or not e.isascii() or not e.isalpha():
        return False
    r = ranks.get(e.lower())
    return r is not None and r < EN_HINT_MAX_RANK


_REV_CAP = 32                # 反建时每个中文词最多收这么多英文候选 (排序前; 排序后只留 8 个)


def build_reverse(ec, ranks=None):
    """CN word -> EN words (对齐 C# `BuildReverse`: 每词上限 8)。

    **第四十五轮的两层修正** (用户实测: 译文本是词典里字母序第一个 → 测试->dvdram、你好->alohas、
    老师->dorina, 全是生僻词/人名/缩写):
    ① 候选按**英语常用度**排序 (en-freq.txt), 不再按字母序 —— 测试->test、中国->china、老师->teacher;
    ② **不常用的候选直接丢掉**: 一个中文词只有在"至少有一个常用英语词"时才进 `ce`, 否则宁可不挂译文
       (不然又会冒出 whiches/cujus/kiped 这种)。没装 en-freq.txt (ranks 空) 时退回旧行为。
    """
    rev = {}
    for en in sorted(ec.keys()):
        for cn in ec[en].split(' '):
            if not cn:
                continue
            lst = rev.setdefault(cn, [])
            if en not in lst and len(lst) < _REV_CAP:
                lst.append(en)
    out = {}
    for cn, lst in rev.items():
        if ranks:
            known = [e for e in lst if _en_common(e, ranks)]
            if not known:
                continue                     # 没有常用词 -> 不挂译文 (查不到就不挂)
            known.sort(key=lambda e: (ranks[e.lower()], e))
            out[cn] = ' '.join(known[:8])
        else:
            out[cn] = ' '.join(lst[:8])
    return out


def build_reverse_legacy(ec):
    """旧版反建 (字母序前 8 个, 不排序不筛) —— 只给对照探针用, 生产走 build_reverse。"""
    rev = {}
    for en in sorted(ec.keys()):
        for cn in ec[en].split(' '):
            if not cn:
                continue
            lst = rev.setdefault(cn, [])
            if len(lst) < 8 and en not in lst:
                lst.append(en)
    return {k: ' '.join(v) for k, v in rev.items()}



_REV_WB_CHUNK = 4000      # 后台建反查表时每处理这么多码让出一次 GIL
_REV_WB_PAUSE = 0.008     # 让出时长(秒): 不让出的话主线程(按键)会被挤到 ~1/10 速度 (实测首键 206ms)


class _YieldingReader(object):
    """给 pickle 包一层: 按字节预算(每 256KB)让出一次 GIL, 避免 Windows 下高频小 sleep 拖慢数秒并争抢调度."""

    def __init__(self, f, pause=0.0005, chunk_bytes=262144):
        self._f = f
        self._pause = pause
        self._chunk = chunk_bytes
        self._acc = 0

    def _maybe_yield(self, nbytes):
        if not self._pause:
            return
        self._acc += nbytes
        if self._acc >= self._chunk:
            self._acc = 0
            time.sleep(self._pause)

    def read(self, n=-1):
        data = self._f.read(n)
        self._maybe_yield(len(data))
        return data

    def readline(self, n=-1):
        data = self._f.readline(n)
        self._maybe_yield(len(data))
        return data


def build_rev_wb(wb, chunk=_REV_WB_CHUNK, pause=_REV_WB_PAUSE):
    """word -> 五笔码 (反查用, 对齐 C# BuildRevWb): 按码 ordinal 升序扫, 每词取**首个**命中的码 (即最小码).

    这个循环是纯 Python, 一次性跑完会把主线程(按键/候选条)饿到 ~1/10 速度, 所以**分片让出 GIL**
    (chunk=0 关闭, 供 oracle/测试用)。语义与 C# BuildRevWb 一致: 码升序、先到先得。
    """
    rev = {}
    n = 0
    for code in sorted(wb.keys()):
        for w in wb[code].split(' '):
            if w:
                rev.setdefault(w, code)      # 先到先得(码升序)= 每词取最小码; setdefault 比 in+赋值快一截
        n += 1
        if chunk and pause and n % chunk == 0:
            time.sleep(pause)                # 让主线程拿到 GIL (后台建表不能阻塞输入路径)
    return rev


# ---------- 码表导入 (转换常见码表 -> import_py/wb/ec.txt, 对齐 C# ImportCodeTable) ----------
def is_pure_ascii(s):
    return bool(s) and all(ord(c) <= 0x7F for c in s)


def is_all_digits(s):
    return bool(s) and all('0' <= c <= '9' for c in s)


def valid_code(s):
    """^[a-z][a-z0-9']{0,31}$"""
    if not s or len(s) > 32 or not ('a' <= s[0] <= 'z'):
        return False
    return all(('a' <= c <= 'z') or ('0' <= c <= '9') or c == "'" for c in s[1:])


def skip_line(t):
    """空 / # ; // --- ... / yaml 'key: value' 头"""
    t = t.strip()
    if not t:
        return True
    if t[0] in ('#', ';') or t.startswith('//') or t.startswith('---') or t.startswith('...'):
        return True
    ci = t.find(':')
    return ci > 0 and (ci + 1 == len(t) or t[ci + 1] in (' ', '\t'))


def read_import_text(path):
    """读文件: 先按大小预检(>64MB 直接 None), 再 UTF-8 -> GB18030 -> GBK; 用 with 关句柄."""
    try:
        if os.path.getsize(path) > 64 * 1024 * 1024:
            return None
        with open(path, 'rb') as f:
            b = f.read()
        for enc in ('utf-8', 'gb18030', 'gbk'):
            try:
                return b.decode(enc)
            except (UnicodeDecodeError, LookupError):
                continue
        return b.decode('gbk', 'replace')              # 兜底: C# 的 GBK 解码永不失败, 用 gbk+replace 对齐 (不再 utf-8-replace)
    except OSError:
        return None


def detect_format(lines):
    """1 = 词在前(Rime), 2 = 码在前, 0 = 未检测"""
    word_first = code_first = seen = 0
    for raw in lines:
        if seen >= 200:
            break
        t = raw.strip()
        if not t or skip_line(t):
            continue
        seen += 1
        if '\t' in t:
            word_first += 1
            continue
        sp = t.find(' ')
        if sp < 1:
            continue
        if is_pure_ascii(t[:sp]):
            code_first += 1
        else:
            word_first += 1
    if word_first == 0 and code_first == 0:
        return 0
    return 1 if word_first >= code_first else 2


def convert_file(text, fmt, acc):
    """转换并追加到 acc {code: [words]}; 返回 (skipped, trunc_codes, trunc_total)"""
    skipped = trunc_codes = trunc_total = 0
    for raw in text.split('\n'):
        t = raw.strip()
        if not t or skip_line(t):
            continue
        tab = '\t' in t
        fs = [f.strip() for f in (t.split('\t') if tab else t.split(' ')) if f.strip()]
        if len(fs) < 2:
            skipped += 1
            continue
        if is_all_digits(fs[-1]):
            fs = fs[:-1]                                # 尾权重字段
        if len(fs) < 2:
            skipped += 1
            continue
        code = None
        words = []
        if fmt == 1:                                    # 词在前: word code [weight]
            cd = fs[1].strip().lower()
            if valid_code(cd):
                code = cd
                words.append(fs[0])
            elif is_pure_ascii(fs[0]) and valid_code(fs[0].lower()):   # EN word + CN meanings
                code = fs[0].strip().lower()
                words = [w for w in fs[1:] if w]
            else:
                skipped += 1
                continue
        else:                                           # 码在前: code word word ...
            cd = fs[0].strip().lower()
            if not valid_code(cd):
                skipped += 1
                continue
            code = cd
            words = [w for w in fs[1:] if w]
        if code is None or not words:
            skipped += 1
            continue
        lst = acc.get(code)
        if lst is None:
            if len(acc) >= 500000:
                trunc_total += 1
                continue
            lst = []
            acc[code] = lst
        for w in words:
            if not w or w in lst:
                continue
            if ' ' in w:
                skipped += 1
                continue
            if len(lst) >= 300:
                trunc_codes += 1
                break
            lst.append(w)
    return skipped, trunc_codes, trunc_total


def load_import_base(path):
    """读现有 import 文件 -> {code: [words]} (重导入幂等).

    用 read_text 宽松解码: 这是**用户可手改**的文件 (记事本另存 ANSI 很常见), 严格 utf-8 会抛
    UnicodeDecodeError, 而 C# 的 File.ReadAllLines(UTF8) 是替换式解码永不抛 —— 不宽松就等于
    "导入对话框报一句看不懂的解码错误、什么都导不进去"。
    """
    acc = {}
    try:
        text = read_text(path)
    except OSError:
        return acc
    for raw in text.replace('\r\n', '\n').replace('\r', '\n').split('\n'):   # 行切分同 ReadAllLines
        t = raw.strip()
        if len(t) < 3:
            continue
        sp = t.find(' ')
        if sp < 1:
            continue
        k = t[:sp].strip().lower()
        lst = []
        for w in t[sp + 1:].split(' '):
            if w and w not in lst:
                lst.append(w)
        if k and lst:
            acc[k] = lst
    return acc


def write_import_file(path, acc):
    """写 import 文件: 'code w1 w2 ...' 每行, 按 code 排序, UTF-8 无 BOM, **LF**.

    行尾必须显式 LF: C# 是 `File.WriteAllText(..., UTF8Encoding(false))` + `sb.Append('\\n')`
    (裸 LF); python 的 `open(..., 'w')` 在 Windows 上会把 '\\n' 翻成 CRLF, 于是同一份导入
    在两种实现下产出不同字节 (两版读者都容忍 CRLF, 但仓库里的 import_*.txt 是跟踪文件, 会被搅乱)。
    """
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        for k in sorted(acc.keys()):
            f.write(k)
            for w in acc[k]:
                f.write(' ' + w)
            f.write('\n')


def suggest_target(file_name):
    """0=五笔 1=拼音 2=英汉"""
    n = (file_name or '').lower()
    if 'wubi' in n or '五笔' in n or n.startswith('wb') or '_wb' in n or '-wb' in n:
        return 0
    if 'english' in n or '英汉' in n or n.startswith('ec') or '_ec' in n or '-ec' in n:
        return 2
    if 'pinyin' in n or '拼音' in n or '双拼' in n or '全拼' in n or n.startswith('py') or '_py' in n or '-py' in n:
        return 1
    if n.endswith('.yaml') or n.endswith('.yml') or n.endswith('.dict'):
        return 0
    return 1


def fuzzy_variants(code):
    """单替换模糊音, 上限 16 (与 FuzzyVariants 一致)"""
    seen = set()
    out = []
    made = 0
    for pr in FUZZY_PAIRS:
        for side in range(2):
            frm, to = pr[side], pr[1 - side]
            pos = 0
            while made < 16:
                at = code.find(frm, pos)
                if at < 0:
                    break
                pos = at + 1
                v = code[:at] + to + code[at + len(frm):]
                if v not in seen:
                    seen.add(v)
                    out.append(v)
                    made += 1
    return out


def _atomic_write(path, text):
    """原子写文本(先 .tmp 再 os.replace), 避免写盘中断损坏关键数据文件."""
    tmp = path + '.tmp'
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(text)
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass


CACHE_VER = 5                    # v5: 第一段再加 char_wb/wb_by_len/word_freq (由码表派生的三张启动表,
                                 #     见 _build_core_extra); v4: 两段缓存 + 词典表 ec/ek/ev/ce 后台加载
CACHE_FILES = ('py.txt', 'wb.txt', 'ec.txt', 'trad.txt',
               'import_py.txt', 'import_wb.txt', 'import_ec.txt',
               'pywfreq.txt',
               'en-freq.txt')    # v5: word_freq 进缓存了, 签名必须覆盖 pywfreq.txt (否则改了语料不重建)
                                 # 第四十五轮: 英语常用词表也进签名 (换了词表 -> ce 要重排)


def dict_paths(dict_dir):
    return [os.path.join(dict_dir, n) for n in CACHE_FILES]


def cache_sig(dict_dir, data_dir=None):
    """索引缓存的"码表签名": 版本 + **词库目录** + 每个码表的 (size, mtime) + userwords.txt。

    只有这个签名变了才需要重建索引 (**词库没变就直接吃缓存**, 见 Engine._load_cache/__init__)。
    带上目录是必要的: 不带的话, 在"没有码表的目录"里跑出来的空索引缓存, 会在同一个
    DATA_DIR 下被另一个目录误命中(曾实际发生: 用户 DATA_DIR 里留下 75 字节空缓存)。
    **第五十一轮**: `userwords.txt` 也必须进签名 —— `reload()`(导入码表)会把"已合并用户词"的
    py/wb 写进缓存, 而 python 的签名原来只看码表, 于是删掉 userwords.txt 里的词后仍命中缓存,
    出现删不掉的"幽灵词" (C# 的缓存 md5 里是带 uwF 的, 这里对齐)。
    """
    files = []
    for p in dict_paths(dict_dir):
        try:
            files.append([os.path.getsize(p), int(os.path.getmtime(p))])
        except OSError:
            files.append(None)
    sig = {'ver': CACHE_VER, 'dir': os.path.normcase(os.path.abspath(dict_dir)), 'files': files}
    if data_dir:
        p = os.path.join(data_dir, 'userwords.txt')
        try:
            sig['uw'] = [os.path.getsize(p), int(os.path.getmtime(p))]
        except OSError:
            sig['uw'] = None
    return sig


def read_cache_sig(data_dir):
    """读 dict-cache.pkl.sig (小 JSON, 毫秒级; 缓存本体是 95MB, 不能为了判断而整份反序列化)."""
    try:
        import json
        with open(os.path.join(data_dir, 'dict-cache.pkl.sig'), encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return None


def _sig_match(saved, current):
    if not isinstance(saved, dict) or not isinstance(current, dict):
        return False
    if saved == current:
        return True
    s2 = dict(saved)
    c2 = dict(current)
    if isinstance(s2.get('dir'), str):
        s2['dir'] = os.path.normcase(s2['dir'])
    if isinstance(c2.get('dir'), str):
        c2['dir'] = os.path.normcase(c2['dir'])
    return s2 == c2


def cache_is_reusable(dict_dir, data_dir):
    """本机这次启动能不能直接用缓存 (与 Engine._load_cache 同源判定, 供启动提示复用)."""
    try:
        if not os.path.exists(os.path.join(data_dir, 'dict-cache.pkl')):
            return False
        return _sig_match(read_cache_sig(data_dir), cache_sig(dict_dir, data_dir))
    except Exception:
        return False


class Engine:
    CACHE_VER = CACHE_VER

    def _paths(self):
        return dict_paths(self.dict_dir)

    def _build(self):
        self.py = parse_dict(os.path.join(self.dict_dir, 'py.txt'))
        self.wb = parse_dict(os.path.join(self.dict_dir, 'wb.txt'))
        self._invalidate_rev_wb()                # 反查表(词->五笔码)后台构建, 码表变动即失效
        overlay_import(self.py, parse_dict(os.path.join(self.dict_dir, 'import_py.txt')))
        overlay_import(self.wb, parse_dict(os.path.join(self.dict_dir, 'import_wb.txt')))
        self.pk, self.pv = build_sorted(self.py)
        self.wk, self.wv = build_sorted(self.wb)
        self.char_py = build_char_py(self.py)
        self.acro = build_acro(self.py, self.char_py)
        self._build_core_extra()                 # 单字五笔码/码长分桶/语料词频: 冷建时算好, 好一起写进缓存
        self._build_ec()                         # 词典模式的表一起建好 (冷启动本来就是一次建全)

    def _build_ec(self):
        """建「词典」模式(3)那半张表 (ec 原始表 + 排序数组 + CN->EN 反查)."""
        self._ec_gen += 1          # 第五十一轮: 代数 +1 —— 让"正在后台读缓存段"的线程作废,
                                   # 否则它可能在 reload() 重建之后把旧表盖回来 (_ec_gen 原来是死字段)
        self.ec = parse_dict(os.path.join(self.dict_dir, 'ec.txt'))
        overlay_import(self.ec, parse_dict(os.path.join(self.dict_dir, 'import_ec.txt')))
        self.ek, self.ev = build_sorted(self.ec)
        _ranks = load_en_rank(self.dict_dir)
        self._en_rank_n = len(_ranks)                 # 探针/诊断用: 常用英语词表读进来多少个
        if not _ranks:
            print('[wgime] en-freq.txt 没读到 (译文退回"字母序第一个"旧行为)',
                  file=sys.stderr)
        self.ce = build_reverse(self.ec, _ranks)      # 第四十五轮: 按英语常用度排序+过滤
        self._ec_ready = True

    def _build_wb_len(self):
        """五笔码按长度分桶(用于 z 通配等长查询, 替代全表线性扫描).
        桶内必须按码 ordinal 升序 —— C# AddWubiWildcard 是 foreach(OrderBy(key)), 用字典插入序会让
        z 通配候选顺序和 C# 不一致 (见 AGENTS §11)."""
        self.wb_by_len = {}
        for k in sorted(self.wb.keys()):
            self.wb_by_len.setdefault(len(k), []).append(k)

    def _build_core_extra(self):
        """三张**只由码表派生**、启动必用、原来却每次重算的表 (第三十五轮):
        `char_wb`(单字→最长五笔码) / `wb_by_len`(按码长分桶) / `word_freq`(语料词频 pywfreq.txt)。

        它们原来写在 `_init_state()` 里, **每次启动**都要重算: 实测热启动 char_wb 707ms +
        wb_by_len 61ms + pywfreq.txt 155ms ≈ 0.92s —— 正是"启动头几秒"(钩子还没装)那一段。
        三张表启动后只读(运行时不改), 依赖的输入只有 wb.txt/import_wb.txt/pywfreq.txt
        (都进了 CACHE_FILES 签名), 所以跟核心表一起进缓存第一段: 多 2.2MB + 反序列化 ~38ms,
        换掉每次启动近 1 秒。**桶内順序必须原样保留**(ordinal 升序, 同 C# OrderBy, 见 AGENTS §11)。
        """
        self.char_wb = {}
        for code in sorted(self.wb.keys()):
            if len(code) < 2:
                continue
            for w in self.wb[code].split(' '):
                if len(w) == 1 and (w not in self.char_wb or len(code) > len(self.char_wb[w])):
                    self.char_wb[w] = code
        self._build_wb_len()
        # 造句词频 (pywfreq.txt: word:freq)
        self.word_freq = {}
        self.word_freq_total = 0
        try:
            # 第五十一轮: 走 read_text 宽松解码 —— 用户把 pywfreq.txt 另存为 ANSI/GBK 时,
            # 严格 utf-8 抛的 UnicodeDecodeError **不是 OSError**, 会一路穿到 Engine.__init__,
            # 表现为"启动直接崩"(AGENTS §28)。同目录其它码表都是宽松读, 只有这里漏了。
            for line in read_text(os.path.join(self.dict_dir, 'pywfreq.txt')).split('\n'):
                line = line.strip()
                c = line.rfind(':')
                if c < 1:
                    continue
                try:
                    n = int(line[c + 1:])
                except ValueError:
                    continue
                self.word_freq[line[:c]] = n
                self.word_freq_total += n
        except OSError:
            pass
        self._core_extra_ready = True

    def __init__(self, dict_dir, data_dir):
        t0 = time.time()
        self.data_dir = data_dir
        self.dict_dir = dict_dir
        self._rev_wb = None                      # 反查表(词->五笔码)后台构建, 见 warm_rev_wb/rev_wb_code
        self._rev_gen = 0                        # 反查表代数: 码表变了 +1, 让在飞的构建结果失效
        self._rev_thread = None
        self._ec_ready = False                   # 词典表(ec/ek/ev/ce)是否已就绪 (缓存第二段/冷建)
        self._ec_off = None                      # 缓存里词典表的偏移 (没读到就是 None)
        self._ec_gen = 0
        self._ec_thread = None
        self._ec_fail = False                    # 词典表两条路都失败: 打住, 别每次按键都重试
        self._en_rank_n = 0                      # en-freq.txt 常用词数 (只有冷建/重建走 _build_ec 时才填;
                                                 # 吃缓存时留在 0 —— 诊断别拿它当"表在不在"的判据)
        self._core_extra_ready = False           # char_wb/wb_by_len/word_freq 是否已就绪(缓存第一段/冷建)
        self.learn_k = DEFAULT_LEARN_K   # 全量学习词频排序权重 (config learnk, main.py 覆盖)
        self.recent_k = DEFAULT_RECENT_K  # 近期热度排序权重 (config recentk)
        self.assoc_enabled = True        # config assoc (main.apply_config 同步): 关掉则不学也不显示联想
        os.makedirs(data_dir, exist_ok=True)
        if not self._load_cache(self._paths()):
            self._build()
            self._save_cache(self._paths())
        self.load_ms = (time.time() - t0) * 1000
        self._init_state()
        try:
            if hasattr(gc, 'freeze'):
                gc.freeze()
            gc.set_threshold(2000, 20, 20)
        except Exception:
            pass

    def _merge_user_words(self):
        """把 userwords.txt 增量合并进候选表与索引 (避免每次启动全量排序 30 万条码表耗时 1-2s)."""
        if not self.user_words:
            return
        if len(self.user_words) > 2000:
            for w, c in self.user_words.items():
                cur = self.py.get(c)
                if cur:
                    if (' ' + cur + ' ').find(' ' + w + ' ') < 0:
                        self.py[c] = cur + ' ' + w
                else:
                    self.py[c] = w
            self.pk, self.pv = build_sorted(self.py)
            wb_changed = False
            for w in self.user_words:
                wbc = self.wubi_code_for(w)
                if not wbc:
                    continue
                curw = self.wb.get(wbc)
                if curw and (' ' + curw + ' ').find(' ' + w + ' ') >= 0:
                    continue
                self.wb[wbc] = (curw + ' ' + w) if curw else w
                wb_changed = True
            if wb_changed:
                self.wk, self.wv = build_sorted(self.wb)
                self._invalidate_rev_wb()
            self.acro = build_acro(self.py, self.char_py)
            return

        def _upsert_sorted(ks, vs, code, val):
            idx = bisect.bisect_left(ks, code)
            if idx < len(ks) and ks[idx] == code:
                vs[idx] = val
            else:
                ks.insert(idx, code)
                vs.insert(idx, val)

        wb_changed = False
        for w, c in self.user_words.items():
            cur = self.py.get(c)
            if cur:
                if (' ' + cur + ' ').find(' ' + w + ' ') < 0:
                    nv = cur + ' ' + w
                    self.py[c] = nv
                    _upsert_sorted(self.pk, self.pv, c, nv)
            else:
                self.py[c] = w
                _upsert_sorted(self.pk, self.pv, c, w)
            # 增量补充简拼索引 (与 build_acro 一致: 2..6 字全汉字)
            if 2 <= len(w) <= 6 and is_all_cjk(w):
                parts = []
                for ch in w:
                    ps = self.char_py.get(ch)
                    if not ps:
                        parts = None
                        break
                    parts.append(ps[0][0])
                if parts:
                    ak = ''.join(parts)
                    lst = self.acro.get(ak)
                    if lst is None:
                        self.acro[ak] = [w]
                    elif w not in lst and len(lst) < 200:
                        lst.append(w)
            wbc = self.wubi_code_for(w)
            if wbc:
                curw = self.wb.get(wbc)
                if not (curw and (' ' + curw + ' ').find(' ' + w + ' ') >= 0):
                    nw = (curw + ' ' + w) if curw else w
                    self.wb[wbc] = nw
                    _upsert_sorted(self.wk, self.wv, wbc, nw)
                    wb_changed = True
        if wb_changed:
            self._invalidate_rev_wb()

    def reload(self):
        """导入码表后热重载: 重建索引 + 刷新缓存 + 重放用户词(否则已造用户词丢失)."""
        self._build()          # 含 _build_core_extra: char_wb/wb_by_len/word_freq 一并重建
        self._merge_user_words()
        self._save_cache(self._paths())

    def _cache_sig(self, paths):
        return cache_sig(self.dict_dir, self.data_dir)

    def _sig_path(self):
        return self._cache_path() + '.sig'

    def _cache_path(self):
        return os.path.join(self.data_dir, 'dict-cache.pkl')

    def _drop_sig(self):
        """缓存失效时同时删掉侧车签名, 否则启动提示会以为"缓存可用"而不再显示加载窗."""
        try:
            os.remove(self._sig_path())
        except OSError:
            pass

    def _load_cache(self, paths):
        """读缓存. 缓存文件里是**两段 pickle**: 第一段=拼音/五笔用得上的核心表,
        第二段=只有「词典」模式(3)才用的 ec/ek/ev/ce (实测 46MB / 1.2s, 占整份一半)。

        启动只同步读第一段 (实测 2.07s -> 0.98s), 第二段留到真正切到词典模式时后台加载 ——
        这段时间正是"启动头几秒", 少占 1.1s 就能早点让输入法可用 (钩子是引擎就绪后才装的)。
        """
        try:
            import pickle
            with open(self._cache_path(), 'rb') as f:
                obj = pickle.load(f)
                off = f.tell()                       # 第二段(词典表)的偏移; 文件只有一段时指向 EOF
            # 完整性由 sig(版本+词库目录+码表 size/mtime) + pickle 加载异常保底;
            # 之前对 95MB data 全量 pickle.dumps 算 md5 严重拖慢启动(~1s+), 已移除
            if obj.get('ver') != self.CACHE_VER or not _sig_match(obj.get('sig'), self._cache_sig(paths)):
                self._drop_sig()
                return False
            (self.py, self.pk, self.pv, self.wb, self.wk, self.wv,
             self.char_py, self.acro,
             self.char_wb, self.wb_by_len, self.word_freq, self.word_freq_total) = obj['data']
            self._core_extra_ready = True        # char_wb/wb_by_len/word_freq 已随第一段拿到
            if not self.py and not self.wb:
                # 空索引缓存 (码表目录里没有码表时写下的): 当命中就等于"永远没有词库", 必须重建并提示
                print('[wgime] 缓存里是空索引 (码表目录 %s 里没有 py/wb.txt), 忽略它并重建'
                      % self.dict_dir, file=sys.stderr)
                self._drop_sig()
                return False
            self._ec_off = off
            self._ec_ready = False
            self.ec = self.ek = self.ev = self.ce = None
            return True
        except Exception as e:
            print('[wgime] dict-cache load failed: %r' % (e,), file=sys.stderr)   # 缓存损坏时留痕, 便于排查
            self._drop_sig()
            return False

    # ---------- 词典模式(3)那半张表: 后台加载, 不阻塞输入 ----------
    def ensure_ec(self):
        """词典表就绪检查: 没就绪就在后台线程里加载 (mode 3 在加载完成前先返回空候选)."""
        if (self._ec_ready or self._ec_thread is not None
                or self._ec_off is None or self._ec_fail):
            return
        t = threading.Thread(target=self._ec_worker, args=(self._ec_gen, self._ec_off),
                             name='WgImeDictEc', daemon=True)
        self._ec_thread = t
        t.start()

    def warm_ec(self):
        """启动后主动预热词典表 (main 在钩子装好后调用): 「译文」默认开着, 等用户第一次打英文/
        查译时通常已就绪, 不必"首查空候选几秒"。后台加载会让出 GIL, 不拖慢按键 (实测加载期间每键 4-29ms)。"""
        self.ensure_ec()

    def _ec_worker(self, gen, off):
        ec = ek = ev = ce = None
        try:
            import pickle
            with open(self._cache_path(), 'rb') as f:
                f.seek(off)
                # 用"会让出 GIL 的读取器"反序列化: _pickle 每次 read() 都释放 GIL, 这里在两次 read
                # 之间 sleep 一小会儿 —— 46MB 那半张表在后台加载时, 主线程(按键/候选条)照样能跑,
                # 不会被这一整块 C 级反序列化饿住 (否则就是"打字卡")。
                ec, ek, ev, ce = pickle.load(_YieldingReader(f))
        except Exception as e:
            print('[wgime] 词典表缓存段读取失败: %r; 改从码表重建' % (e,), file=sys.stderr)
        if gen == self._ec_gen and not self._ec_ready:
            if ec is not None:
                self.ec, self.ek, self.ev, self.ce = ec, ek, ev, ce
                self._ec_ready = True
            else:
                try:
                    self._build_ec()          # 兜底: 仍在本后台线程里从码表重建(绝不回主线程阻塞输入)
                except Exception as e2:
                    # 重建也失败: 记住别再重试 —— 否则词典模式每按一键就起一个读 24MB 码表的线程
                    self._ec_fail = True
                    print('[wgime] 词典表重建失败: %r (词典模式将没有候选)' % (e2,), file=sys.stderr)
        try:
            if self._ec_ready and hasattr(gc, 'freeze'):
                gc.freeze()
        except Exception:
            pass
        if self._ec_thread is threading.current_thread():
            self._ec_thread = None          # 只清自己那一格 (第五十一轮: 被失效后已起新线程时别抹掉它)

    def _load_ec_sync(self):
        """同步把词典表弄到手 (只在写缓存/重建这类必须完整的场合调用, 输入路径绝不走这里)."""
        if self._ec_ready:
            return
        if self._ec_off is not None:
            try:
                import pickle
                with open(self._cache_path(), 'rb') as f:
                    f.seek(self._ec_off)
                    self.ec, self.ek, self.ev, self.ce = pickle.load(f)
                self._ec_ready = True
                return
            except Exception:
                pass
        self._build_ec()                                  # 兜底: 直接从码表重算

    def _save_cache(self, paths):
        try:
            import pickle
            if not self.py and not self.wb:
                # 一个码表都没读到 -> 绝不写这个"空索引"缓存: 写下去下次启动会把它当有效缓存,
                # 表现为"词库凭空没了/没有候选"而且毫无提示(用户 DATA_DIR 里那个 75 字节缓存就是这么来的)。
                print('[wgime] 未读到任何码表 (%s): 跳过写索引缓存; 请确认 py.txt/wb.txt/ec.txt 在词库目录里'
                      % self.dict_dir, file=sys.stderr)
                return
            if not self._ec_ready:
                self._load_ec_sync()                      # 缓存必须两段齐全, 否则下次词典模式没表
            if not self._core_extra_ready:
                self._build_core_extra()                  # 第一段也必须带齐三张派生表
            obj = {'ver': self.CACHE_VER, 'sig': self._cache_sig(paths),
                   'data': (self.py, self.pk, self.pv, self.wb, self.wk, self.wv,
                            self.char_py, self.acro,
                            self.char_wb, self.wb_by_len, self.word_freq, self.word_freq_total)}
            tmp = self._cache_path() + '.tmp'
            with open(tmp, 'wb') as f:
                pickle.dump(obj, f, protocol=pickle.HIGHEST_PROTOCOL)
                # 第二段: 词典模式(3)那半张表, 打成一个 pickle (四个部件放一起才能共享字符串去重,
                # 拆成 4 个 pickle 会让缓存从 90MB 涨到 122MB)
                pickle.dump((self.ec, self.ek, self.ev, self.ce), f, protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(tmp, self._cache_path())
            self._write_sig(self._cache_sig(paths))
        except Exception as e:
            print('[wgime] dict-cache save failed: %r' % (e,), file=sys.stderr)   # 别静默: 存不下会导致每次启动重建
            try:
                os.remove(self._cache_path() + '.tmp')     # 第五十一轮: 别把 ~95MB 的半截缓存留在用户目录
            except OSError:
                pass

    def _write_sig(self, sig):
        try:
            import json
            tmp = self._sig_path() + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(sig, f)
            os.replace(tmp, self._sig_path())
        except Exception:
            pass

    def _init_state(self):
        # 词频: 分模式桶 + 合并视图
        self.freq_m = [dict(), dict(), dict()]
        self.lastpick_m = [dict(), dict(), dict()]
        self.freq = {}
        # 近期热度 (滑动窗口): 反映最近使用习惯, 自动过期
        self.freq_recent = [dict(), dict(), dict()]
        self.recent_log = deque()
        self._load_freq()
        self.freq_dirty = 0
        self.last_save = time.time()
        self._save_lock = threading.RLock()   # 词频/联想/近期状态锁(可重入): learn+save_freq 共用, 防保存线程遍历活 dict 时被写侧打断
        self._write_lock = threading.Lock()   # 落盘串行锁: 防止多个 save_freq 后台线程同时写文件
        self._saving = False
        self._py_best_cache = {}              # best_sentence 片段缓存: seg -> (best_word, best_freq_score)
        # 用户词 (五笔反查字表: 最长码)
        self.user_words = self.load_user_words()
        self._merge_user_words()
        # 单字五笔码 / 按码长分桶 / 语料词频(word_freq): 只依赖码表, 已随缓存第一段拿到;
        # 只有冷建/旧缓存/换词库时才在这里现算 (省热启动 ~0.92s, 见 _build_core_extra)
        if not self._core_extra_ready:
            self._build_core_extra()
        self.log_total_w = math.log(max(self.word_freq_total, 1000))
        # 联想 (commit 二元组)
        self.assoc = {}
        self._load_assoc()
        # 繁简
        self.trad_map = None
        tp = os.path.join(self.dict_dir, 'trad.txt')
        try:
            with open(tp, encoding='utf-8-sig') as f:
                lines = f.read().split('\n')
            self.trad_map = {}
            for i in range(min(len(lines[0]), len(lines[1]))):
                if lines[0][i] not in self.trad_map:
                    self.trad_map[lines[0][i]] = lines[1][i]
        except (OSError, IndexError, UnicodeError):
            self.trad_map = None

    # ---------- freq / lastpick persistence (与 C# 版同格式, 可互换) ----------
    def _load_freq(self):
        for m in range(3):
            p = os.path.join(self.data_dir, 'userdict_%s.txt' % MODE_SUFFIX[m])
            try:
                for line in read_text(p).split('\n'):
                    line = line.rstrip('\r')        # 第五十轮: read_text 是二进制解码, CRLF 的 \r 会留在行尾
                    sp = line.rfind(' ')
                    if sp < 1:
                        continue
                    try:
                        n = int(line[sp + 1:])
                    except ValueError:
                        continue
                    self.freq_m[m][line[:sp]] = n
            except OSError:
                pass
            p = os.path.join(self.data_dir, 'lastpick_%s.txt' % MODE_SUFFIX[m])
            try:
                for line in read_text(p).split('\n'):
                    # 第五十轮: **行尾 \r 绝不能进值**. C# 版 File.WriteAllLines 写 CRLF, python 的
                    # text 模式写盘也翻成 CRLF, 而 read_text 走二进制解码(不做 universal newlines),
                    # 于是 \r 会被当成词的一部分存起来; 存盘时再翻一个 \n -> 每轮 载入/存盘 长一个 \r
                    # (用户实测 lastpick_mix.txt 里 "bm 出\r\r\r\r..."), 更严重的是 candidates() 的
                    # LastPick 置顶是 `lp in cands` 字符串比较 -> 值带 \r 永远不相等, 置顶静默失效.
                    line = line.rstrip('\r')
                    sp = line.find(' ')
                    if sp < 1:
                        continue
                    self.lastpick_m[m][line[:sp]] = line[sp + 1:]
            except OSError:
                pass
        for b in self.freq_m:
            for k, v in b.items():
                self.freq[k] = self.freq.get(k, 0) + v

    def learn(self, code, w, mode):
        if not w:
            return
        spawn = False
        with self._save_lock:
            self.freq[w] = self.freq.get(w, 0) + 1
            if len(self.freq) > 90000:
                self.freq.pop(next(iter(self.freq)))
            if 0 <= mode < 3:
                fb = self.freq_m[mode]
                fb[w] = fb.get(w, 0) + 1
                if len(fb) > 30000:
                    fb.pop(next(iter(fb)))
                if code:
                    lb = self.lastpick_m[mode]
                    lb[code] = w
                    if len(lb) > 30000:
                        lb.pop(next(iter(lb)))
            self.freq_dirty += 1
            if not self._saving and (self.freq_dirty >= 50 or time.time() - self.last_save >= 5):
                self.freq_dirty = 0
                self.last_save = time.time()
                self._saving = True
                spawn = True
        if spawn:
            threading.Thread(target=self.save_freq, daemon=True).start()

    # ---------- 近期热度 (滑动窗口) + 误学回滚 ----------
    def touch_recent(self, mode, w):
        """近期热度: 上屏即计一次; recent_log 超 RE_CAP 时溢出最旧, 自动过期."""
        if mode >= 3 or not w:
            return
        with self._save_lock:
            self.recent_log.append((mode, w))
            fr = self.freq_recent[mode]
            fr[w] = fr.get(w, 0) + 1
            if len(self.recent_log) > RE_CAP:
                om, ow = self.recent_log.popleft()
                n = self.freq_recent[om].get(ow, 0)
                if n <= 1:
                    self.freq_recent[om].pop(ow, None)
                else:
                    self.freq_recent[om][ow] = n - 1

    def _untouch_recent(self, mode, w):
        """误学回滚: 从近期窗口移除该词一次."""
        if mode >= 3 or not w:
            return
        with self._save_lock:
            try:
                self.recent_log.remove((mode, w))
            except ValueError:
                pass
            n = self.freq_recent[mode].get(w, 0)
            if n <= 1:
                self.freq_recent[mode].pop(w, None)
            else:
                self.freq_recent[mode][w] = n - 1

    def unlearn(self, w, code, mode):
        """误学回滚: 撤销一次主动学习 (learn 的逆操作) + 近期窗口回滚."""
        def dec(d, k):
            n = d.get(k)
            if n is None:
                return
            if n <= 1:
                d.pop(k, None)
            else:
                d[k] = n - 1
        with self._save_lock:
            dec(self.freq, w)
            if 0 <= mode < 3:
                dec(self.freq_m[mode], w)
                lb = self.lastpick_m[mode]
                if lb.get(code) == w:            # 只回滚**自己写的那条**: 期间又学了别的词就别抹掉它
                    lb.pop(code, None)           # (第五十一轮: 原来是无条件 pop, 会抹掉更新的置顶)
                self._untouch_recent(mode, w)
            self.freq_dirty += 1   # 消费掉回滚, 触发后续落盘

    # ---------- 造句 (BestSentence: 单字/词一元格架, score=sum(log(f+1))-edges*log_total) ----------
    def best_sentence(self, code):
        n = len(code)
        if n < 4 or n > 32:
            return None
        NEG = float('-inf')
        best = [0.0] + [NEG] * n
        frm = [0] * (n + 1)
        word = [''] * (n + 1)
        for i in range(n):
            if best[i] == NEG:
                continue
            for ln in range(1, min(12, n - i) + 1):
                seg = code[i:i + ln]
                cached = self._py_best_cache.get(seg)
                if cached is None:
                    val = self.py.get(seg)
                    if val is None:
                        self._py_best_cache[seg] = False
                        continue
                    bw, bwf = None, -1
                    for t in val.split(' '):
                        f = self.word_freq.get(t, 0)
                        if f > bwf:
                            bwf, bw = f, t
                    if bw is None:
                        self._py_best_cache[seg] = False
                        continue
                    cached = (bw, math.log(bwf + 1) - self.log_total_w)
                    if len(self._py_best_cache) > 50000:
                        self._py_best_cache.clear()
                    self._py_best_cache[seg] = cached
                elif cached is False:
                    continue
                bw, delta = cached
                sc = best[i] + delta
                if sc > best[i + ln]:
                    best[i + ln] = sc
                    frm[i + ln] = i
                    word[i + ln] = bw
        if best[n] == NEG:
            return None
        parts = []
        p = n
        while p > 0:
            parts.append(word[p])
            p = frm[p]
        return ''.join(reversed(parts))

    # ---------- 联想 (与 C# Assoc 一致: prev commit -> cur counts) ----------
    def learn_assoc(self, prev, cur):
        if not self.assoc_enabled:                       # config assoc=0 / 托盘关闭: 不学习 (对齐 C# LearnAssoc)
            return
        if not prev or not cur or prev == cur or len(prev) > 8 or len(cur) > 8:
            return
        if not is_all_cjk(prev) or not is_all_cjk(cur):
            return
        with self._save_lock:
            m = self.assoc.get(prev)
            if m is None:
                if len(self.assoc) >= 20000:
                    self.assoc.pop(next(iter(self.assoc)))
                m = {}
                self.assoc[prev] = m
            m[cur] = m.get(cur, 0) + 1
            if len(m) > 12:                              # 超上限: 丢最弱
                weak = min(m, key=lambda k: m[k])
                del m[weak]
            self.freq_dirty += 1

    def get_assoc(self, w, limit=9):
        if not self.assoc_enabled:                       # 关闭联想时不提供候选 (对齐 C# ShowAssoc 的 AssocEnabled 判断)
            return []
        m = self.assoc.get(w)
        if not m:
            return []
        return [k for k, _ in sorted(m.items(), key=lambda kv: -kv[1])[:limit]]

    def _load_assoc(self):
        try:
            for line in read_text(os.path.join(self.data_dir, 'assoc.txt')).split('\n'):
                tab = line.find('\t')
                if tab < 1:
                    continue
                m = {}
                for t in line[tab + 1:].strip().split(' '):
                    c = t.rfind(':')
                    if c < 1:
                        continue
                    try:
                        m[t[:c]] = int(t[c + 1:])
                    except ValueError:
                        pass
                if m:
                    self.assoc[line[:tab]] = m
        except OSError:
            pass

    # (第五十一轮: 删掉了死代码 `_save_assoc` —— 联想落盘只有 `save_freq` 一处, 两份序列化逻辑
    #  改一处漏一处的风险比省几行大)

    def save_freq(self):
        # 锁内仅做浅拷贝，写盘串行化且原子替换，避免与主线程抢锁及并发写坏文件。
        try:
            with self._write_lock:
                try:
                    with self._save_lock:
                        freq_items = [list(self.freq_m[m].items()) for m in range(3)]
                        last_items = [list(self.lastpick_m[m].items()) for m in range(3)]
                        assoc_items = [(k, v.copy()) for k, v in self.assoc.items()]
                except (OSError, RuntimeError, ValueError):
                    return
                try:
                    snaps = [sorted(items, key=lambda kv: -kv[1])[:20000] for items in freq_items]
                    lasts = [items[:20000] for items in last_items]
                    assoc_snap = sorted(assoc_items, key=lambda kv: -sum(kv[1].values()))[:20000]
                    for freq_rows, last_rows, suffix in zip(snaps, lasts, MODE_SUFFIX):
                        _atomic_write(os.path.join(self.data_dir, 'userdict_%s.txt' % suffix),
                                      '\n'.join('%s %d' % (k, v) for k, v in freq_rows) + ('\n' if freq_rows else ''))
                        _atomic_write(os.path.join(self.data_dir, 'lastpick_%s.txt' % suffix),
                                      '\n'.join('%s %s' % (k, v) for k, v in last_rows) + ('\n' if last_rows else ''))
                    assoc_lines = []
                    for k, m in assoc_snap:
                        tops = sorted(m.items(), key=lambda kv: -kv[1])[:8]
                        assoc_lines.append('%s\t%s' % (k, ' '.join('%s:%d' % (w, c) for w, c in tops)))
                    _atomic_write(os.path.join(self.data_dir, 'assoc.txt'),
                                  '\n'.join(assoc_lines) + ('\n' if assoc_lines else ''))
                except (OSError, RuntimeError, ValueError):
                    pass
        finally:
            with self._save_lock:
                self._saving = False

    # ---------- candidate assembly (对齐 ShowCharatar) ----------
    def candidates(self, keys, mode, py_code=None):
        """返回 (cands, exact_wubi, extendable). py_code: 双拼展开后的全拼 (mode<2 拼音侧用).
        造句/动态rq/vf/应用启动/短语在 wgime.py refresh 层."""
        if py_code is None:
            py_code = keys
        cands = []
        exact_wubi = [False]
        extendable = [False]

        def add(val):
            for t in val.split(' '):
                if len(cands) >= CAND_CAP:
                    break
                if t and t not in cands:
                    cands.append(t)

        def add_from_dict(d, ks, vs, is_wubi, code):
            exact = d.get(code)
            if exact is not None:
                if is_wubi:
                    exact_wubi[0] = True
                add(exact)
            i = bisect.bisect_left(ks, code)
            while i < len(ks) and ks[i].startswith(code) and len(cands) < CAND_CAP:
                if ks[i] != code:
                    extendable[0] = True
                    for t in vs[i].split(' '):      # 前缀匹配: 只收单字
                        if len(cands) >= CAND_CAP:
                            break
                        if len(t) == 1 and t not in cands:
                            cands.append(t)
                i += 1

        if not keys:
            return cands, False, False
        # 注意: 英汉表(ec)只在「词典」模式参与 (对齐 C# AddTranslate); 拼音/混合模式查 ec 会让
        # 打 no/shi/it 之类时串进"不/没有/信息论"等词典释义, 把真正的拼音候选顶掉.
        if mode == 0:
            add_from_dict(self.wb, self.wk, self.wv, True, keys)
            add_from_dict(self.py, self.pk, self.pv, False, py_code)
        elif mode == 1:
            add_from_dict(self.py, self.pk, self.pv, False, py_code)
        elif mode == 2:
            add_from_dict(self.wb, self.wk, self.wv, True, keys)
        else:
            # 词典: EN->CN 精确 + 前缀(每个命中词的全部释义, 对齐 C# AddCands), CN->EN 经全拼/简拼反查
            if not self._ec_ready:
                self.ensure_ec()          # 词典表在后台加载(半份缓存 ~1.2s): 先给空候选, 别卡住按键
                return cands, False, False
            exact = self.ec.get(keys)
            if exact is not None:
                add(exact)
            i = bisect.bisect_left(self.ek, keys)
            while i < len(self.ek) and self.ek[i].startswith(keys) and len(cands) < CAND_CAP:
                if self.ek[i] != keys:
                    add(self.ev[i])
                i += 1
            cn_words = []
            exact = self.py.get(keys)
            if exact:
                for w in exact.split(' '):
                    if w not in cn_words:
                        cn_words.append(w)
            for w in self.acro.get(keys, []):
                if w not in cn_words:
                    cn_words.append(w)
            for cn in cn_words:
                en = self.ce.get(cn)
                if en:
                    add(en)
        if mode < 2:
            for w in self.acro.get(py_code, []):
                if len(cands) >= CAND_CAP:
                    break
                if len(py_code) >= 2 and w not in cands:
                    cands.append(w)
            if len(cands) < PAGE_SIZE:
                for v in fuzzy_variants(py_code):
                    exact = self.py.get(v)
                    if exact:
                        add(exact)
                    if len(cands) >= CAND_CAP:
                        break
        # 字频排序 (稳定): 语料先验 word_freq + 全量学习词频×learn_k + 近期热度×recent_k
        # → 常见词天然靠前; 主动选过的词(learn)往上顶; 最近常打的词(近期滑动窗口)也靠前
        fb = self.freq_m[mode] if mode < 3 else self.freq
        fr = self.freq_recent[mode] if mode < 3 else {}
        if len(cands) > 1 and (fb or self.word_freq or fr):
            cands = sorted(cands, key=lambda w: -(
                self.word_freq.get(w, 0)
                + fb.get(w, 0) * self.learn_k
                + fr.get(w, 0) * self.recent_k))
        if len(cands) > 1 and mode < 3:
            lp = self.lastpick_m[mode].get(keys)
            if lp and lp in cands:
                cands.remove(lp)
                cands.insert(0, lp)
        # 五笔 z 通配 (仅纯五笔模式, 追加在最后, 不参与排序) —— 用码长分桶索引, 只扫等长桶
        if mode == 2 and 'z' in keys:
            for k in self.wb_by_len.get(len(keys), []):
                if len(cands) >= CAND_CAP:
                    break
                ok = True
                for i, ch in enumerate(k):
                    if keys[i] != 'z' and ch != keys[i]:
                        ok = False
                        break
                if ok:
                    for t in self.wb[k].split(' '):
                        if len(cands) >= CAND_CAP:
                            break
                        if t and t not in cands:
                            cands.append(t)
        return cands, exact_wubi[0], extendable[0]

    def to_trad(self, s, enabled):
        if not enabled or not self.trad_map or not s:
            return s
        return ''.join(self.trad_map.get(c, c) for c in s)

    # ---------- 用户词 (与 C# AddUserWord/LoadUserWords 同格式) ----------
    def load_user_words(self):
        uw = {}
        try:
            for raw in read_text(os.path.join(self.data_dir, 'userwords.txt')).split('\n'):
                t = raw.strip()
                sp = t.find(' ')
                if sp < 1:
                    continue
                for w in t[sp + 1:].split(' '):
                    if w:
                        uw[w] = t[:sp]
        except OSError:
            pass
        return uw

    def save_user_words(self):
        try:
            by_code = {}
            for w, c in self.user_words.items():
                by_code.setdefault(c, []).append(w)
            text = ''.join('%s %s\n' % (c, ' '.join(ws)) for c, ws in by_code.items())
            _atomic_write(os.path.join(self.data_dir, 'userwords.txt'), text)   # 原子写, 防损坏
        except OSError:
            pass

    def add_user_words_batch(self, words):
        """批量造词 (对齐 C# BatchAddWords): 一次性注入 + 一次排序 + 一次落盘. 返回 (added, skipped)."""
        added = 0
        skipped = 0
        if not words:
            return added, skipped
        wb_changed = False
        new_ini = {}
        for word in words:
            if word in self.user_words:
                skipped += 1
                continue
            code = self.code_for(word)
            if code is None:
                skipped += 1
                continue
            cur = self.py.get(code)
            if cur and (' ' + cur + ' ').find(' ' + word + ' ') >= 0:
                skipped += 1
                continue
            self.user_words[word] = code
            self.py[code] = (cur + ' ' + word) if cur else word
            wbc = self.wubi_code_for(word)                  # 双注册: 同时进五笔表
            if wbc:
                curw = self.wb.get(wbc)
                if not (curw and (' ' + curw + ' ').find(' ' + word + ' ') >= 0):
                    self.wb[wbc] = (curw + ' ' + word) if curw else word
                    wb_changed = True
            ini = []
            ok = True
            for ch in word:
                ps = self.char_py.get(ch)
                if ps:
                    ini.append(ps[0][0])
                else:
                    ok = False
                    break
            if ok:
                lst = new_ini.setdefault(''.join(ini), [])
                if word not in lst:
                    lst.append(word)
            added += 1
        if added:
            self.pk, self.pv = build_sorted(self.py)
            if wb_changed:
                self.wk, self.wv = build_sorted(self.wb)
                self._invalidate_rev_wb()            # 五笔表变了, 反查表失效
            for k, ws in new_ini.items():
                lst = self.acro.setdefault(k, [])
                for w in ws:
                    if w not in lst:
                        lst.append(w)
            self.save_user_words()
        return added, skipped

    def remove_user_words(self, words):
        """删除用户词 (对齐 C# ManageUserWords): 从 userwords.txt 移除并落盘; 返回删除数.
        调用方随后 engine.reload() 才会把已合进 self.py 的词真正去掉 (对齐 C# BuildDicts+ApplySwap)."""
        n = 0
        for w in words:
            if self.user_words.pop(w, None) is not None:
                n += 1
        if n:
            self.save_user_words()
        return n

    def code_for(self, w):
        """全拼码 (CodeFor: 每字取第一个拼音)"""
        out = []
        for ch in w:
            ps = self.char_py.get(ch)
            if not ps:
                return None
            out.append(ps[0])
        return ''.join(out)

    def translate_hint(self, w):
        """**离线**词典译文 (不打网络, 不阻塞输入): 中文词 -> 英文 (ce 反查表), 英文词 -> 中文 (ec).

        「译文」选项用 (main._with_code 挂在候选后面): 只给**单词**词条 (ec/ce 就是词条表);
        多义项只取第一个, 避免候选被译文撑长。词典表没就绪(后台还在加载)就返回 None。"""
        if not self._ec_ready:
            return None
        try:
            if is_all_cjk(w) and len(w) >= 2:
                t = self.ce.get(w)
            elif w.isascii() and w.isalpha() and len(w) >= 2:
                t = self.ec.get(w.lower()) or self.ec.get(w)
            else:
                return None
            return t.split(' ')[0] if t else None
        except Exception:
            return None

    def rev_wb_code(self, w):
        """反查: 词 -> 五笔码. **绝不阻塞输入路径** —— 建表(30 万码, 实测 ~1.2s)放后台线程:
        还没建好时返回 None(候选上暂时不显示反查码), 建好后自动生效。

        (原来是"首次调用同步建表", 而 showcode=1 是 config.txt 的**默认值**, 于是**每次启动的第一下按键**
         都要卡 ~1.2s —— 用户感受到的就是"开始那几秒打字卡/打不出字"。)
        """
        rev = self._rev_wb
        if rev is None:
            self.warm_rev_wb()
            return None
        return rev.get(w)

    def warm_rev_wb(self):
        """预热反查表 (showcode 开着才有意义): 起后台线程, 不阻塞主线程/输入."""
        if self._rev_wb is not None or self._rev_thread is not None:
            return
        t = threading.Thread(target=self._rev_wb_worker, args=(self._rev_gen,), name='WgImeRevWb', daemon=True)
        self._rev_thread = t
        t.start()

    def _rev_wb_worker(self, gen):
        try:
            rev = build_rev_wb(self.wb)
        except Exception:
            rev = {}
        if gen == self._rev_gen and self._rev_wb is None:      # 期间码表没被改过才装上
            self._rev_wb = rev
        if self._rev_thread is threading.current_thread():
            self._rev_thread = None        # 只清自己那一格: 失效后又起了新线程时别把它的占位抹掉

    def _invalidate_rev_wb(self):
        """码表变了: 反查表作废, 并让在飞的构建结果失效 (代数 +1).

        第五十一轮: **不再清 `_rev_thread`** —— 老线程可能还在跑, 清了会让 `warm_rev_wb` 又起一个
        并发构建(实测并发峰值 2: 白烧 CPU/内存, 挤输入路径)。老线程收尾时只清它自己那一格。
        """
        self._rev_wb = None
        self._rev_gen = getattr(self, '_rev_gen', 0) + 1

    def wubi_code_for(self, w):
        """五笔 86 构词码 (WubiCodeFor)"""
        n = len(w)
        if n < 2:
            return None
        cs = []
        for ch in w:
            c = self.char_wb.get(ch)
            if not c:
                return None
            cs.append(c)
        if n == 2:
            return cs[0][:2] + cs[1][:2]
        if n == 3:
            return cs[0][0] + cs[1][0] + cs[2][:2]
        return cs[0][0] + cs[1][0] + cs[2][0] + cs[n - 1][0]

    def add_user_word(self, word, code):
        """造词: 进拼音表 + 排序数组重建 + 简拼索引 + 五笔表 (双注册)"""
        if not code or word in self.user_words:
            return False
        cur = self.py.get(code)
        if cur and (' ' + cur + ' ').find(' ' + word + ' ') >= 0:
            return False
        self.user_words[word] = code
        self.py[code] = (cur + ' ' + word) if cur else word
        self.pk, self.pv = build_sorted(self.py)
        wbc = self.wubi_code_for(word)
        if wbc:
            curw = self.wb.get(wbc)
            if not (curw and (' ' + curw + ' ').find(' ' + word + ' ') >= 0):
                self.wb[wbc] = (curw + ' ' + word) if curw else word
                self.wk, self.wv = build_sorted(self.wb)
                self._invalidate_rev_wb()            # 五笔表变了, 反查表失效
        ini = []
        ok = True
        for ch in word:
            ps = self.char_py.get(ch)
            if ps:
                ini.append(ps[0][0])
            else:
                ok = False
                break
        if ok:
            lst = self.acro.setdefault(''.join(ini), [])
            if word not in lst:
                lst.append(word)
        self.save_user_words()
        return True
