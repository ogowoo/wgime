# -*- coding: utf-8 -*-
"""win.py — 纯 ctypes Win32 层 (无 .NET): SendInput UNICODE 注入 / 光标跟随 / 剪贴板"""
import ctypes
import ctypes.wintypes as w
import os
import sys as _sys
import threading      # 第七十四轮: 点击落点的一次性鼠标钩子要起自己的消息循环线程

# debug 日志(光标跟随耗时排查用): 设 WGIME_DEBUG=1 时才记录, 不拖慢正常输入.
# 写 %LOCALAPPDATA%\wgime-py\debug.log (与 main.py _dfn 同文件, 便于一起看).
_DEBUG_CARET = (os.environ.get('WGIME_DEBUG', '') == '1')


def _dlog(text):
    if not _DEBUG_CARET:
        return
    try:
        la = os.environ.get('LOCALAPPDATA', os.path.expanduser('~'))
        d = os.path.join(la, 'wgime-py')
        if not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, 'debug.log'), 'a', encoding='utf-8') as f:
            f.write('%.3f [win] %s\n' % (__import__('time').time(), text))
    except Exception:
        pass

def dfn_always(text):
    """不看 WGIME_DEBUG 也写 debug.log 的诊断 (与 main._dfn_always 同一个文件/格式).

    第五十一轮: tray.py 需要一条 always-on 记录(换图失败/tray 动作异常), 但它不能 import main(循环),
    所以这里给一个同款的最小实现。只用在"排障必须"的少数地方。
    """
    try:
        la = os.environ.get('LOCALAPPDATA', os.path.expanduser('~'))
        d = os.path.join(la, 'wgime-py')
        if not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, 'debug.log'), 'a', encoding='utf-8') as f:
            f.write('%.3f [tray] %s\n' % (__import__('time').time(), text))
    except Exception:
        pass


user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
gdi32 = ctypes.windll.gdi32
MAGIC = 0x5747494D      # 'WGIM': 自家注入事件的 dwExtraInfo 标记
user32.SendInput.restype = w.UINT
user32.SendInput.argtypes = [w.UINT, ctypes.c_void_p, ctypes.c_int]


# ---------- 启动早期用的 Win32 小工具 (不依赖 tkinter) ----------
def message_box(text, title='WgIme', flags=0x40):
    """Win32 消息框 (0x40=信息, 0x30=警告, 0x10=错误). 启动早期/单实例提示用, 不建 tk."""
    try:
        user32.MessageBoxW.restype = ctypes.c_int
        user32.MessageBoxW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, w.UINT]
        return int(user32.MessageBoxW(None, str(text), str(title), int(flags)))
    except Exception:
        return 0


def single_instance(name):
    """命名互斥体单实例 (对齐 C# WgImeSingleInstance).
    返回句柄(需保持存活到进程结束); 已有实例在跑 -> None; 出错 -> 'error' (不拦启动)."""
    try:
        # 专用 use_last_error=True 的 kernel32: 才能可靠读取 ERROR_ALREADY_EXISTS
        k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        k32.CreateMutexW.restype = ctypes.c_void_p
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        h = k32.CreateMutexW(None, 1, str(name))
        err = ctypes.get_last_error()
        if not h:
            return 'error'
        if err == 183:                            # ERROR_ALREADY_EXISTS
            k32.CloseHandle(h)
            return None
        return h
    except Exception:
        return 'error'


# ---------- SendInput (UNICODE) ----------
class KEYBDINPUT(ctypes.Structure):
    _fields_ = [('wVk', w.WORD), ('wScan', w.WORD), ('dwFlags', w.DWORD),
                ('time', w.DWORD), ('dwExtraInfo', ctypes.c_ssize_t)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [('dx', ctypes.c_long), ('dy', ctypes.c_long), ('mouseData', w.DWORD),
                ('dwFlags', w.DWORD), ('time', w.DWORD), ('dwExtraInfo', ctypes.c_ssize_t)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [('uMsg', w.DWORD), ('wParamL', w.WORD), ('wParamH', w.WORD)]


class _U(ctypes.Union):
    _fields_ = [('mi', MOUSEINPUT), ('ki', KEYBDINPUT), ('hi', HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [('type', w.DWORD), ('u', _U)]


def send_unicode(text, magic=MAGIC):
    """per-char sendunicode; 按 UTF-16 码元注入(支持 astral/emoji 代理对, 不再截断); return count sent."""
    text = text or ''
    units = text.encode('utf-16-le', 'surrogatepass')   # 每 2 字节一个 UTF-16 码元
    nunits = len(units) // 2
    n = nunits * 2
    if n == 0:
        return 0
    arr = (INPUT * n)()
    for i in range(nunits):
        code = units[2 * i] | (units[2 * i + 1] << 8)
        lo = 2 * i
        arr[lo].type = 1
        arr[lo].u.ki.wScan = code
        arr[lo].u.ki.dwFlags = 0x4                                   # KEYEVENTF_UNICODE down
        arr[lo + 1].type = 1
        arr[lo + 1].u.ki.wScan = code
        arr[lo + 1].u.ki.dwFlags = 0x4 | 0x2                         # UNICODE + KEYUP
        arr[lo].u.ki.dwExtraInfo = magic
        arr[lo + 1].u.ki.dwExtraInfo = magic
    return user32.SendInput(n, arr, ctypes.sizeof(INPUT))


QT_FIX_SENTINEL = 0x200B     # 零宽空格 U+200B: keyfix 的"牺牲字符"
# 第六十七轮: 原来这里塞的是可见的 'X'。Qt 类应用(微信 4.x)会把**全角标点后的下一个注入字符**
# 错认成该标点, 所以要塞一个字符让它吸收, 再发退格擦掉。但**擦除是会失败的** —— 用户报"输入完成、
# 有联想时打标点会显示一个 X", 就是退格那一下没生效(应用正忙/把退格也当成要吸收的字符),
# 于是 X 留在文档里。换成零宽空格后: 擦成功一样干净; 擦失败剩下的是**看不见**的字符, 不会再冒 X。
# (C# 版仍是 'X' —— 见 AGENTS §27 的反向差异清单。)
_qtfix_seen_apps = set()     # 一次性诊断: 哪些前台程序走过这条修复路径


def send_unicode_qtfix(text, magic=MAGIC):
    """全角标点后注入"牺牲字符"吸收 + Back 擦除 (Qt 应用吞字规避). 按 UTF-16 码元注入, 标点判断仅对 BMP.
    代理对(emoji 等 astral 字符)按 C# UnicodeCommitQtFix **不算 trigger**: 否则每个代理半码都会
    插一对哨兵+Back, 上屏 emoji 时会带出多余的擦除动作."""
    items = []
    units = text.encode('utf-16-le', 'surrogatepass')
    for i in range(len(units) // 2):
        code = units[2 * i] | (units[2 * i + 1] << 8)
        items.append(('uk', code))
        items.append(('ku', code))
        if 0x3000 <= code <= 0xFFFF and not (0xD800 <= code <= 0xDFFF) \
                and not (0x4E00 <= code <= 0x9FFF) and not (0x3400 <= code <= 0x4DBF) \
                and not (0xF900 <= code <= 0xFAFF):
            items.append(('uk', QT_FIX_SENTINEL))
            items.append(('ku', QT_FIX_SENTINEL))
            items.append(('dn', 0x08))
            items.append(('up', 0x08))
    n = len(items)
    arr = (INPUT * n)()
    for i, (kind, val) in enumerate(items):
        arr[i].type = 1
        if kind == 'uk':
            arr[i].u.ki.wScan = val
            arr[i].u.ki.dwFlags = 0x4
            arr[i].u.ki.dwExtraInfo = magic
        elif kind == 'ku':
            arr[i].u.ki.wScan = val
            arr[i].u.ki.dwFlags = 0x4 | 0x2
            arr[i].u.ki.dwExtraInfo = magic
        elif kind == 'dn':
            arr[i].u.ki.wVk = val
            arr[i].u.ki.dwExtraInfo = magic
        else:
            arr[i].u.ki.wVk = val
            arr[i].u.ki.dwFlags = 0x2
            arr[i].u.ki.dwExtraInfo = magic
    n_seen = user32.SendInput(n, arr, ctypes.sizeof(INPUT))
    if n != (len(units) // 2) * 2:    # 只有真插过牺牲字符才记一笔 (纯汉字/字母不上日志)
        qtfix_note_app()
    return n_seen


def qtfix_note_app():
    """一次性诊断: 头一次看到某个前台程序走 keyfix 这条修复路径就写一条 always-on 日志。

    第六十七轮加: 这条路径**依赖目标应用的行为**(要它把牺牲字符吸收掉), 万一哪个程序反而把
    退格吃掉, 用户就会看到残留字符 —— 有这行日志就能立刻知道是哪个程序, 也就能用
    托盘「这个程序 → 标点吞字修复」把它单独关掉。
    """
    try:
        name = foreground_process_name()
    except Exception:
        return
    if not name or name in _qtfix_seen_apps:
        return
    _qtfix_seen_apps.add(name)
    dfn_always('keyfix: 标点吞字修复在 %s 上启用 (牺牲字符=U+200B 零宽不可见; '
               '若该程序里出现多余字符/吞字, 用托盘「这个程序 → 标点吞字修复」关掉它)' % name)


def send_key_backspace(magic=MAGIC):
    """向应用注入一个退格键 (VK 0x08 down+up, MAGIC 标记自家注入)."""
    arr = (INPUT * 2)()
    arr[0].type = 1
    arr[0].u.ki.wVk = 0x08
    arr[0].u.ki.dwExtraInfo = magic
    arr[1].type = 1
    arr[1].u.ki.wVk = 0x08
    arr[1].u.ki.dwFlags = 0x2
    arr[1].u.ki.dwExtraInfo = magic
    return user32.SendInput(2, arr, ctypes.sizeof(INPUT))


def send_key_return(magic=MAGIC):
    """向应用注入一个回车键 (VK 0x0D down+up, MAGIC 标记自家注入)."""
    arr = (INPUT * 2)()
    arr[0].type = 1
    arr[0].u.ki.wVk = 0x0D
    arr[0].u.ki.dwExtraInfo = magic
    arr[1].type = 1
    arr[1].u.ki.wVk = 0x0D
    arr[1].u.ki.dwFlags = 0x2
    arr[1].u.ki.dwExtraInfo = magic
    return user32.SendInput(2, arr, ctypes.sizeof(INPUT))


_paste_gen = [0]   # 剪贴板粘贴代际: 连续粘贴时旧恢复线程不覆盖新内容


def paste_text(text, magic=MAGIC):
    """剪贴板粘贴 (提权窗口回退): 保存/恢复原剪贴板; 代际+读回校验防竞态覆盖."""
    prev = clipboard_text()
    if prev is not None and len(prev) == 0:
        prev = None                                            # 空原文不恢复
    _paste_gen[0] += 1
    gen = _paste_gen[0]
    if not clipboard_set(text):
        # 第五十二轮: 剪贴板没写成功就**别按 Ctrl+V** —— 否则粘的是上一份内容(静默上屏错字)。
        # 退回直接注入文本 (调用方本来就是为了绕过提权窗口的注入限制, 但打错字更糟)。
        _dlog('paste: clipboard_set failed -> fallback send_unicode')
        return send_unicode(text)
    import time
    time.sleep(0.06)
    # 注入 Ctrl+V
    arr = (INPUT * 4)()
    for i in range(4):
        arr[i].type = 1
        arr[i].u.ki.dwExtraInfo = magic
    arr[0].u.ki.wVk = 0x11
    arr[1].u.ki.wVk = 0x56
    arr[2].u.ki.wVk = 0x56
    arr[2].u.ki.dwFlags = 0x2
    arr[3].u.ki.wVk = 0x11
    arr[3].u.ki.dwFlags = 0x2
    user32.SendInput(4, arr, ctypes.sizeof(INPUT))
    time.sleep(0.15)
    if prev:
        import threading
        def restore():
            time.sleep(0.3)
            if _paste_gen[0] == gen and clipboard_text() == text:   # 无新粘贴且剪贴板仍是我们设的值才恢复
                clipboard_set(prev)
        threading.Thread(target=restore, daemon=True).start()


# ---------- 非阻塞有序注入队列 (防止主线程 sleep/paste 卡死 poll 与候选栏) ----------
import queue as _q
_INJECT_Q = _q.Queue()
_INJECT_THREAD = [None]
_INJECT_LOCK = threading.Lock()


def _inject_worker():
    while True:
        fn = _INJECT_Q.get()
        try:
            fn()
        except Exception as e:
            _dlog('inject worker err %r' % (e,))
        finally:
            _INJECT_Q.task_done()


def enqueue_inject(fn):
    """把实际 SendInput / sleep / paste_text 排入单线程 FIFO 队列, 既保严格顺序又绝不阻塞 Tk 主线程."""
    t = _INJECT_THREAD[0]
    if t is None or not t.is_alive():
        with _INJECT_LOCK:
            t = _INJECT_THREAD[0]
            if t is None or not t.is_alive():
                t = threading.Thread(target=_inject_worker, name='WgImeInject', daemon=True)
                t.start()
                _INJECT_THREAD[0] = t
    _INJECT_Q.put(fn)


# ---------- 剪贴板 (ctypes 原生, 零子进程/零编码问题) ----------
user32.OpenClipboard.restype = w.BOOL
user32.OpenClipboard.argtypes = [ctypes.c_void_p]
user32.GetClipboardData.restype = ctypes.c_void_p
user32.GetClipboardData.argtypes = [w.UINT]
user32.SetClipboardData.restype = ctypes.c_void_p
user32.SetClipboardData.argtypes = [w.UINT, ctypes.c_void_p]
user32.EmptyClipboard.restype = w.BOOL
kernel32.GlobalAlloc.restype = ctypes.c_void_p
kernel32.GlobalAlloc.argtypes = [w.UINT, ctypes.c_size_t]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]


def clipboard_text():
    """读剪贴板文本 (ctypes 原生, 零子进程/零编码问题); 非文本/失败返回 None."""
    if not user32.OpenClipboard(0):
        return None
    try:
        h = user32.GetClipboardData(13)            # CF_UNICODETEXT
        if not h:
            return None
        p = kernel32.GlobalLock(h)
        if not p:
            return None
        try:
            return ctypes.wstring_at(p)
        finally:
            kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()


def clipboard_set(text):
    """写剪贴板文本 (ctypes 原生). **返回是否成功** (第五十二轮: 以前失败也静默返回, 于是
    paste_text 不看结果就按 Ctrl+V -> 粘贴出的是上一份剪贴板内容, 用户看到"上屏了错字")。

    另外修了句柄泄漏: GlobalLock/SetClipboardData 失败时 h 没有 GlobalFree。
    """
    if text is None:
        text = ''
    try:
        if not user32.OpenClipboard(0):
            return False
    except Exception:
        return False
    h = None
    try:
        if not user32.EmptyClipboard():
            return False
        data = (str(text) + '\0').encode('utf-16-le')
        h = kernel32.GlobalAlloc(0x0002, len(data))   # GMEM_MOVEABLE
        if not h:
            return False
        p = kernel32.GlobalLock(h)
        if not p:
            return False
        ctypes.memmove(p, data, len(data))
        kernel32.GlobalUnlock(h)
        if not user32.SetClipboardData(13, h):        # CF_UNICODETEXT
            return False
        h = None                                      # 所有权已交给剪贴板, 不能再 GlobalFree
        return True
    except Exception:
        return False
    finally:
        if h:
            try:
                kernel32.GlobalFree(h)
            except Exception:
                pass
        user32.CloseClipboard()


# ---------- 光标跟随 ----------
class RECT(ctypes.Structure):
    _fields_ = [('left', ctypes.c_long), ('top', ctypes.c_long), ('right', ctypes.c_long), ('bottom', ctypes.c_long)]


class POINT(ctypes.Structure):
    _fields_ = [('x', ctypes.c_long), ('y', ctypes.c_long)]


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [('cbSize', w.DWORD), ('flags', w.DWORD), ('hwndActive', w.HWND), ('hwndFocus', w.HWND),
                ('hwndCapture', w.HWND), ('hwndMenuOwner', w.HWND), ('hwndMoveSize', w.HWND),
                ('hwndCaret', w.HWND), ('rcCaret', RECT)]


# ---------- 托盘图标自检 (第四十一轮) ----------
# 起因: 个别机器"双击 .py 启动后哪里都看不到托盘图标"(控制台跑却正常). pystray 完全不检查
# Shell_NotifyIcon 的返回值, 它的错误只写 logging(→ sys.stderr, 而双击时 pythonw 的 stderr 是
# None, 于是**连报错都看不见**). 这里用 Shell_NotifyIconGetRect 反过来问 shell: 这个图标到底
# 登记上没有、是在可见区还是被收进了隐藏溢出区 —— 结果写 debug.log, 失败时直接弹框告诉用户。
class _NIDGUID(ctypes.Structure):
    _fields_ = [('Data1', w.DWORD), ('Data2', w.WORD), ('Data3', w.WORD), ('Data4', ctypes.c_byte * 8)]


class NOTIFYICONIDENTIFIER(ctypes.Structure):
    _fields_ = [('cbSize', w.DWORD), ('hWnd', ctypes.c_void_p), ('uID', w.UINT), ('guidItem', _NIDGUID)]


def tray_promoted(exe_path=None):
    """Windows 11/Server 2025 的"按 exe 记托盘图标显不显示"设置:
    HKCU\\Control Panel\\NotifyIconSettings\\<hash>\\{ExecutablePath, IsPromoted}.
    IsPromoted=1 -> 显示在托盘区; 缺省/0 -> 被收进 ^ 隐藏溢出区 (新机器/新 exe 的默认状态).
    返回 True(显示) / False(隐藏) / None(查不到, 例如 Win10 或还没有这个条目)。"""
    try:
        import winreg
        want = os.path.normcase(exe_path or _sys.executable or '')
        want_base = os.path.basename(want)
        want_stem = os.path.splitext(want_base)[0]
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Control Panel\NotifyIconSettings')
    except Exception:
        return None
    try:
        i = 0
        seen = None
        while True:
            try:
                sub = winreg.EnumKey(key, i)
            except OSError:
                break
            i += 1
            try:
                k = winreg.OpenKey(key, sub)
                p, _t = winreg.QueryValueEx(k, 'ExecutablePath')
                pb = os.path.normcase(os.path.basename(str(p)))
                ps = os.path.splitext(pb)[0]
                # 精确路径 > 同名 exe > 同"主干"(pythonw.exe vs pythonw3.12.exe —— 微软商店版就是后者)
                if not (os.path.normcase(str(p)) == want or pb == want_base
                        or (want_stem and (ps.startswith(want_stem) or want_stem.startswith(ps)))):
                    continue
                try:
                    v, _t = winreg.QueryValueEx(k, 'IsPromoted')
                except OSError:
                    v = 0
                seen = bool(v)
            except OSError:
                continue
        return seen
    except Exception:
        return None


def destroy_icon(h):
    """销毁一个 HICON (第五十三轮: tray 换图时"旧句柄只能在新句柄被 shell 接受之后再销毁")。

    为什么需要它: pystray 的 `_release_icon()` 销毁的是**当前** `_icon_handle`, 而我们要销毁的是刚刚
    被换下来的那一个; 而且顺序错了(先销毁再 NIM_MODIFY)会让 shell 在换图完成前引用一个已销毁的句柄
    -> 托盘图标空白/乱。
    """
    if not h:
        return
    try:
        user32.DestroyIcon.argtypes = [ctypes.c_void_p]
        user32.DestroyIcon.restype = w.BOOL
        user32.DestroyIcon(ctypes.c_void_p(h))
    except Exception:
        pass


def icon_from_ico_bytes(data, key):
    """把 ICO 字节落到 runtime 目录并 LoadImage 成 HICON —— **不依赖 Pillow**（第四十二轮）.

    起因: 用户机器（官方 Python 3.14, 没装 Pillow）双击运行时托盘图标完全没有, 因为 python 版的托盘
    以前要在运行时用 PIL 画图标（`from PIL import Image...`）。单文件版现在由构建脚本预渲染好 9 个
    图标（4 模式 × 开/关 + 工具模式）内嵌成 base64, 运行时只写文件 + LoadImage, 于是**不需要宿主装 Pillow**。
    """
    try:
        base = os.path.join(os.environ.get('LOCALAPPDATA', os.path.expanduser('~')), 'wgime-py', 'runtime')
        root = os.path.join(base, 'icons')
        try:
            os.makedirs(root, exist_ok=True)
        except Exception:
            root = base
            os.makedirs(root, exist_ok=True)
        path = os.path.join(root, 'wgime-icon-%s.ico' % key)
        need = True
        try:
            if os.path.isfile(path) and os.path.getsize(path) == len(data):
                need = False
        except OSError:
            need = True
        if need:
            with open(path, 'wb') as f:
                f.write(data)
        IMAGE_ICON, LR_LOADFROMFILE = 1, 0x10
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, w.UINT,
                                      ctypes.c_int, ctypes.c_int, w.UINT]
        h = user32.LoadImageW(None, path, IMAGE_ICON, 0, 0, LR_LOADFROMFILE)
        return int(h) if h else None
    except Exception as e:
        _dlog('icon_from_ico_bytes(%s) err %r' % (key, e))
        return None


def notify_icon_rect(hwnd, uid=1):
    """问 shell 托盘图标状态. 返回 (state, rect):
    'visible'  已登记且在工作区可见 (S_OK, rect 有效)
    'overflow' 已登记但被收进隐藏溢出区 (S_FALSE) —— 用户得点 ^ 或去设置里打开
    'missing'  shell 里没有这个图标 (E_FAIL 等) —— 图标压根没加上去
    'unknown'  取不到状态 (老系统没有这个 API / 异常)
    """
    try:
        nid = NOTIFYICONIDENTIFIER(ctypes.sizeof(NOTIFYICONIDENTIFIER),
                                   ctypes.c_void_p(int(hwnd)), int(uid), _NIDGUID())
        rc = RECT()
        f = ctypes.windll.shell32.Shell_NotifyIconGetRect
        f.argtypes = [ctypes.POINTER(NOTIFYICONIDENTIFIER), ctypes.POINTER(RECT)]
        f.restype = ctypes.c_long
        hr = f(ctypes.byref(nid), ctypes.byref(rc))
        if hr == 0:
            return 'visible', (rc.left, rc.top, rc.right, rc.bottom)
        if hr == 1:                       # S_FALSE: 在隐藏溢出区
            return 'overflow', None
        return 'missing', None
    except Exception as e:
        _dlog('notify_icon_rect err %r' % (e,))
        return 'unknown', None


_last_caret = [None]
_last_caret_source = ['none']   # 'caret' | 'mouse' | 'last' | 'fallback' | 'focus' | 'uia'
# caret 抖动检测: 记录最近几次 GUITI caret, 若方向反复横跳/大幅摆动则判不可信(浏览器等自绘应用),
# 避免候选窗"跳舞". 用 deque 环形.
import collections as _col
_guiti_hist = _col.deque(maxlen=5)

# ---------------- 独立 Caret Helper IPC ----------------
# 主输入法绝不初始化 COM/UIA。所有 UIA 调用均在 wgime-caret-helper.py 子进程。
import subprocess as _sp, threading as _th, json as _json, time as _time
_uia_el=[None]; _uia_fg=[0]; _uia_t=[0.0]
_ipc_proc=[None]; _ipc_id=[0]; _ipc_done=[0]; _ipc_lock=_th.Lock(); _ipc_last_start=[0.0]
_helper_t0=[0.0]; _helper_fail=[0]         # helper 启动时刻 / 连续秒退计数 (见 _start_helper/_ipc_reader)
# 第四十轮修: 下面这两个全局量原来被写进了上一行的**行尾注释**里 (「...; _ipc_req_hwnd={}; _last_fg=[0]」),
# 于是从未真正执行 —— request_caret_refresh() 里 `_ipc_req_hwnd[rid]=hwnd` 抛 NameError, 被它自己的
# `except Exception` 吞掉后 **p.kill() 把 helper 杀掉** (表现为每打一个字就杀/重启一个 python 子进程,
# UIA 跟随完全失效, `_helper_fail` 三次后干脆不再起 helper); get_caret_pos() 第一行的 `_last_fg[0]`
# 同样 NameError 直接抛出去 -> 首次候选窗定位失败。两者都只在 debug.log 里留一行, 极易漏掉。
_ipc_req_hwnd={}                           # rid -> 请求时的前台 hwnd (回包校验用)
_last_fg=[0]                               # 上次的前台窗口 (变了就清 caret 缓存)
_EMBEDDED_CARET_HELPER = '# -*- coding: utf-8 -*-\n"""WgIme Caret Helper. UIA lives only in this process. JSONL stdin/stdout IPC."""\nimport ctypes, ctypes.wintypes as w, json, os, sys, time, traceback\nLOG=os.path.join(os.environ.get(\'LOCALAPPDATA\',os.path.expanduser(\'~\')),\'wgime-py\',\'caret-helper.log\')\ndef log(s):\n    if os.environ.get(\'WGIME_DEBUG\',\'\')!=\'1\':return\n    try:\n        os.makedirs(os.path.dirname(LOG),exist_ok=True)\n        with open(LOG,\'a\',encoding=\'utf-8\') as f:f.write(\'%.3f [helper:%d] %s\\n\'%(time.time(),os.getpid(),s))\n    except Exception: pass\ndef emit(o):\n    sys.stdout.write(json.dumps(o,ensure_ascii=False,separators=(\',\',\':\'))+\'\\n\');sys.stdout.flush()\nclass GUID(ctypes.Structure):\n    _fields_=[(\'Data1\',w.DWORD),(\'Data2\',w.WORD),(\'Data3\',w.WORD),(\'Data4\',ctypes.c_ubyte*8)]\ndef guid(s):\n    g=GUID();hr=ctypes.windll.ole32.CLSIDFromString(s,ctypes.byref(g))\n    if hr<0:raise OSError(\'CLSIDFromString 0x%08X\'%(hr&0xffffffff))\n    return g\nCLSID=guid(\'{FF48DBA4-60EF-4201-AA87-54103EEF594E}\')\nIID_AUTO=guid(\'{30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}\')\nIID_TP2=guid(\'{506A921A-FCC9-409F-B23B-37EB74106872}\')\nIID_TP=guid(\'{32EBA289-3583-42C9-9C59-3B6D9A1E9B6A}\')\nole32=ctypes.OleDLL(\'ole32\');oa=ctypes.OleDLL(\'oleaut32\')\nole32.CoInitializeEx.argtypes=[ctypes.c_void_p,w.DWORD];ole32.CoInitializeEx.restype=ctypes.c_long\nole32.CoCreateInstance.argtypes=[ctypes.POINTER(GUID),ctypes.c_void_p,w.DWORD,ctypes.POINTER(GUID),ctypes.POINTER(ctypes.c_void_p)];ole32.CoCreateInstance.restype=ctypes.c_long\ndef pv(p):\n    try:return int(p.value or 0) if hasattr(p,\'value\') else int(p or 0)\n    except:return 0\ndef call(p,i,rt,args,*xs):\n    v=ctypes.cast(p,ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents\n    addr=pv(v[i]);log(\'call i=%d obj=0x%X method=0x%X\'%(i,pv(p),addr))\n    if addr<0x10000:raise OSError(\'bad method %d 0x%X\'%(i,addr))\n    return ctypes.WINFUNCTYPE(rt,ctypes.c_void_p,*args)(addr)(p,*xs)\ndef release(p):\n    if pv(p):\n        try:call(p,2,w.ULONG,[])\n        except:pass\ndef rect(rng,pattern):\n    psa=ctypes.c_void_p();hr=call(rng,10,ctypes.c_long,[ctypes.POINTER(ctypes.c_void_p)],ctypes.byref(psa))\n    log(\'%s GetBoundingRectangles hr=0x%08X psa=0x%X\'%(pattern,hr&0xffffffff,pv(psa)))\n    if hr<0 or not psa.value:return None\n    lo=ctypes.c_long();hi=ctypes.c_long();data=ctypes.c_void_p();access=False\n    try:\n        if oa.SafeArrayGetLBound(psa,1,ctypes.byref(lo))<0 or oa.SafeArrayGetUBound(psa,1,ctypes.byref(hi))<0:return None\n        n=hi.value-lo.value+1\n        if n<4 or n>4096 or oa.SafeArrayAccessData(psa,ctypes.byref(data))<0:return None\n        access=True;v=ctypes.cast(data,ctypes.POINTER(ctypes.c_double));raw=[float(v[i]) for i in range(n)]\n        x,y,cw,ch=raw[-4:];log(\'%s raw=%r\'%(pattern,raw[:24]))\n        if ch<1 or ch>240 or x<-10000 or y<-10000:return None\n        return {\'x\':round(x),\'y\':round(y+ch),\'rect\':[x,y,cw,ch],\'raw\':raw[:24],\'provider\':pattern}\n    finally:\n        if access:\n            try:oa.SafeArrayUnaccessData(psa)\n            except:pass\n        try:oa.SafeArrayDestroy(psa)\n        except:pass\ndef try_element(el,label):\n    pat=ctypes.c_void_p();rng=ctypes.c_void_p();arr=ctypes.c_void_p()\n    try:\n        log(\'PROBE %s el=0x%X\'%(label,pv(el)))\n        hr=call(el,14,ctypes.c_long,[ctypes.c_int,ctypes.POINTER(GUID),ctypes.POINTER(ctypes.c_void_p)],10024,ctypes.byref(IID_TP2),ctypes.byref(pat))\n        log(\'%s TP2 hr=0x%08X pat=0x%X\'%(label,hr&0xffffffff,pv(pat)))\n        if hr>=0 and pat.value:\n            active=w.BOOL();hr2=call(pat,10,ctypes.c_long,[ctypes.POINTER(w.BOOL),ctypes.POINTER(ctypes.c_void_p)],ctypes.byref(active),ctypes.byref(rng))\n            log(\'%s GetCaretRange hr=0x%08X active=%d rng=0x%X\'%(label,hr2&0xffffffff,active.value,pv(rng)))\n            if hr2>=0 and active.value and rng.value:\n                p=rect(rng,\'TextPattern2\')\n                if p:p[\'element_path\']=label;return p\n            release(rng);rng=ctypes.c_void_p();release(pat);pat=ctypes.c_void_p()\n        hr=call(el,14,ctypes.c_long,[ctypes.c_int,ctypes.POINTER(GUID),ctypes.POINTER(ctypes.c_void_p)],10014,ctypes.byref(IID_TP),ctypes.byref(pat))\n        log(\'%s TP hr=0x%08X pat=0x%X\'%(label,hr&0xffffffff,pv(pat)))\n        if hr<0 or not pat.value:return None\n        hr=call(pat,3,ctypes.c_long,[ctypes.POINTER(ctypes.c_void_p)],ctypes.byref(arr))\n        log(\'%s GetSelection hr=0x%08X arr=0x%X\'%(label,hr&0xffffffff,pv(arr)))\n        if hr<0 or not arr.value:return None\n        n=ctypes.c_int();hr=call(arr,3,ctypes.c_long,[ctypes.POINTER(ctypes.c_int)],ctypes.byref(n))\n        if hr<0 or n.value<1:return None\n        hr=call(arr,4,ctypes.c_long,[ctypes.c_int,ctypes.POINTER(ctypes.c_void_p)],0,ctypes.byref(rng))\n        if hr<0 or not rng.value:return None\n        p=rect(rng,\'TextPattern\')\n        if p:p[\'element_path\']=label\n        return p\n    finally:release(rng);release(arr);release(pat)\n_FAIL_UNTIL={}\nFAIL_COOLDOWN_S=0.8\n\ndef query(auto,hwnd):\n    now=time.monotonic()\n    until=_FAIL_UNTIL.get(hwnd,0.0)\n    if now<until:\n        return None,\'ProviderCooldown\',0\n    el=ctypes.c_void_p()\n    try:\n        hr=call(auto,8,ctypes.c_long,[ctypes.POINTER(ctypes.c_void_p)],ctypes.byref(el))\n        log(\'GetFocusedElement hwnd=%d hr=0x%08X el=0x%X\'%(hwnd,hr&0xffffffff,pv(el)))\n        if hr<0 or not el.value:\n            _FAIL_UNTIL[hwnd]=now+FAIL_COOLDOWN_S\n            return None,\'GetFocusedElement\',hr\n        p=try_element(el,\'focus\')\n        if p:\n            _FAIL_UNTIL.pop(hwnd,None)\n            return p,\'focus\',0\n        # The focused provider does not expose a usable caret. Do not scan the whole\n        # WebView tree on every keystroke. The main process keeps a per-window anchor.\n        _FAIL_UNTIL[hwnd]=time.monotonic()+FAIL_COOLDOWN_S\n        log(\'NO_CARET_PROVIDER hwnd=%d cooldown=%.1fs\'%(hwnd,FAIL_COOLDOWN_S))\n        return None,\'NoCaretProvider\',0\n    finally:\n        release(el)\ndef main():\n    hr=ole32.CoInitializeEx(None,0);log(\'START CoInitializeEx=0x%08X\'%(hr&0xffffffff));auto=ctypes.c_void_p()\n    try:\n        hr2=ole32.CoCreateInstance(ctypes.byref(CLSID),None,1,ctypes.byref(IID_AUTO),ctypes.byref(auto));log(\'CoCreateInstance=0x%08X auto=0x%X\'%(hr2&0xffffffff,pv(auto)))\n        if hr2<0 or not auto.value:return 2\n        emit({\'type\':\'ready\',\'pid\':os.getpid(),\'mode\':\'stable-focus-cooldown\',\'cooldown_s\':FAIL_COOLDOWN_S})\n        for line in sys.stdin:\n            try:\n                q=json.loads(line);rid=int(q.get(\'id\',0));t=time.perf_counter();p,stage,h=query(auto,int(q.get(\'hwnd\',0)));ms=(time.perf_counter()-t)*1000\n                o={\'type\':\'result\',\'id\':rid,\'ok\':bool(p),\'stage\':stage,\'hr\':\'0x%08X\'%(h&0xffffffff),\'elapsed_ms\':round(ms,2),\'pid\':os.getpid(),\'hwnd\':int(q.get(\'hwnd\',0))}\n                if p:o.update(p)\n                emit(o)\n            except BaseException as e:\n                log(\'QUERY EXC \'+repr(e)+\' \'+traceback.format_exc());emit({\'type\':\'result\',\'id\':q.get(\'id\',0) if \'q\' in locals() else 0,\'ok\':False,\'stage\':\'exception\',\'error\':repr(e),\'pid\':os.getpid(),\'hwnd\':int(q.get(\'hwnd\',0))})\n    finally:\n        release(auto)\n        try:ole32.CoUninitialize()\n        except:pass\nif __name__==\'__main__\':raise SystemExit(main())\n'
def _legacy_helper_path():
    """旧版(第四十二轮及以前)把 helper 源码落盘到这个 .py 文件. 现在改用**环境变量**把源码交给子进程
    (不落盘、也不进命令行), **磁盘上不再产生 caret-helper 文件**; 此路径只为清理历史遗留文件而保留."""
    base=os.path.join(os.environ.get('LOCALAPPDATA',os.path.expanduser('~')),'wgime-py','runtime')
    return os.path.join(base,'caret-helper','wgime-caret-helper-v3-stable-embedded.py')

def _cleanup_legacy_helper():
    """删掉旧版落盘的 helper 文件(不再需要). 只删这一个确切文件名, best-effort, 失败无妨."""
    try:
        p=_legacy_helper_path()
        if os.path.isfile(p):
            os.remove(p)
            _dlog('legacy on-disk helper removed '+p)
    except Exception as e:
        _dlog('legacy helper cleanup skipped '+repr(e))

# helper 源码经**环境变量**交给子进程: 既不落盘, 也不出现在进程命令行里(第四十三轮先做成命令行内联,
# 但那份源码有 7200 字符, EDR/任务管理器记录的"进程创建命令行"会是一条 7.4KB 的怪异 -c; 改走环境块后
# 命令行只剩下面这段 ~250 字符引导). 实测子进程逐字节收到源码(sha256 一致), 继承环境块才 5.4KB + 7.2KB,
# 远低于上限(实测塞到 100KB 仍能创建进程).
_HELPER_SRC_ENV='WGIME_CARET_HELPER_SRC'
# 引导脚本两件事:
# ① 剥掉 sys.path 里的 cwd —— `-c` 下 sys.path[0] 是**当前工作目录**, 保持第三十八轮那条"标准库不被
#    抢占"的隔离(历史目录里残留过 pythonnet 时代的 python38 整包, _ctypes.pyd/json.py 会顶掉标准库,
#    害得 helper 起来就秒退). helper 只用标准库, 剥掉 cwd 无副作用.
# ② 从环境块取源码执行, 取走即 pop —— 不把 7KB 源码留在 helper 自己的环境里(也不传给它的任何子进程).
_HELPER_BOOTSTRAP=("import os,sys\n"
                   "sys.path[:]=[p for p in sys.path if p not in ('','.',os.getcwd())]\n"
                   "exec(compile(os.environ.pop('%s'),'<wgime-caret-helper>','exec'))\n"%_HELPER_SRC_ENV)
def _ipc_reader(proc):
    try:
        for line in proc.stdout:
            try:
                o=_json.loads(line); _dlog('IPC recv '+repr(o))
                if o.get('type')!='result':continue
                rid=int(o.get('id',0));_ipc_done[0]=max(_ipc_done[0],rid)
                expected=_ipc_req_hwnd.pop(rid,None);current=int(user32.GetForegroundWindow())
                # 第五十二轮: 顺带清理已经过期/丢失的请求 —— helper 卡住或回包丢了时这个表只增不减
                # (实测 helper 不读 stdin 时积了 63 条), 属于无界增长。只留 id 大于已回包最大值的。
                if len(_ipc_req_hwnd)>64:
                    for _r in [k for k in _ipc_req_hwnd if k<=_ipc_done[0]]:
                        _ipc_req_hwnd.pop(_r,None)
                if o.get('ok') and expected is not None and int(o.get('hwnd',0))==expected and current==expected and rid>=_ipc_id[0]-1:
                    _uia_el[0]=(int(o['x']),int(o['y']));_uia_fg[0]=expected;_uia_t[0]=_time.monotonic()
                elif o.get('ok'):_dlog('IPC stale reject id=%d expected=%r current=%r result=%r'%(rid,expected,current,o.get('hwnd')))
            except Exception as e:_dlog('IPC parse error '+repr(e))
    finally:
        _dlog('IPC helper exited rc=%r'%(proc.poll(),));
        _alive=_time.monotonic()-_helper_t0[0]
        if _alive<3.0:                       # 秒退: 记一次失败, 连续 3 次后本进程不再重试 (回退 Win32 跟随)
            _helper_fail[0]+=1
            _dlog('IPC helper died after %.2fs (fail #%d/3)'%(_alive,_helper_fail[0]))
        else:
            _helper_fail[0]=0
        if _ipc_proc[0] is proc:_ipc_proc[0]=None
        _uia_el[0]=None

def _start_helper():
    if _ipc_proc[0] is not None and _ipc_proc[0].poll() is None:return True
    if _helper_fail[0]>=3:                     # 连续秒退 3 次: 本进程不再 spawn (每次按键起一个 python 太浪费)
        return False
    now=_time.monotonic()
    if now-_ipc_last_start[0]<1.0:return False
    _ipc_last_start[0]=now
    try:
        flags=getattr(_sp,'CREATE_NO_WINDOW',0)
        # 源码走环境块, 命令行只留引导(实测 OS CommandLine 7427 -> 281 字符, 子进程收到的源码 sha256 一致).
        # 传 env= 会替换整个环境, 所以必须复制 os.environ(保住 PATH 等), 再挂上源码变量.
        env=dict(os.environ);env[_HELPER_SRC_ENV]=_EMBEDDED_CARET_HELPER
        p=_sp.Popen([_sys.executable,'-u','-c',_HELPER_BOOTSTRAP],stdin=_sp.PIPE,stdout=_sp.PIPE,stderr=_sp.DEVNULL,text=True,encoding='utf-8',bufsize=1,creationflags=flags,env=env)
        _ipc_proc[0]=p;_helper_t0[0]=_time.monotonic()
        _th.Thread(target=_ipc_reader,args=(p,),name='WgImeCaretIPC',daemon=True).start()
        _dlog('IPC helper started pid=%d (env-passed source, no file, %d-char cmdline)'%(p.pid,len(_HELPER_BOOTSTRAP)));return True
    except Exception as e:_dlog('IPC start failed '+repr(e));return False

def ensure_caret_bg():
    _cleanup_legacy_helper()                   # 清掉旧版落盘的 helper .py (已废弃)
    _start_helper()
def request_caret_refresh(reason='candidate'):
    if not _start_helper():return 0
    with _ipc_lock:
        _ipc_id[0]+=1;rid=_ipc_id[0];p=_ipc_proc[0]
        data=None
        try:
            hwnd=int(user32.GetForegroundWindow());_ipc_req_hwnd[rid]=hwnd
            data=(_json.dumps({'id':rid,'reason':reason,'hwnd':hwnd,'t':_time.time()},separators=(',',':'))+'\n').encode('utf-8')
        except Exception as e:
            _dlog('IPC build failed '+repr(e));return 0
        # 第五十一轮: **非阻塞写**. helper 是串行处理 stdin 的(一次 UIA 查询卡住就不读下一行),
        # 而管道只有 ~4KB: 原来用 `p.stdin.write(...)` 时, 大约第 45-65 个请求就会把管道填满 ->
        # 调用方(bar.show -> Tk 主线程, 每键都调)永久阻塞在 write 上, poll 停摆、按键被吞没人处理,
        # 整个输入法卡死且不可自愈。改成直接写裸 fd + 非阻塞: 管道满就 **丢掉这次刷新**
        # (光标跟随本来就是 best-effort, 下一键会再来一次), 绝不阻塞主线程。
        try:
            _fd=p.stdin.fileno()
            try:os.set_blocking(_fd,False)
            except Exception:pass
            _n=os.write(_fd,data)
        except BlockingIOError:
            _ipc_req_hwnd.pop(rid,None)
            _dlog('IPC send skipped (pipe full) id=%d'%rid);return 0
        except Exception as e:
            _dlog('IPC send failed '+repr(e))
            _ipc_req_hwnd.pop(rid,None)
            try:p.kill()
            except:pass
            return 0
        _dlog('IPC send id=%d reason=%s bytes=%s'%(rid,reason,_n));return rid
def get_precise_caret_cache(max_age=0.8):
    if _uia_el[0] is not None and _uia_fg[0]==user32.GetForegroundWindow() and _time.monotonic()-_uia_t[0]<=max_age:return _uia_el[0]
    return None

def get_ipc_caret():
    """Return only the newest helper coordinate for the current foreground window."""
    fg=int(user32.GetForegroundWindow())
    if _uia_el[0] is not None and _uia_fg[0]==fg:
        return _uia_el[0]
    return None


# ---------------- 密码框检测 (第九十二轮) ----------------
# 目的: 焦点在密码输入框时, 让钩子**原样透传**按键(不组字、不全角标点), 等于"临时切成英文";
# 离开这个框立刻恢复 —— 不需要任何还原动作, 因为从头到尾**没改过模式**, 只是不吞键。
# 为什么两层(主进程绝不初始化 COM/UIA, AGENTS §17):
#   ① 主进程内纯 Win32: GetGUIThreadInfo -> 聚焦控件 -> 类名 + ES_PASSWORD + EM_GETPASSWORDCHAR。
#      覆盖标准 Win32/WinForms/MFC/Delphi 文本框(Windows 登录/UAC、Outlook、KeePass、各种安装程序/客户端)。
#   ② 浏览器/Electron/Qt 的密码框**不是独立 HWND**(焦点落在 Chrome_RenderWidgetHostHWND、Qt5xxQWindowIcon
#      这类宿主窗口上), Win32 一点线索都没有 -> 让**子进程**问 UIA 的 IsPassword(30050)。
#      全程异步: 监视线程在焦点变化时发一次请求, 结论按 hwnd 缓存; 打字路径只读缓存, 绝不等待、绝不弹窗。
ES_PASSWORD = 0x0020
EM_GETPASSWORDCHAR = 0x00D2
UIA_IS_PASSWORD = 30050
_PF_EN = [False]               # 总开关 (main.apply_config 同步; 关 = 一条相关 API 都不调)
_PF_UIA = [True]               # 允许起 UIA 探测助手 (config password_uia=0 -> 只用 Win32 层)
_PF_CACHE = {}                 # hwnd -> [cls, verdict(True/False/None), monotonic]
_PF_UIA_CACHE = {}             # hwnd -> [fg, is_password, monotonic]
_PF_REQ = {}                   # hwnd -> 上次发起探测的时刻 (去抖)
_PF_TRIES = {}                 # hwnd -> 已问过几次 (问不出结论就退避, 别每 2s 白问一辈子)
_PF_REQ_FG = {}                # hwnd -> 发起探测时的前台窗口 (回包校验)
_PF_STARTED = [False]
_PF_PROC = [None]; _PF_ID = [0]; _PF_LOCK = threading.Lock()
_PF_CACHE_LOCK = threading.Lock()
_PF_SNAPSHOT = [(0, 0, False, 0.0)]   # (fg, hwnd, is_pw, monotonic_ts) 原子快照供钩子线程无锁读取
_PF_WAKE = threading.Event()
_PF_T0 = [0.0]; _PF_LAST_START = [0.0]; _PF_FAIL = [0]
PF_HELPER_SRC = [None]         # 测试钩子: 置成假助手源码即可验证 IPC 路由, 不必真跑 UIA

user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t
user32.SendMessageTimeoutW.argtypes = [ctypes.c_void_p, w.UINT, ctypes.c_size_t, ctypes.c_ssize_t,
                                       w.UINT, w.UINT, ctypes.POINTER(ctypes.c_size_t)]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]

_GetWindowLongX = [None]


def _gwl(hwnd, idx=-16):
    """GetWindowLongPtrW (取 GWL_STYLE=-16 之类). 失败返回 -1."""
    try:
        f = _GetWindowLongX[0]
        if f is None:
            f = getattr(user32, 'GetWindowLongPtrW', None) or user32.GetWindowLongW
            f.restype = ctypes.c_ssize_t
            f.argtypes = [ctypes.c_void_p, ctypes.c_int]
            _GetWindowLongX[0] = f
        return int(f(ctypes.c_void_p(hwnd), idx))
    except Exception:
        return -1


def win_class(hwnd):
    """控件类名 (GetClassNameW); 失败返回 ''。"""
    try:
        buf = ctypes.create_unicode_buffer(256)
        n = int(user32.GetClassNameW(ctypes.c_void_p(hwnd), buf, 256))
        return buf.value if n else ''
    except Exception:
        return ''


def edit_like_class(cls):
    """是不是"原生文本框"类 —— 只有这类才谈得上 ES_PASSWORD/EM_GETPASSWORDCHAR。
    别的类**一律结论"看不出来"**(None) -> 交给 UIA 层, 否则浏览器/Qt 永远没机会被认出来。"""
    c = (cls or '').lower()
    if not c:
        return False
    if c == 'edit' or c.startswith('richedit') or c.endswith('edit'):
        return True                       # Edit / RichEdit20W / RichEdit50W / TEdit / WindowsForms10.*.EDIT? 否(见下)
    if c.startswith('windowsforms10.edit') or c.startswith('windowsforms10.richedit'):
        return True
    return False


def _password_char(hwnd):
    """EM_GETPASSWORDCHAR != 0 也算密码框(有的程序只 EM_SETPASSWORDCHAR 不置 ES_PASSWORD)。
    跨进程 SendMessage **必须带超时**: SMTO_ABORTIFHUNG + 40ms, 目标线程不回话时绝不卡住钩子线程;
    超时/失败一律按 0 处理 —— 只有拿到非零字符才算命中, 所以失败不会造成误判。"""
    try:
        out = ctypes.c_size_t(0)
        r = user32.SendMessageTimeoutW(ctypes.c_void_p(hwnd), EM_GETPASSWORDCHAR, 0, 0,
                                       0x0002, 40, ctypes.byref(out))
        return int(out.value) if r else 0
    except Exception:
        return 0


def password_verdict(hwnd):
    """单个控件的判定: True=密码框 / False=确定不是 / None=看不出来(该问 UIA)。
    纯 Win32、进程内、无 COM。带 2s 缓存, 由后台监视线程调用(绝不在 LL 钩子线程同步 SendMessage)。"""
    now = _time.monotonic()
    with _PF_CACHE_LOCK:
        e = _PF_CACHE.get(hwnd)
        if e is not None and now - e[2] < 2.0:
            return e[1]
    cls = win_class(hwnd)
    if not edit_like_class(cls):
        v = None
    elif _gwl(hwnd) & ES_PASSWORD:
        v = True
    else:
        v = bool(_password_char(hwnd))
    with _PF_CACHE_LOCK:
        if len(_PF_CACHE) > 300:
            _PF_CACHE.clear()
        _PF_CACHE[hwnd] = [cls, v, now]
    return v


def focus_hwnd():
    """(前台窗口, 焦点控件)。焦点控件只能用 GetGUIThreadInfo 跨进程拿 (GetFocus 拿的是本线程的)。"""
    try:
        fg = int(user32.GetForegroundWindow())
        if not fg:
            return 0, 0
        tid = int(user32.GetWindowThreadProcessId(ctypes.c_void_p(fg), None))
        g = GUITHREADINFO()
        g.cbSize = ctypes.sizeof(GUITHREADINFO)
        if tid and user32.GetGUIThreadInfo(tid, ctypes.byref(g)) and g.hwndFocus:
            return fg, int(g.hwndFocus)
        return fg, fg
    except Exception:
        return 0, 0


def password_context():
    """**钩子线程每键调用** —— 只读后台监视线程发布的原子快照, 绝不跨进程 GetGUIThreadInfo/SendMessageTimeoutW,
    彻底消除 LL 键盘钩子因目标窗口忙或超时导致的 ~1s 系统级按键卡顿。"""
    if not _PF_EN[0]:
        return False
    fg = int(user32.GetForegroundWindow())
    if not fg:
        return False
    snap = _PF_SNAPSHOT[0]
    if snap[0] == fg and (_time.monotonic() - snap[3]) < 2.5:
        return bool(snap[2])
    _PF_WAKE.set()
    return False


_PF_SRC_ENV = 'WGIME_PF_HELPER_SRC'
_PF_BOOTSTRAP = ("import os,sys\n"
                 "sys.path[:]=[p for p in sys.path if p not in ('','.',os.getcwd())]\n"
                 "exec(compile(os.environ.pop('%s'),'<wgime-pf-helper>','exec'))\n" % _PF_SRC_ENV)
# 探测助手源码: 只干一件事 —— 问 UIA "焦点元素 IsPassword?"。独立进程, 主进程不碰 COM。
# 协议: 一行一个 JSON 请求 {"id":N,"op":"password","hwnd":H,"fg":F} -> 回 {"type":"result",...,"is_password":true/false/null}
_EMBEDDED_PF_HELPER = r'''# -*- coding: utf-8 -*-
"""WgIme password probe helper. UIA lives only in this process."""
import ctypes, ctypes.wintypes as w, json, os, sys, time

def emit(o):
    sys.stdout.write(json.dumps(o, ensure_ascii=False) + "\n")
    sys.stdout.flush()

VT_BOOL, VT_I4, VT_BSTR = 11, 3, 8
UIA_IS_PASSWORD = 30050

class GUID(ctypes.Structure):
    _fields_ = [("Data1", w.DWORD), ("Data2", w.WORD), ("Data3", w.WORD), ("Data4", ctypes.c_ubyte * 8)]

class VARIANT(ctypes.Structure):   # x64 上共 24 字节; 少了会写越界
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort),
                ("r3", ctypes.c_ushort), ("v", ctypes.c_byte * 16)]

def guid(s):
    g = GUID()
    if ctypes.windll.ole32.CLSIDFromString(s, ctypes.byref(g)) < 0:
        raise OSError("CLSIDFromString " + s)
    return g

def pv(p):
    try:
        return int(p.value or 0) if hasattr(p, "value") else int(p or 0)
    except Exception:
        return 0

def call(p, i, rt, args, *xs):
    v = ctypes.cast(p, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    addr = pv(v[i])
    if addr < 0x10000:
        raise OSError("bad vtable slot %d" % i)
    return ctypes.WINFUNCTYPE(rt, ctypes.c_void_p, *args)(addr)(p, *xs)

ole32 = ctypes.OleDLL("ole32")
CLSID_CUIA = guid("{FF48DBA4-60EF-4201-AA87-54103EEF594E}")
IID_IUIA = guid("{30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}")

def prop(el, pid):
    """读一个 UIA 属性, 返回 (vt, 值). vt 说明"不支持"(VT_ERROR=5/VT_EMPTY=0)时值为 None。"""
    var = VARIANT()
    hr = call(el, 10, ctypes.c_long, [ctypes.c_int, ctypes.POINTER(VARIANT)], pid, ctypes.byref(var))
    if hr < 0:
        return -1, None
    raw = bytes(var.v)
    if var.vt == VT_BOOL:
        return var.vt, bool(ctypes.c_short.from_buffer_copy(raw[0:2]).value)
    if var.vt == VT_I4:
        return var.vt, ctypes.c_int.from_buffer_copy(raw[0:4]).value
    if var.vt == VT_BSTR:
        ptr = ctypes.c_void_p.from_buffer_copy(raw[0:8]).value
        return var.vt, (ctypes.wstring_at(ptr) if ptr else "")
    return var.vt, None

def verdict(control_type, cls, is_pw):
    """**判定规则**(本机实测, 见 AGENTS-DETAIL §D57):
    ① UIA 直接给了 IsPassword 的布尔值 -> 用它 (原生控件/WinForms 之类);
    ② 否则看 Chromium 的特征: ControlType=Edit(50004) 且 **ClassName 就是 input 的 type**
       实测: password 框 ClassName='password', 普通框 'text'/'email', 且 IsPassword 一律 VT_ERROR
       (Chromium 没实现这个属性) —— 所以 'password' 就是能用上的那个信号;
    ③ Edit 却有别的 ClassName -> 明确不是密码框(False);
    ④ 连焦点元素都不是 Edit -> 看不出来(None), 让上层当"不是"并稍后重问。"""
    if is_pw is not None:
        return is_pw
    c = (cls or "").strip().lower()
    if control_type == 50004:                 # UIA_EditControlTypeId
        return c == "password"
    return None

def probe_once(auto, hwnd):
    """8=GetFocusedElement(关键: 浏览器/Qt 的密码框不是独立 HWND, 只能问"当前焦点元素";
    ElementFromHandle 拿到的只是 Pane, 问它 IsPassword 永远没有意义)。拿不到焦点才退 6。"""
    el = ctypes.c_void_p()
    try:
        hr = call(auto, 8, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(el))
        if (hr < 0 or not el.value) and hwnd:
            call(auto, 6, ctypes.c_long, [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                 ctypes.c_void_p(int(hwnd)), ctypes.byref(el))
        if not el.value:
            return None, "no-element"
        ct = prop(el, 30003)[1]
        cls = prop(el, 30005)[1]
        vt, ispw = prop(el, UIA_IS_PASSWORD)
        v = verdict(ct, cls, ispw)
        why = ("ispassword" if vt == VT_BOOL else "classname") + ":ct=%s,cls=%r" % (ct, cls)
        return v, why
    finally:
        if el.value:
            try:
                call(el, 2, w.ULONG, [])
            except Exception:
                pass

def probe(auto, hwnd, tries=3):
    """**第一次查询往往是凉的**: 实测(§D57) 助手刚起来那一下, GetFocusedElement 只回一个
    Pane(ct=50033, 22ms); 400ms 后再问就是 ct=50004/ClassName='password'(3ms)。所以没结论时
    就地重试(120ms 间隔), 不是把"看不出来"甩给宿主 —— 宿主那边再等 6s 去重问就太晚了。"""
    last = (None, "no-element")
    for i in range(tries):
        try:
            v, why = probe_once(auto, hwnd)
        except Exception as e:
            return None, "exc:%r" % (e,)
        if v is not None:
            return v, why + ("" if i == 0 else " retry%d" % i)
        last = (v, why)
        if i + 1 < tries:
            time.sleep(0.12)
    return last

def main():
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, w.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoCreateInstance.argtypes = [ctypes.POINTER(GUID), ctypes.c_void_p, w.DWORD,
                                       ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
    ole32.CoCreateInstance.restype = ctypes.c_long
    ole32.CoInitializeEx(None, 0)
    auto = ctypes.c_void_p()
    hr = ole32.CoCreateInstance(ctypes.byref(CLSID_CUIA), None, 1, ctypes.byref(IID_IUIA), ctypes.byref(auto))
    if hr < 0 or not auto.value:
        emit({"type": "error", "stage": "CoCreateInstance", "hr": hr})
        return 2
    emit({"type": "ready", "pid": os.getpid()})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            q = json.loads(line)
            t0 = time.perf_counter()
            hwnd = int(q.get("hwnd", 0) or 0)
            v, why = probe(auto, hwnd)
            emit({"type": "result", "id": int(q.get("id", 0) or 0), "op": "password", "hwnd": hwnd,
                  "fg": int(q.get("fg", 0) or 0), "is_password": v, "why": why,
                  "ms": round((time.perf_counter() - t0) * 1000, 2)})
        except Exception as e:
            emit({"type": "result", "op": "password", "ok": False, "error": repr(e)})
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
'''


def _pf_reader(proc):
    """助手回包线程: 只认 {"op":"password"}; hwnd/前台窗口对不上就丢 (= 焦点已经换了, 结论作废)。"""
    try:
        for line in proc.stdout:
            try:
                o = _json.loads(line)
                if o.get('type') != 'result' or o.get('op') != 'password':
                    continue
                hw = int(o.get('hwnd', 0) or 0)
                if not hw:
                    continue
                want = _PF_REQ_FG.pop(hw, None)
                cur = int(user32.GetForegroundWindow())
                if want is not None and want != cur:
                    _dlog('pf stale reject hwnd=%s want=%s cur=%s' % (hw, want, cur))
                    continue
                v = o.get('is_password')
                # 结论缓存: [前台窗口, 结论, 时刻, 有效期]. "看不出来"(None)只压 6s(快了再接再厉),
                # 明确结论压 30s —— 否则在浏览器普通输入框里打字会每 2s 白问一次 UIA。
                with _PF_CACHE_LOCK:
                    if len(_PF_UIA_CACHE) > 300:
                        _PF_UIA_CACHE.clear()
                    if v is None:
                        _PF_UIA_CACHE[hw] = [cur, False, _time.monotonic(), 6.0]
                        _PF_REQ.pop(hw, None)
                    else:
                        _PF_UIA_CACHE[hw] = [cur, bool(v), _time.monotonic(), 30.0]
                snap = _PF_SNAPSHOT[0]
                if snap[0] == cur and snap[1] == hw and v is not None:
                    _PF_SNAPSHOT[0] = (cur, hw, bool(v), _time.monotonic())
                _dlog('pf verdict hwnd=%s is_password=%r why=%r ms=%s'
                      % (hw, v, o.get('why'), o.get('ms')))
            except Exception as e:
                _dlog('pf IPC parse error ' + repr(e))
    finally:
        alive = _time.monotonic() - _PF_T0[0]
        if alive < 3.0:
            _PF_FAIL[0] += 1
            _dlog('pf helper died after %.2fs (fail #%d/3)' % (alive, _PF_FAIL[0]))
        else:
            _PF_FAIL[0] = 0
        _dlog('pf helper exited rc=%r' % (proc.poll(),))
        if _PF_PROC[0] is proc:
            _PF_PROC[0] = None


def _pf_start():
    if _PF_PROC[0] is not None and _PF_PROC[0].poll() is None:
        return True
    if _PF_FAIL[0] >= 3:
        return False
    now = _time.monotonic()
    if now - _PF_LAST_START[0] < 1.0:
        return False
    _PF_LAST_START[0] = now
    try:
        flags = getattr(_sp, 'CREATE_NO_WINDOW', 0)
        env = dict(os.environ)
        env[_PF_SRC_ENV] = PF_HELPER_SRC[0] or _EMBEDDED_PF_HELPER
        p = _sp.Popen([_sys.executable, '-u', '-c', _PF_BOOTSTRAP], stdin=_sp.PIPE, stdout=_sp.PIPE,
                      stderr=_sp.DEVNULL, text=True, encoding='utf-8', bufsize=1,
                      creationflags=flags, env=env)
        _PF_PROC[0] = p
        _PF_T0[0] = now
        _th.Thread(target=_pf_reader, args=(p,), name='WgImePassFieldIPC', daemon=True).start()
        _dlog('pf helper started pid=%d' % (p.pid,))
        return True
    except Exception as e:
        _dlog('pf start failed ' + repr(e))
        return False


def request_password_probe(hwnd, fg=0):
    """异步问一次助手(去抖 2s/控件). **绝不阻塞**: 管道满/助手没起来都只是这次没有结论。"""
    if not (_PF_EN[0] and _PF_UIA[0]) or not hwnd:
        return 0
    now = _time.monotonic()
    tries = _PF_TRIES.get(hwnd, 0)
    gap = 2.0 if tries < 3 else 10.0          # 问不出来就退避 (仍在同一控件上则不无限逼近)
    if now - _PF_REQ.get(hwnd, 0.0) < gap:
        return 0
    if not _pf_start():
        return 0
    with _PF_LOCK:
        p = _PF_PROC[0]
        if p is None:
            return 0
        _PF_ID[0] += 1
        rid = _PF_ID[0]
        try:
            fg = fg or int(user32.GetForegroundWindow())
            data = (_json.dumps({'id': rid, 'op': 'password', 'hwnd': int(hwnd), 'fg': int(fg)},
                                separators=(',', ':')) + '\n').encode('utf-8')
            _PF_REQ[hwnd] = now
            _PF_REQ_FG[hwnd] = int(fg)
            _PF_TRIES[hwnd] = tries + 1
            if len(_PF_TRIES) > 300:
                _PF_TRIES.clear()
            fd = p.stdin.fileno()
            try:
                os.set_blocking(fd, False)
            except Exception:
                pass
            os.write(fd, data)
        except Exception as e:
            _dlog('pf send failed ' + repr(e))
            _PF_REQ.pop(hwnd, None)
            _PF_REQ_FG.pop(hwnd, None)
            return 0
        return rid


def _pf_poll_once():
    """单拍: 读焦点 -> Win32/UIA 判定 -> 发布 _PF_SNAPSHOT (从 _pf_watch 拆出, 测试可同步驱动)。"""
    if not _PF_EN[0]:
        _PF_SNAPSHOT[0] = (0, 0, False, 0.0)
        return
    fg, hw = focus_hwnd()
    if hw:
        v = password_verdict(hw)
        is_pw = False
        if v is not None:
            is_pw = bool(v)
        elif _PF_UIA[0]:
            with _PF_CACHE_LOCK:
                c = _PF_UIA_CACHE.get(hw)
            ttl = (c[3] if len(c) > 3 else 30.0) if c else 0.0
            now = _time.monotonic()
            if c is not None and c[0] == fg and now - c[2] < ttl:
                is_pw = bool(c[1])
            else:
                request_password_probe(hw, fg)
        _PF_SNAPSHOT[0] = (fg, hw, is_pw, _time.monotonic())
    else:
        _PF_SNAPSHOT[0] = (0, 0, False, _time.monotonic())


def _pf_watch():
    """监视线程: 在后台更新 Win32 + UIA 密码框判定并发布原子快照 _PF_SNAPSHOT,
    使 WH_KEYBOARD_LL 钩子线程完全零跨进程调用。"""
    while True:
        try:
            _pf_poll_once()
        except Exception:
            pass
        _PF_WAKE.wait(0.08 if _PF_EN[0] else 0.5)
        _PF_WAKE.clear()


def pf_configure(enabled, uia=True):
    """开关 (main.apply_config / 托盘). 关掉时顺手干掉助手进程, 不留孤儿。"""
    _PF_EN[0] = bool(enabled)
    _PF_UIA[0] = bool(uia)
    if not _PF_EN[0] and _PF_PROC[0] is not None:
        try:
            _PF_PROC[0].kill()
        except Exception:
            pass
        _PF_PROC[0] = None
    if _PF_EN[0]:
        pf_start()


def pf_start():
    """起监视线程 (幂等; 开关关着就什么都不做, 零开销)。"""
    if not _PF_EN[0] or _PF_STARTED[0]:
        return False
    _PF_STARTED[0] = True
    _th.Thread(target=_pf_watch, name='WgImePassField', daemon=True).start()
    _dlog('passfield watch started (uia=%s)' % (_PF_UIA[0],))
    return True


def get_caret_pos():
    # Recovery v2 keeps keyboard/input path simple and deterministic.
    """光标屏幕坐标(主线程, 绝不阻塞). 顺序: UIA缓存(首选,后台刷新) -> GetGUIThreadInfo ->
    聚焦输入框矩形 -> 输入感知鼠标 -> 上次有效位 -> 前台窗口底部. UIA 不可用时自动回退纯 Win32."""
    import time as _t
    _t0 = _t.time()
    fg_now=int(user32.GetForegroundWindow())
    if _last_fg[0]!=fg_now:
        _last_fg[0]=fg_now;_last_caret[0]=None;_uia_el[0]=None;_guiti_hist.clear()
        _dlog('foreground changed: cleared caret caches hwnd=%s'%fg_now)
    # UIA 缓存(后台线程刷新的精确 caret)首选; 主线程只读缓存, 绝不在此跑 UIA.
    if _uia_el[0] is not None:               # 第五十二轮: 去掉了恒 False 的 `_uia_disabled` 死条件
        # UIA 缓存只在"前台窗口未变"时可靠(后台线程按前台刷新). 前台已变(刚切换应用)时缓存是旧窗口的
        # 坐标, 用它会让候选窗先跳到旧位置再跳回来(表现为"刚输入就跳"). 故前台变时忽略缓存, 走下去用 GUITI.
        if _uia_fg[0] == user32.GetForegroundWindow():
            _last_caret_source[0] = 'uia'
            _dlog('get_caret_pos: UIA-cache(%.1fms) -> %s' % ((_t.time()-_t0)*1000, _uia_el[0]))
            return _uia_el[0]
    hwnd_focus = 0                                # GUITI 的 hwndFocus (第五十二轮: 给下面兜底用)
    try:
        fg = user32.GetForegroundWindow()
        tid = user32.GetWindowThreadProcessId(fg, None)
        g = GUITHREADINFO()
        g.cbSize = ctypes.sizeof(GUITHREADINFO)
        ok = bool(user32.GetGUIThreadInfo(tid, ctypes.byref(g)))
        if ok:
            hwnd_focus = int(g.hwndFocus or 0)
        # 宽容判定(对齐 C# TryGetCaretScreenRect): 只要 hwndCaret 存在就采纳, 用 rcCaret.top 定位,
        # 容忍退化 caret(某些 Electron/Qt 给的是 2x2/零尺寸, 但 (x,y) 真实跟踪光标).
        if ok and g.hwndCaret:
            pt = POINT(g.rcCaret.left, g.rcCaret.top)
            user32.ClientToScreen(g.hwndCaret, ctypes.byref(pt))
            # 防最小化坐标(-32000)与越界.
            if pt.x > -10000 and pt.y > -10000:
                cand = (pt.x, pt.y)
                # 抖动检测: 若 caret 在历史里大幅往返/摆动(方向反复, 或单帧大幅跳), 判不可信,
                # 退回鼠标. 真光标通常原地或小幅单向移动, 不会剧烈横跳.
                if _caret_jittery(cand):
                    _dlog('get_caret_pos: GUITI jittery reject cand=%s' % (cand,))
                else:
                    _last_caret[0] = cand
                    _last_caret_source[0] = 'caret'
                    _dlog('get_caret_pos: GUITI ok(%.1fms) hwndCaret=%s rc=(%d,%d,%d,%d) -> %s' % (
                        (_t.time()-_t0)*1000, bool(g.hwndCaret),
                        g.rcCaret.left, g.rcCaret.top, g.rcCaret.right, g.rcCaret.bottom, cand))
                    return cand
            _dlog('get_caret_pos: GUITI degenerate(minimized?) hwndCaret=%s pt=(%d,%d)' % (
                bool(g.hwndCaret), pt.x, pt.y))
        else:
            _dlog('get_caret_pos: GUITI fail(%.1fms) ok=%s hwndCaret=%s rcCaret=(%d,%d,%d,%d) fg=%s' % (
                (_t.time()-_t0)*1000, ok, bool(g.hwndCaret),
                g.rcCaret.left, g.rcCaret.top, g.rcCaret.right, g.rcCaret.bottom, fg))
    except Exception as e:
        _dlog('get_caret_pos: GUITI exc(%.1fms) %s' % ((_t.time()-_t0)*1000, repr(e)))
    # GUITI 无 caret: 尝试聚焦输入框矩形(纯 Win32, 很多现代应用的文本控件是真 HWND).
    # 第五十二轮: 传 GUITI 拿到的 hwndFocus (原来 _focus_edit_rect 内部用线程本地的 GetFocus, 拿的是自己)
    fr = _focus_edit_rect(hwnd_focus)
    if fr is not None:
        _last_caret_source[0] = 'focus'
        _dlog('get_caret_pos: focus-edit(%.1fms) -> %s' % ((_t.time()-_t0)*1000, fr))
        return fr
    # Recovery v2: mouse fallback is intentionally disabled.
    if _last_caret[0]:
        _last_caret_source[0] = 'last'
        _dlog('get_caret_pos: last-cache(%.1fms) -> %s' % ((_t.time()-_t0)*1000, _last_caret[0]))
        return _last_caret[0]
    _last_caret_source[0] = 'fallback'
    _dlog('get_caret_pos: fallback-origin(%.1fms)' % ((_t.time()-_t0)*1000))
    return _foreground_client_origin()


def _input_aware_mouse_pos():
    """输入感知鼠标兜底位. 垂直 y = 鼠标 y(输入行常在鼠标附近高度); 水平 x:
    若鼠标在前台窗口内 -> 用鼠标 x; 否则(鼠标停在工具栏/屏幕角落) -> 用前台窗口水平中央,
    避免候选窗跑到屏幕角落. 返回 (x, y) 或 None."""
    p = _mouse_pos()
    if p is None:
        return None
    mx, my = p
    fg = user32.GetForegroundWindow()
    if fg:
        r = RECT()
        if user32.GetClientRect(fg, ctypes.byref(r)):
            tl = POINT(0, 0)
            user32.ClientToScreen(fg, ctypes.byref(tl))
            # 前台窗口的屏幕矩形
            win_l, win_t = tl.x, tl.y
            win_r, win_b = tl.x + r.right, tl.y + r.bottom
            if win_l <= mx <= win_r and win_t <= my <= win_b:
                return mx, my           # 鼠标在窗口内, 直接用(光标列接近鼠标横向)
            # 鼠标在窗口外 -> 水平取窗口中央, 垂直仍用鼠标 y(避免贴到屏幕角落)
            return win_l + r.right // 2, my
        # 拿不到窗口矩形, 退回鼠标点
        return mx, my
    return mx, my

def _mouse_pos():
    """鼠标光标屏幕坐标(非 UIA 兜底, 快速)."""
    try:
        p = POINT()
        if user32.GetCursorPos(ctypes.byref(p)):
            return p.x, p.y
    except Exception:
        pass
    return None


def _caret_jittery(cand):
    """判断 GUITI caret 候选是否"抖动/漂移"不可信. 若候选相对历史位置大幅往返(单帧跳变大且方向
    反复), 视为自绘应用的噪声(浏览器 etc), 返回 True -> 调用方退回鼠标. 真光标移动幅度小且方向一致."""
    _guiti_hist.append(cand)
    if len(_guiti_hist) < 2:
        return False
    # 连续两帧的位移
    prev = _guiti_hist[-2]
    dx = cand[0] - prev[0]
    dy = cand[1] - prev[1]
    import math as _m
    dist = _m.hypot(dx, dy)
    if dist > 120:      # 单帧跳超 120px(跨越整屏跳动), 很像噪声
        return True
    # 看最近 3 帧是否方向反复(先右后左 / 先上后下 来回横跳)
    if len(_guiti_hist) >= 3:
        p0 = _guiti_hist[-3]
        d1 = (cand[0] - prev[0], cand[1] - prev[1])
        d2 = (prev[0] - p0[0], prev[1] - p0[1])
        # x 方向或 y 方向出现明显反向(>40px) => 横跳
        if (d1[0] > 40 and d2[0] < -40) or (d1[0] < -40 and d2[0] > 40):
            return True
        if (d1[1] > 30 and d2[1] < -30) or (d1[1] < -30 and d2[1] > 30):
            return True
    return False


def _focus_edit_rect(hwnd_focus=None):
    """取"当前前台线程聚焦的那个控件"的屏幕矩形, 作为输入框位置的近似 (纯 Win32, 不依赖 UIA)。

    **第五十二轮修**: 原来用 `user32.GetFocus()` —— 它返回的是**调用线程**消息队列的焦点窗口,
    我们的线程跟前台应用不是同一个队列, 所以它要么是 NULL(这条兜底恒不触发=死代码), 要么返回
    **输入法自己的窗口**矩形(实测: 前台是 msedge 时返回本进程隐藏窗的位置 (12,12), 候选条直接
    锚到自己窗口上)。C# `TryGetCaretScreenRect` 从不用 GetFocus, 只用 GetGUIThreadInfo 的
    `hwndFocus` —— 调用方 `get_caret_pos()` 已经算出来了, 直接传进来。
    """
    try:
        if not hwnd_focus:
            return None
        hwnd = hwnd_focus
        r = RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return None
        w = r.right - r.left
        h = r.bottom - r.top
        # 合理输入框: 宽 > 40, 高 8~90, 且不是全屏.
        if w > 40 and 8 <= h <= 90 and w < 4000:
            # 用输入框左边缘下方作为候选窗锚点(贴近光标列/行).
            return r.left + 12, r.top + h // 2
    except Exception:
        pass
    return None


def _foreground_client_origin():
    """前台窗口底部居中的屏幕坐标(光标探测失败的回退, 贴近输入区而非左上角)."""
    try:
        fg = user32.GetForegroundWindow()
        if not fg:
            return None
        r = RECT()
        if user32.GetClientRect(fg, ctypes.byref(r)):
            tl = POINT(0, 0)
            user32.ClientToScreen(fg, ctypes.byref(tl))
            # 底部居中附近(略靠左, 贴近常见输入区/任务栏上方), 宽高按 1/3 估算.
            x = tl.x + r.right // 3
            y = tl.y + max(r.bottom - 60, 0)
            return x, y
        pt = POINT(0, 0)
        user32.ClientToScreen(fg, ctypes.byref(pt))
        return pt.x + 120, pt.y + 200
    except Exception:
        return None


def screen_workarea():
    r = RECT()
    user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)
    return r


def set_topmost(hwnd, async_pos=True):
    """把窗口提到 topmost z-order 最顶(默认异步 SWP_ASYNCWINDOWPOS|SWP_NOSENDCHANGING, 不阻塞主线程)."""
    try:
        user32.SetWindowPos.restype = w.BOOL
        user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                        ctypes.c_int, ctypes.c_int, w.UINT]
        flags = 0x0001 | 0x0002 | 0x0010                       # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
        if async_pos:
            flags |= 0x0400 | 0x4000                           # SWP_NOSENDCHANGING | SWP_ASYNCWINDOWPOS
        user32.SetWindowPos(ctypes.c_void_p(hwnd), ctypes.c_void_p(-1), 0, 0, 0, 0, flags)
    except Exception:
        pass


def move_topmost(hwnd, x, y):
    """把置顶浮层挪到 (x, y) —— **比 `Tk.geometry()` 便宜约 3 倍**(第六十九轮补充: 实测 1.95ms → 0.68ms)。

    为什么要自己写 SetWindowPos 而不是用 `top.geometry('+x+y')`: 后者在 Tk 里是一次完整的
    "几何请求 → 事件排队 → 真正 SetWindowPos", 每次都要付一遍 Tk 的解释器往返; 而这个小圆点
    跟着鼠标跑时是 **~30 次/秒** 的稳定开销, 用户能感觉出来(第六十九轮反馈"影响到鼠标移动")。
    四个标志各有用途:
      * `SWP_NOSIZE`  —— 只挪不动大小;
      * `SWP_NOACTIVATE` —— **绝不激活**(否则会把输入框焦点夺走);
      * `SWP_NOSENDCHANGING` —— 不发 `WM_WINDOWPOSCHANGING`, 免得惊动别的窗口;
      * `SWP_ASYNCWINDOWPOS` —— 异步排给窗口线程, 调用方立刻返回(实测落点仍然准确)。
    用 `HWND_TOPMOST` 而不是 `HWND_TOP` 顺带把置顶也保住了(这条路径不额外调 set_topmost)。
    """
    try:
        user32.SetWindowPos.restype = w.BOOL
        user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                        ctypes.c_int, ctypes.c_int, w.UINT]
        flags = 0x0001 | 0x0010 | 0x0400 | 0x4000     # NOSIZE|NOACTIVATE|NOSENDCHANGING|ASYNCWINDOWPOS
        return bool(user32.SetWindowPos(ctypes.c_void_p(int(hwnd)), ctypes.c_void_p(-1),
                                        int(x), int(y), 0, 0, flags))
    except Exception:
        return False


# ---- 一次性鼠标左键监听 (第七十四轮: 语音"点击落点") ----
# 为什么要它: 进程外工具没法可靠地知道"用户想把文字放进哪个输入框"。与其猜焦点, 不如让用户
# **点一下** —— 那一下点击本身就完成了"聚焦目标输入框", 我们只要在旁边等着发 Ctrl+V。
# 取自 harold-lu-bit/IMEDot / xiuleitan/MouthWrite 的那条"免注册路线"(见 §D11/§D13)。
_WH_MOUSE_LL = 14
_WM_LBUTTONDOWN = 0x0201
_MOUSE_PROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [('pt', POINT), ('mouseData', w.DWORD), ('flags', w.DWORD),
                ('time', w.DWORD), ('dwExtraInfo', ctypes.c_void_p)]


_click_watch = {'hook': None, 'proc': None, 'thread': None, 'error': ''}

# **CallNextHookEx 必须显式声明 argtypes**: 不声明时 ctypes 按默认 `c_int` 转换第 4 个参数(LPARAM),
# 而 64 位下 LPARAM 是个大整数 -> `OverflowError: int too long to convert`; 回调抛异常的后果是
# **这一次点击丢掉**(实测: 被点的窗口收不到 <Button-1>)。别删这两行。
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
_click_watch_lock = threading.Lock()


def click_watch_active():
    return _click_watch['hook'] is not None


def click_watch_error():
    """上一次装钩失败的原因 (空=没失败过); 装成功了也会清空。"""
    return _click_watch['error']


def click_watch_stop():
    """收钩 (幂等)。**每条路径都要调** —— 取色器那次"✕ 关窗没收钩, 之后鼠标左键被吞"的教训。"""
    with _click_watch_lock:
        h = _click_watch['hook']
        _click_watch['hook'] = None
        _click_watch['proc'] = None
    if h:
        try:
            user32.UnhookWindowsHookEx(ctypes.c_void_p(h))
        except Exception:
            pass


def click_watch_start(cb):
    """装一次性 `WH_MOUSE_LL`: **下一次鼠标左键按下**时调 cb() (在钩子线程里调, 由调用方自己
    `root.after(0, ...)` marshal 回 Tk 主线程), 然后**立刻收钩**。已装则不重复。

    两个刻意的选择:
    * **不吞这次点击** (`CallNextHookEx`): 这一下点击正是"聚焦目标输入框"的那一下, 吞了就白点了;
    * 收钩放在 cb 之前: 回调里要再点一次鼠标也不会被我们吃掉第二次。
    钩子跑在**自带消息循环**的 daemon 线程 (低层钩子要求装钩线程泵消息; 照抄取色器那套)。
    """
    if _click_watch['hook'] is not None:
        return False

    def _thread():
        def proc(nCode, wParam, lParam):
            if nCode >= 0 and wParam == _WM_LBUTTONDOWN:
                click_watch_stop()
                try:
                    cb()
                except Exception:
                    pass
                return user32.CallNextHookEx(None, nCode, wParam, lParam)   # 放行这一下
            return user32.CallNextHookEx(None, nCode, wParam, lParam)
        cb_ref = _MOUSE_PROC(proc)
        _click_watch['proc'] = cb_ref                  # 防 GC
        # **hMod 必须按指针取**: `GetModuleHandleW` 默认 restype 是 `c_int`, 64 位下 HMODULE(0x7FF6…)
        # 会被截断成负数 -> 传给 SetWindowsHookExW 必失败(而且返回 0 不报错)。实测: 截断后装不上,
        # NULL 或真实句柄都能装上 (见 %TEMP%\wg-r74-hook-diag.py)。
        kernel32.GetModuleHandleW.restype = ctypes.c_void_p
        kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
        user32.SetWindowsHookExW.restype = ctypes.c_void_p
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, _MOUSE_PROC, ctypes.c_void_p, w.DWORD]
        user32.UnhookWindowsHookEx.restype = w.BOOL
        user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
        hmod = kernel32.GetModuleHandleW(None)
        h = user32.SetWindowsHookExW(_WH_MOUSE_LL, cb_ref, hmod, 0)
        if not h:
            # 失败要**看得见**(always-on): 点击落点会静默退化成"空格确认", 不写日志就无从查起
            _click_watch['error'] = 'SetWindowsHookExW failed (hMod=%s, err=%s)' % (hmod, ctypes.get_last_error())
            dfn_always('click watch: %s' % _click_watch['error'])
            _click_watch['proc'] = None
            return
        _click_watch['error'] = ''
        _click_watch['hook'] = h
        msg = w.MSG()                                  # 装钩线程必须泵消息, 否则收不到回调
        while _click_watch['hook'] is not None:
            if user32.GetMessageW(ctypes.byref(msg), None, 0, 0) <= 0:
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    _click_watch['thread'] = threading.Thread(target=_thread, name='wgime-clickwatch', daemon=True)
    _click_watch['thread'].start()
    return True


def mouse_buttons_down():
    """左/右/中键**此刻**有没有按住 (拖动/框选/调窗口大小期间用, 见 `main._dot_tick`).

    只看 `GetAsyncKeyState` 的**高位**(0x8000 = 当前按下); 低位(自上次调用以来按过)刻意忽略 ——
    这里问的是"现在是不是在拖", 不是"刚才点过没有"。**不需要钩子、不需要焦点**, 开销可忽略。
    """
    try:
        for vk in (0x01, 0x02, 0x04):            # VK_LBUTTON / RBUTTON / MBUTTON
            if user32.GetAsyncKeyState(vk) & 0x8000:
                return True
    except Exception:
        pass
    return False


# ---- 浮层样式 (第六十九轮, 状态提示点) ----
_GWL_EXSTYLE = -20
_WS_EX_LAYERED = 0x00080000
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_TOPMOST = 0x00000008
_WS_EX_NOACTIVATE = 0x08000000


def _exstyle_api():
    """取 Get/SetWindowLongPtrW (32 位 Python 上没有 Ptr 版, 退回 Long 版)."""
    get = getattr(user32, 'GetWindowLongPtrW', None) or user32.GetWindowLongW
    setf = getattr(user32, 'SetWindowLongPtrW', None) or user32.SetWindowLongW
    get.restype = ctypes.c_ssize_t
    get.argtypes = [ctypes.c_void_p, ctypes.c_int]
    setf.restype = ctypes.c_ssize_t
    setf.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
    return get, setf


def top_level_hwnd(hwnd):
    """把 tk 的 `winfo_id()` 换成**真正的顶层外框** HWND (GA_ROOT); 换不到就原样返回.

    **第六十九轮实测的关键坑(真成品 dump 出来的)**: Tk 的 Toplevel 有**两层** HWND ——
    `winfo_id()` 返回的是 `TkChild`(Tk 的画布子窗口), 真正的顶层外框是它的**父窗口**
    (`TkTopLevel` = `GetParent` = `GetAncestor(GA_ROOT)`)。扩展样式只有写到**外框**上才起作用:

        winfo_id()  cls=TkChild     ex 里能看到我写的位(GetWindowLong 读得到) -> 没用!
        GA_ROOT     cls=TkTopLevel  ex=0x80088(只有 Tk 自己设的)              -> WM 看的是这个

    写到 TkChild 上的后果很隐蔽: `GetWindowLong` 读得回来(探针会假通过), 但窗口管理器不认 ——
    表现是"圆点老老实实跟着鼠标跑, 可它就是会抢焦点 / 挡住底下的点击 / 渲染成一块白"。
    凡是要设 NOACTIVATE / TRANSPARENT / 透明 / TOPMOST 的地方(状态提示点、候选条)都必须过这一层。
    """
    try:
        u32 = ctypes.windll.user32
        u32.GetAncestor.restype = ctypes.c_void_p
        u32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        h = u32.GetAncestor(ctypes.c_void_p(int(hwnd)), 2)          # GA_ROOT
        return int(h) if h else int(hwnd)
    except Exception:
        return int(hwnd)


def set_overlay_styles(hwnd, click_through=True):
    """把一个 tk 窗口变成"纯浮层": 不激活 + 不进任务栏 + 置顶 + (可选)**鼠标穿透**.

    第六十九轮(状态提示点)需要它 —— 12px 的小圆点跟着鼠标跑, 必须是:
      ① `WS_EX_NOACTIVATE`: **永不抢焦点**。否则它会从输入框里把焦点夺走(比"看不见状态"糟得多);
      ② `WS_EX_LAYERED|WS_EX_TRANSPARENT`: **鼠标穿透**, 否则它虽然只有 12px, 也会挡住光标附近的点击;
      ③ `WS_EX_TOOLWINDOW`: 不进任务栏、不进 Alt-Tab。
    这些是**进程级 Win32 样式**, 光靠 tk 的 `overrideredirect`/`attributes('-topmost')` 拿不到
    (bar.py 不需要穿透, 所以以前没有这层)。返回是否成功; 失败只记日志、不抛 —— 提示点不该拖垮输入法。

    **置顶不在这里做**: `WS_EX_TOPMOST`(0x8) 是**只读**位 —— 用它当 SetWindowLong 的入参
    Windows 会直接忽略(第六十九轮探针实测: OR 上 0x8 之后 `GetWindowLongPtrW` 读回来还是没有)。
    置顶必须走 `SetWindowPos(HWND_TOPMOST)` = 本模块的 `set_topmost()`(调用方自己调, bar.py 同款)。
    """
    try:
        get, setf = _exstyle_api()
        h = ctypes.c_void_p(int(hwnd))
        cur = int(get(h, _GWL_EXSTYLE))
        new = cur | _WS_EX_TOOLWINDOW | _WS_EX_NOACTIVATE
        if click_through:
            new |= _WS_EX_LAYERED | _WS_EX_TRANSPARENT
        if new != cur:
            setf(h, _GWL_EXSTYLE, new)
        return True
    except Exception as e:
        _dlog('overlay styles failed %r' % (e,))
        return False


def get_expanded_style(hwnd):
    """读窗口扩展样式 (探针用: 断言提示点真的 noactivate + 穿透 + toolwindow)."""
    try:
        get, _setf = _exstyle_api()
        return int(get(ctypes.c_void_p(int(hwnd)), _GWL_EXSTYLE))
    except Exception:
        return 0


def shell_execute(path, args='', cwd=None):
    """ShellExecuteW 'open' (对齐 C# `ProcessStartInfo { UseShellExecute = true }` + `Arguments`):
    exe / 相对或绝对路径 / 文件夹 / URL 都能启动, 且参数**不经过 cmd.exe**(避免 & ^ % 被 shell 解释)。
    返回是否成功 (ShellExecuteW > 32 视为成功)。"""
    try:
        shell32 = ctypes.windll.shell32
        shell32.ShellExecuteW.restype = ctypes.c_ssize_t
        shell32.ShellExecuteW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
                                          ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_int]
        r = shell32.ShellExecuteW(None, 'open', str(path), (str(args) or None),
                                  (str(cwd) if cwd else None), 1)      # SW_SHOWNORMAL
        return int(r) > 32
    except Exception:
        return False


class MONITORINFO(ctypes.Structure):
    _fields_ = [('cbSize', w.DWORD), ('rcMonitor', RECT), ('rcWork', RECT), ('dwFlags', w.DWORD)]


def workarea_at(x, y):
    """返回 (x,y) 所在显示器的工作区 (多屏正确)."""
    try:
        pt = POINT(int(x), int(y))
        hmon = user32.MonitorFromPoint(pt, 2)                # MONITOR_DEFAULTTONEAREST
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            return mi.rcWork
    except Exception:
        pass
    return screen_workarea()


class CURSORINFO(ctypes.Structure):
    _fields_ = [('cbSize', w.DWORD), ('flags', w.DWORD), ('hCursor', ctypes.c_void_p), ('ptScreenPos', POINT)]


def cursor_pos():
    p = POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def get_pixel(x, y):
    hdc = user32.GetDC(0)
    try:
        px = gdi32.GetPixel(hdc, x, y)
    finally:
        user32.ReleaseDC(0, hdc)
    if px == 0xFFFFFFFF:      # CLR_INVALID: 取色失败(越屏/无DC) -> None, 避免误判为白色
        return None
    return px & 0xFF, (px >> 8) & 0xFF, (px >> 16) & 0xFF


_SELF_ELEVATED = [None]
_FG_INFO_CACHE = {}   # fg_hwnd -> (proc_name, elevated, monotonic_ts)


def _query_fg_info(fg):
    now = _time.monotonic()
    c = _FG_INFO_CACHE.get(fg)
    if c is not None and now - c[2] < 2.0:
        return c[0], c[1]
    name = ''
    elevated = False
    try:
        pid = w.DWORD()
        user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
        h = kernel32.OpenProcess(0x1000, False, pid.value)
        if h:
            try:
                buf = ctypes.create_unicode_buffer(512)
                size = w.DWORD(512)
                if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                    name = os.path.splitext(os.path.basename(buf.value))[0].lower()
                tok = w.HANDLE()
                if ctypes.windll.advapi32.OpenProcessToken(h, 0x8, ctypes.byref(tok)):
                    try:
                        elev = w.DWORD()
                        tsize = w.DWORD()
                        ok = ctypes.windll.advapi32.GetTokenInformation(tok, 20, ctypes.byref(elev), 4, ctypes.byref(tsize))
                        elevated = bool(ok and elev.value != 0)
                    finally:
                        kernel32.CloseHandle(tok)
            finally:
                kernel32.CloseHandle(h)
    except Exception:
        pass
    if len(_FG_INFO_CACHE) > 256:
        _FG_INFO_CACHE.clear()
    _FG_INFO_CACHE[fg] = (name, elevated, now)
    return name, elevated


def foreground_process_name():
    try:
        fg = int(user32.GetForegroundWindow())
        if not fg:
            return ''
        return _query_fg_info(fg)[0]
    except Exception:
        return ''


def self_elevated():
    if _SELF_ELEVATED[0] is not None:
        return _SELF_ELEVATED[0]
    try:
        v = bool(ctypes.windll.shell32.IsUserAnAdmin())
        _SELF_ELEVATED[0] = v
        return v
    except Exception:
        _SELF_ELEVATED[0] = False
        return False


def foreground_elevated():
    try:
        fg = int(user32.GetForegroundWindow())
        if not fg:
            return False
        return _query_fg_info(fg)[1]
    except Exception:
        return False


# ---- 插件窗口: 枚举 / 关闭 / 结束 (第八十三轮) ----
# 用途: 插件管理器里的「结束窗口」。插件窗口可能在**别的进程**里 (wgtranslate 的 detached 子进程),
# tk 的 winfo_children 根本看不到它, 所以只能走 EnumWindows + pid/exe 这套进程级原语。
_WM_CLOSE = 0x0010
_PROCESS_TERMINATE = 0x0001


def enum_top_windows():
    """枚举**可见且标题非空**的顶层窗口: `[(hwnd, pid, title), ...]`.

    不做任何过滤 —— "哪些窗口属于某个插件"的策略在 tools.plugin_window_match 里 (只认 python 进程)。
    """
    out = []
    try:
        u32 = user32
        u32.IsWindowVisible.argtypes = [ctypes.c_void_p]
        u32.IsWindowVisible.restype = w.BOOL
        u32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
        u32.GetWindowTextLengthW.restype = ctypes.c_int
        u32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
        u32.GetWindowTextW.restype = ctypes.c_int
        u32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(w.DWORD)]
        u32.GetWindowThreadProcessId.restype = w.DWORD
        proc = ctypes.WINFUNCTYPE(w.BOOL, ctypes.c_void_p, w.LPARAM)

        def _cb(hwnd, _lparam):
            try:
                if not u32.IsWindowVisible(hwnd):
                    return True
                n = int(u32.GetWindowTextLengthW(hwnd))
                if n <= 0:
                    return True                       # 无标题的窗口不是插件窗口(插件都会 title())
                buf = ctypes.create_unicode_buffer(n + 1)
                u32.GetWindowTextW(hwnd, buf, n + 1)
                pid = w.DWORD()
                u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                out.append((int(hwnd), int(pid.value), buf.value))
            except Exception:
                pass
            return True

        u32.EnumWindows.argtypes = [proc, w.LPARAM]
        u32.EnumWindows.restype = w.BOOL
        u32.EnumWindows(proc(_cb), 0)
    except Exception:
        pass
    return out


def process_exe_name(pid):
    """某个 pid 的可执行文件名(小写, 不含路径); 拿不到返回 ''.

    第八十三轮用它当**安全阀**: 只对 `python*` 进程的窗口动手 —— 万一标题匹配撞上了别的程序
    (插件名很短、用户恰好开了个同名窗口), 也不会把无关进程关掉/杀掉。
    """
    try:
        pid = int(pid)
        if pid <= 0:
            return ''
        kernel32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, w.DWORD,
                                                        ctypes.c_wchar_p, ctypes.POINTER(w.DWORD)]
        kernel32.QueryFullProcessImageNameW.restype = w.BOOL
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        h = kernel32.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ''
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = w.DWORD(512)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value).lower()
        finally:
            kernel32.CloseHandle(h)
    except Exception:
        pass
    return ''


def window_alive(hwnd):
    """窗口句柄还有效吗(进程死了句柄就无效)。"""
    try:
        user32.IsWindow.argtypes = [ctypes.c_void_p]
        user32.IsWindow.restype = w.BOOL
        return bool(user32.IsWindow(ctypes.c_void_p(int(hwnd))))
    except Exception:
        return False


def post_close(hwnd):
    """给窗口投一个 WM_CLOSE (= 用户点标题栏 ✕)。**投递即返回**, 不等对方处理。"""
    try:
        user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, w.WPARAM, w.LPARAM]
        user32.PostMessageW.restype = w.BOOL
        return bool(user32.PostMessageW(ctypes.c_void_p(int(hwnd)), _WM_CLOSE, 0, 0))
    except Exception:
        return False


def terminate_process(pid):
    """TerminateProcess 强杀。**拒绝 pid<=0 与本进程** —— 插件窗口可能就在 WgIme 自己进程里
    (pdf/clock 那种 `run()` 直接建窗), 杀它等于自杀; 那种窗口只能靠 WM_CLOSE 关。返回是否发出终止。"""
    try:
        pid = int(pid)
        if pid <= 0 or pid == os.getpid():
            return False
        kernel32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        kernel32.TerminateProcess.restype = w.BOOL
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        h = kernel32.OpenProcess(_PROCESS_TERMINATE, False, pid)
        if not h:
            return False
        try:
            return bool(kernel32.TerminateProcess(h, 1))
        finally:
            kernel32.CloseHandle(h)
    except Exception:
        return False
