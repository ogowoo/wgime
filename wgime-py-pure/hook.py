# -*- coding: utf-8 -*-
"""hook.py — WH_KEYBOARD_LL via ctypes. 钩子线程只做吞键判定 + 入队 (关键路径零 Python GIL 风险).
事件: Vk int (真实键) 或合成码 (0xF8 Shift轻拍切换 / 0xF9 Ctrl+`模式 / 0xFA Ctrl+Shift+F繁简 / 0xFB Ctrl+Alt+C造词).
"""
import ctypes
import ctypes.wintypes as w
import queue
import time
import threading

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104
WM_KEYUP = 0x0101
WM_SYSKEYUP = 0x0105
HC_ACTION = 0
LLKHF_INJECTED = 0x10

VK_TOGGLE = 0x77        # F8 (硬开关; python 额外, C# 只能靠 hotkey_toggle 配)
VK_TAP = 0xF8           # 合成: Shift 轻拍
VK_MODE = 0xF9          # 合成: Ctrl+` (可配 hotkey_mode)
VK_TRAD = 0xFA          # 合成: Ctrl+Shift+F (可配 hotkey_trad)
VK_MAKEWORD = 0xFB      # 合成: Ctrl+Alt+C (可配 hotkey_makeword)
VK_VOICE = 0xF6         # 合成: Ctrl+Alt+V 按下 (可配 hotkey_voice; 第四十七轮 语音输入)
VK_VOICE_UP = 0xF7      # 合成: Ctrl+Alt+V 松开 (按住说话用)
VK_QUIT = 0xFC          # 合成: Ctrl+Alt+Q 退出 (python 额外)
VK_PUNCT = 0xFD         # 合成: Ctrl+. 全/半角标点切换 (python 额外)
VK_PF = 0xF5            # 合成: 焦点进了密码框 —— 让 main 把没上屏的拼音/联想清掉 (第九十二轮)
VK_CLEAR_ASSOC = 0xF4   # 合成: 仅联想态按回车时透传回车并清掉联想候选框

# ---------- 可配置快捷键 / 候选操作键 (对齐 C# KeyBordHook: hotkey_* / key_* ) ----------
SHIFT_TAP = -1          # 哨兵: Shift 轻拍 (对齐 C# ModToggle = 0x80000000)
MOD_CTRL, MOD_ALT, MOD_SHIFT, MOD_WIN = 1, 2, 4, 8
# 缺省值 (与 C# 类字段一致); 每次 configure 都从缺省重建, 所以删掉 config 行即回缺省
DEFAULT_HOTKEYS = {'toggle': 'shift_tap', 'mode': 'ctrl+grave',
                   'makeword': 'ctrl+alt+c', 'trad': 'ctrl+shift+f',
                   'voice': 'ctrl+alt+v'}
DEFAULT_KEYS = {'first': 'space', 'pageup': 'minus', 'pagedown': 'plus', 'back': 'backspace',
                'cancel': 'esc', 'raw': 'enter', 'pickfirst': 'lbracket', 'picklast': 'rbracket'}
# action -> (mods, vk); vk=0 = 禁用; mods=SHIFT_TAP = Shift 轻拍
HOTKEYS = {'toggle': (SHIFT_TAP, 0), 'mode': (MOD_CTRL, 0xC0),
           'makeword': (MOD_CTRL | MOD_ALT, 0x43), 'trad': (MOD_CTRL | MOD_SHIFT, 0x46),
           'voice': (MOD_CTRL | MOD_ALT, 0x56)}
# name -> vk; 0 = 禁用
KEYS = {'first': 0x20, 'pageup': 0xBD, 'pagedown': 0xBB, 'back': 0x08,
        'cancel': 0x1B, 'raw': 0x0D, 'pickfirst': 0xDB, 'picklast': 0xDD}

_VK_NAMES = {
    'space': 0x20, 'enter': 0x0D, 'return': 0x0D, 'esc': 0x1B, 'escape': 0x1B,
    'backspace': 0x08, 'tab': 0x09, 'pgup': 0x21, 'pgdn': 0x22, 'home': 0x24, 'end': 0x23,
    'left': 0x25, 'right': 0x27, 'up': 0x26, 'down': 0x28,
    'grave': 0xC0, 'backquote': 0xC0, '`': 0xC0,
    'minus': 0xBD, '-': 0xBD, 'plus': 0xBB, 'equals': 0xBB, '=': 0xBB,
    'lbracket': 0xDB, '[': 0xDB, 'rbracket': 0xDD, ']': 0xDD,
    'semicolon': 0xBA, ';': 0xBA, 'quote': 0xDE, "'": 0xDE,
    'comma': 0xBC, ',': 0xBC, 'period': 0xBE, '.': 0xBE, 'slash': 0xBF, '/': 0xBF,
    'backslash': 0xDC, '\\': 0xDC,
}


def vk_from_name(n):
    """键名 -> 虚拟键码; 0 = 未知/'none' (对齐 C# VkFromName)."""
    if not n:
        return 0
    s = str(n).strip().lower()
    if len(s) == 1:
        c = s[0]
        if 'a' <= c <= 'z':
            return 0x41 + (ord(c) - ord('a'))
        if '0' <= c <= '9':
            return 0x30 + (ord(c) - ord('0'))
    if s in _VK_NAMES:
        return _VK_NAMES[s]
    if len(s) >= 2 and s[0] == 'f' and s[1:].isdigit():
        fn = int(s[1:])
        if 1 <= fn <= 12:
            return 0x6F + fn
    return 0


def parse_hotkey(v):
    """"ctrl+alt+c" -> (mods, vk); "none" -> (0, 0) 禁用; 无效 -> None (保持原值, 对齐 C# ParseHotkey)."""
    if v is None:
        return None
    t = str(v).strip().lower()
    if t == 'none':
        return (0, 0)
    mods = 0
    vk = 0
    for part in t.split('+'):
        q = part.strip()
        if q in ('ctrl', 'control'):
            mods |= MOD_CTRL
        elif q in ('alt', 'menu'):
            mods |= MOD_ALT
        elif q == 'shift':
            mods |= MOD_SHIFT
        elif q in ('win', 'windows'):
            mods |= MOD_WIN
        else:
            kv = vk_from_name(q)
            if kv == 0 or vk != 0:
                return None
            vk = kv
    if vk == 0:
        return None
    return (mods, vk)


def configure(hotkeys=None, ckeys=None):
    """从 config.txt 的 hotkey_* / key_* 安装快捷键与候选操作键 (缺省重建, 无效值忽略)."""
    for act, raw in DEFAULT_HOTKEYS.items():
        r = raw
        if hotkeys and act in hotkeys:
            r = hotkeys[act]
        if act == 'toggle' and str(r).strip().lower() == 'shift_tap':
            HOTKEYS['toggle'] = (SHIFT_TAP, 0)
            continue
        p = parse_hotkey(r)
        if p is not None:
            HOTKEYS[act] = p
    for name, raw in DEFAULT_KEYS.items():
        r = raw
        if ckeys and name in ckeys:
            r = ckeys[name]
        if str(r).strip().lower() == 'none':
            KEYS[name] = 0
            continue
        kv = vk_from_name(r)
        if kv:
            KEYS[name] = kv
    _rebuild_swallow()


def _rebuild_swallow():
    """组字中要吞掉的候选操作键, 按 C# KeyboardHookProc 的**分支条件**分两组:
    ① `_swallow`  = 只要求 bare(不含 Ctrl/Alt/Win, **Shift 可以按着**)的键: 退格/取消/回车/首候选(空格)
       + 配置的翻页键 + PgUp/PgDn 常驻 (C# 352-371: VkBack/VkCancel/VkRaw/VkFirst/VkPage*);
    ② `_swallow_pick` = C# 372 行额外要求 `!sh` 的以词定字键 (VkPickFirst/VkPickLast)。
    两组都只在"组字/联想/符号面板"中生效 (C# 的 HasCode 条件)。"""
    keys = dict(KEYS)
    bare = [keys.get('back', 0), keys.get('cancel', 0), keys.get('raw', 0), keys.get('first', 0),
            keys.get('pageup', 0), keys.get('pagedown', 0), 0x21, 0x22]
    _swallow[0] = set(v for v in bare if v)
    _swallow_pick[0] = set(v for v in (keys.get('pickfirst', 0), keys.get('picklast', 0)) if v)


_swallow = [set()]
_swallow_pick = [set()]
# 第九十二轮 密码框: 焦点在密码框时**一律透传**(不组字/不全角标点/不吞数字选候选),
# 等于"临时切成英文"; 离开这个框自然恢复 —— 没改模式, 所以不需要还原。
PF_EN = [False]          # 总开关 (main.apply_config 同步; 关 = 连探测函数都不调)
PF_PROBE = [None]        # 探测函数 (main 装 win.password_context); None = 不做检测

ACTIVE = [False]        # 输入法是否启用 (主线程写入, 钩子线程判定)
COMPOSING = [False]     # 是否有拼音缓冲/联想 (主线程写入; 空缓冲时空格/退格/回车透传)
ASSOC_ONLY = [False]    # 仅联想态(无组字/无符号面板/无语音待确认): 回车直接透传给应用
PUNCT = [True]          # 全角标点开关 (主线程写入; 关闭时标点键透传半角)

EVENTS = queue.Queue()


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [('vkCode', w.DWORD), ('scanCode', w.DWORD), ('flags', w.DWORD),
                ('time', w.DWORD), ('dwExtraInfo', ctypes.c_ssize_t)]


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t)

# 正确原型 (64 位指针参数必须声明, 否则默认 32 位溢出)
user32.SetWindowsHookExW.restype = ctypes.c_void_p
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, ctypes.c_void_p, w.DWORD]
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t]
user32.GetMessageW.restype = ctypes.c_int
user32.GetMessageW.argtypes = [ctypes.POINTER(w.MSG), ctypes.c_void_p, w.UINT, w.UINT]
user32.GetKeyState.restype = ctypes.c_short
user32.GetKeyState.argtypes = [ctypes.c_int]


def _key_state(vk):
    return (user32.GetKeyState(vk) & 0x8000) != 0


def _mods_down():
    return (_key_state(0x11) or _key_state(0x12) or _key_state(0x10)
            or _key_state(0x5B) or _key_state(0x5C))


def _match_mods(mods):
    """严格匹配: 有标志的修饰键必须按下, 其余必须抬起 (对齐 C# MatchMods)."""
    c = _key_state(0x11)
    a = _key_state(0x12)
    s = _key_state(0x10)
    w = _key_state(0x5B) or _key_state(0x5C)
    return (((mods & MOD_CTRL) != 0) == c and ((mods & MOD_ALT) != 0) == a
            and ((mods & MOD_SHIFT) != 0) == s and ((mods & MOD_WIN) != 0) == w)


_hook = [None]


def _passfield():
    """现在这个焦点是不是密码框。探测函数由 main 装上(win.password_context), 抛异常一律当"不是"
    —— 检测失败绝不能连累打字。"""
    f = PF_PROBE[0]
    if f is None:
        return False
    try:
        return bool(f())
    except Exception:
        return False


def _proc(nCode, wParam, lParam):
    try:
        if nCode >= 0:
            kbd = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            # 所有注入键(第三方宏/AHK/远程桌面)一律放行不吞, 与 C# 版对齐
            if (kbd.flags & LLKHF_INJECTED):
                return user32.CallNextHookEx(None, nCode, wParam, lParam)
            m = int(wParam)
            vk = int(kbd.vkCode)
            if m == WM_KEYDOWN or m == WM_SYSKEYDOWN:
                if vk == VK_TOGGLE:                            # F8 硬开关: 带修饰键则透传(不劫持 Ctrl+F8/Shift+F8 等)
                    if (_key_state(0x11) or _key_state(0x12) or _key_state(0x10)
                            or _key_state(0x5B) or _key_state(0x5C)):
                        return user32.CallNextHookEx(None, nCode, wParam, lParam)
                    EVENTS.put(VK_TOGGLE)
                    return 1
                if _key_state(0x11) and _key_state(0x12) and vk == 0x51:   # Ctrl+Alt+Q 退出
                    EVENTS.put(VK_QUIT)
                    return 1
                ctrl = _key_state(0x11)
                shift = _key_state(0x10)
                alt = _key_state(0x12)
                if vk in (0xA0, 0xA1):                         # Shift down
                    # 带 Ctrl/Alt/Win 时不武装轻拍(避免 Ctrl+Shift/Alt+Shift 误触发开关);
                    # hotkey_toggle 配成别的键时 Shift 轻拍随之停用 (对齐 C# shiftTap 只在 ModToggle 为轻拍时成立)
                    if (HOTKEYS.get('toggle', (0, 0))[0] != SHIFT_TAP
                            or ctrl or alt or _key_state(0x5B) or _key_state(0x5C)):
                        _tap_time[0] = None
                        _tap_dirty[0] = True
                    else:
                        _tap_time[0] = time.time()
                        _tap_dirty[0] = False
                else:
                    if _tap_time[0] is not None:
                        _tap_dirty[0] = True                   # 有其它键介入, 不算轻拍
                    # 可配置热键 (对齐 C#: 在 IsLocked 之前判定, 故输入法关闭/无缓冲时同样生效并按严格修饰键匹配)
                    for _act, _code in (('toggle', VK_TAP), ('mode', VK_MODE),
                                        ('makeword', VK_MAKEWORD), ('trad', VK_TRAD),
                                        ('voice', VK_VOICE)):
                        if _act == 'voice' and not VOICE_ON[0]:
                            continue        # 语音没开: Ctrl+Alt+V 照常给应用 (不吞、也不弹"没打开")
                        _mods, _hk = HOTKEYS.get(_act, (0, 0))
                        if _act == 'voice' and _hk and _hk == vk and not _match_mods(_mods):
                            # 第五十八轮: 修饰键已经松了的 V 按下 = 这次"按住"结束。清掉标志防止
                            # **松键事件丢失**(切窗口/钩子重装)之后语音热键永远被 VOICE_DOWN 卡死。
                            VOICE_DOWN[0] = False
                            continue
                        if _hk and _hk == vk and _mods != SHIFT_TAP and _match_mods(_mods):
                            if _act == 'voice':
                                # 第五十八轮: **按住热键时的自动重复要丢掉**。Windows 对按住的键会
                                # 每 ~33ms 补发一次 WM_KEYDOWN(钩子无法从 KBDLLHOOKSTRUCT 分辨),
                                # 以前每次重复都入队一个 VK_VOICE -> main.voice_down() 见到"已经在录"
                                # 就当成"第二次点"立刻 voice_finish(), 紧接着下一次重复又开一段**新**
                                # 录音(t0 归零) -> 说话被切成一地碎片、界面永远停在 "(0s)"、松开时
                                # 已经没有 rec 可收尾 = 用户报的"没办法完成收音"。用 VOICE_DOWN[0]
                                # (已在按下时置真、只在真正松键时清) 挡住重复即可。
                                if VOICE_DOWN[0]:
                                    return 1
                                VOICE_DOWN[0] = True     # 记下"这次按下真被我们吞了" (见 WM_KEYUP)
                            EVENTS.put(_code)
                            return 1
                    # 语音模式 (第四十七轮): 不组字, 按键一律透传给应用 (只有"识别结果待确认"
                    # 时 COMPOSING 为真, 继续往下走让空格/数字/Esc 被吞进来)
                    if VOICE_MODE[0] and not COMPOSING[0]:
                        return user32.CallNextHookEx(None, nCode, wParam, lParam)
                    if ACTIVE[0]:
                        if ctrl and not shift and not alt and vk == 0xBE:   # Ctrl+. 全/半角标点 (python 额外)
                            EVENTS.put(VK_PUNCT)
                            return 1
                        winkey = _key_state(0x5B) or _key_state(0x5C)
                        if ctrl or alt or winkey:              # 带 Ctrl/Alt/Win 的快捷键: 透传
                            return user32.CallNextHookEx(None, nCode, wParam, lParam)
                        # 密码框 (第九十二轮): 一个字都不组, 全部原样给应用 —— 包括数字(否则会被当候
                        # 选键吞掉)、标点(否则会变全角)、空格/退格。顺手让 main 清掉进框前的残留拼音。
                        if PF_EN[0] and _passfield():
                            if COMPOSING[0]:
                                EVENTS.put(VK_PF)
                            return user32.CallNextHookEx(None, nCode, wParam, lParam)
                        # --- 组字/联想/符号面板中的候选操作键 (对齐 C# 的判定次序: 数字 -> 退格/取消/回车/首候选/翻页
                        #     -> 以词定字)。注意这些分支在 C# 里只要求 bare, **Shift 按着也照吞** (只有 a-z 与以词定字
                        #     要求 !sh) —— 原来这里先 `if shift: 透传`, 导致 Shift+数字/空格/退格在组字中漏给应用。
                        if COMPOSING[0]:
                            if not shift and 0x30 <= vk <= 0x39:   # 裸 0-9: 选候选 / v 模式续码; Shift+数字留给标点 (!@#...)
                                EVENTS.put(vk)
                                return 1
                            # 仅联想态(无组字缓冲)按回车: 直接透传回车给应用(如聊天发送/Shift+Enter换行), 并通知主线程收起联想框
                            if ASSOC_ONLY[0] and vk == KEYS.get('raw', 0) and vk != 0:
                                EVENTS.put(VK_CLEAR_ASSOC)
                                return user32.CallNextHookEx(None, nCode, wParam, lParam)
                            # 翻页键若映射到标点键(- = , . ; ' / \ [ ] `), 按住 Shift 时让给标点 (—— ＋ 《 》 等)
                            if vk in _swallow[0] and not (shift and vk in (0xBD, 0xBB, 0xBC, 0xBE, 0xBA, 0xDE, 0xBF, 0xDC, 0xDB, 0xDD, 0xC0)):
                                EVENTS.put(vk)
                                return 1
                            if not shift and vk in _swallow_pick[0]:   # 以词定字 (C# 372: 额外要求 !sh)
                                EVENTS.put(vk)
                                return 1
                        # 中文标点 (cnpunct 开时): 标准输入法全角映射 —— 吞 , . ; ' ` 及 Shift 变体、
                        # 任意 Shift 的 \ [ ] (裸=、 【 】, Shift=｜ 『 』)、Shift+/ - = (？ —— ＋)、
                        # 以及 Shift+数字行 (！＠＃￥％……＆＊（）; 联想/组字中同样可直接上屏标点)。
                        # 裸 / - = 与 Shift+字母 不在表里: 透传半角 (对齐标准输入法)。
                        if PUNCT[0] and (
                                vk in (0xBC, 0xBE, 0xBA, 0xDE, 0xC0)      # , . ; ' ` -> 任意 shift 都吞
                                or (shift and vk in (0xBF, 0xBD, 0xBB))   # Shift+/ - = -> ？ —— ＋
                                or vk in (0xDC, 0xDB, 0xDD)               # \ [ ] -> 任意 shift (裸=、 【 】, Shift=｜ 『 』)
                                or (shift and 0x30 <= vk <= 0x39)):       # Shift+1..0 -> ！…（）
                            EVENTS.put(vk | (0x200 if shift else 0))
                            return 1
                        if shift:                              # Shift 修正键: 透传
                            return user32.CallNextHookEx(None, nCode, wParam, lParam)
                        if 0x41 <= vk <= 0x5A:                 # 裸字母: 吞 (开始拼音; C# 同样要求 !sh)
                            EVENTS.put(vk)
                            return 1
                        # 其余键透传 (无缓冲时空格/退格/回车交给应用)
            elif m == WM_KEYUP or m == WM_SYSKEYUP:
                if vk in (0xA0, 0xA1):
                    if _tap_time[0] is not None and not _tap_dirty[0] \
                            and time.time() - _tap_time[0] < 0.4:
                        EVENTS.put(VK_TAP)                     # 孤立快速 Shift 轻拍: 切换 (激活/关闭)
                    _tap_time[0] = None
                elif VOICE_ON[0]:
                    # 语音热键的**松键** (按住说话): 只有"刚才那次按下确实被我们吞了"才吞松键 ——
                    # 第五十二轮: 原来只看 vk, 于是语音功能开着时**普通 V / Ctrl+V 的松键也被吞**,
                    # 应用收到 keydown 却没有 keyup (V 卡住、push-to-talk 类应用不收尾)。
                    # C# 对非 Shift 的 WM_KEYUP 一律 CallNextHookEx。
                    _mods, _hk = HOTKEYS.get('voice', (0, 0))
                    if VOICE_DOWN[0] and _hk and _hk == vk and _mods != SHIFT_TAP:
                        VOICE_DOWN[0] = False
                        EVENTS.put(VK_VOICE_UP)
                        return 1
    except Exception:
        return user32.CallNextHookEx(None, nCode, wParam, lParam)
    return user32.CallNextHookEx(None, nCode, wParam, lParam)


_tap_time = [None]
_tap_dirty = [True]
# 第四十七轮 语音输入: main.apply_config 同步这两个标志
VOICE_ON = [False]       # 语音功能开着 (热键与松键才吞)
VOICE_DOWN = [False]     # 语音热键"这次按下被吞过" -> 松键才吞 (第五十二轮)
VOICE_MODE = [False]     # 当前是「语音」模式 (不组字, 按键透传)

_rebuild_swallow()          # 模块导入即装缺省快捷键/候选键, main.apply_config 会再 configure 一次


def _pump():
    msg = w.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))


_started = [False]
_installed = [False]      # 钩子是否装上 (对齐 C# Hook.Installed)
_last_err = [0]           # 安装失败时的 Win32 错误码
_install_done = threading.Event()


def start():
    """装全局键盘钩子并在该线程跑消息泵; 返回钩子是否安装成功 (等安装完成再返回, 上限 2s).
    对齐 C# Hook.Start() 的同步安装 —— main 据此给"钩子失败"提示."""
    if _started[0]:
        return _installed[0]
    _started[0] = True
    _hook[0] = HOOKPROC(_proc)

    def work():
        try:
            # 第五十二轮: 用**专用 use_last_error** 的 WinDLL 装钩子 —— `ctypes.windll.user32` 不维护
            # ctypes 的私有 last-error, `ctypes.get_last_error()` 恒为 0 (气泡里的"钩子安装失败 (err 0)"
            # 完全没有诊断价值)。必须在别的 win32 调用之前取值。
            u32e = ctypes.WinDLL('user32', use_last_error=True)
            u32e.SetWindowsHookExW.restype = ctypes.c_void_p
            u32e.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, ctypes.c_void_p, ctypes.c_uint]
            h = u32e.SetWindowsHookExW(WH_KEYBOARD_LL, _hook[0], None, 0)
            err = ctypes.get_last_error()
            _installed[0] = bool(h)
            if not h:
                _last_err[0] = err
        except Exception:
            try:
                _last_err[0] = ctypes.get_last_error()
            except Exception:
                pass
        finally:
            _install_done.set()
        _pump()

    threading.Thread(target=work, daemon=True).start()
    _install_done.wait(2.0)
    return _installed[0]


def last_error():
    return _last_err[0]


def set_active(on):
    ACTIVE[0] = bool(on)


def set_punct(on):
    """全角标点开关 (主线程在配置加载/切换时同步进来)."""
    PUNCT[0] = bool(on)


drain = EVENTS.get
