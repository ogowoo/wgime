# -*- coding: utf-8 -*-
"""bar.py — tkinter 无边框置顶候选条 (真透明圆角 transparentcolor, 跟随光标, 分页指示, 双主题, 无边框)."""
import os
import time
import unicodedata
import tkinter as tk
import tkinter.font as tkfont

import win

TRANSPARENT = '#010203'   # 透明关键色 (圆角四角透明)
SNAP_PX = 24              # 靠边粘附阈值: 拖到离工作区边缘 24px 内就自动贴上去

# 双主题: dark = C# Morandi 深灰褐; light = 白底
THEMES = {
    'dark': dict(bg='#3B3836', text='#FFFFFF', sub='#B0ACA8', accent='#007AFF', alpha=0.88),
    'light': dict(bg='#FFFFFF', text='#1D1D1F', sub='#6E7485', accent='#007AFF', alpha=0.95),
}


def snap_to_edge(x, y, w, h, ra):
    """靠边粘附: 离工作区某条边 <= SNAP_PX 就把那条边贴齐, 返回 (x, y, snap_h, snap_v).

    水平/垂直各判一次(所以四个角也能贴); 拖离阈值外自动解除该方向的粘附 ——
    拖动是逐帧重算的, 往外拖会自然脱开。粘附状态由 CandBar._snap_h/_snap_v 记住,
    候选条变宽/变高时用 _apply_edge_snap 继续贴同一条边。
    """
    snap_h = snap_v = None
    if x - ra.left <= SNAP_PX:
        x, snap_h = ra.left, 'left'
    elif ra.right - (x + w) <= SNAP_PX:
        x, snap_h = max(ra.left, ra.right - w), 'right'
    if y - ra.top <= SNAP_PX:
        y, snap_v = ra.top, 'top'
    elif ra.bottom - (y + h) <= SNAP_PX:
        y, snap_v = max(ra.top, ra.bottom - h), 'bottom'
    return x, y, snap_h, snap_v


class CandBar:
    def __init__(self, root, data_dir=None):
        self.root = root
        self.theme = 'dark'
        # 位置持久化 (对齐 C# LoadPos/SavePos: DataDir\pos.txt, 内容 "x,y").
        # data_dir 为 None 时(测试/独立使用)不读写该文件, 行为与以前一致。
        self._pos_file = os.path.join(data_dir, 'pos.txt') if data_dir else None
        self._saved_pos = self._load_pos()
        self._pos_applied = False
        self.top = tk.Toplevel(root)
        self.top.overrideredirect(True)
        self.top.attributes('-topmost', True)
        self.top.attributes('-toolwindow', True)
        self.top.configure(bg=TRANSPARENT)
        try:
            self.top.attributes('-transparentcolor', TRANSPARENT)   # 真透明圆角 (四角透明)
        except Exception:
            pass
        self.canvas = tk.Canvas(self.top, bg=TRANSPARENT, highlightthickness=0, bd=0)
        self.canvas.pack(fill='both', expand=True)
        self.top.withdraw()
        self.canvas.bind('<ButtonPress-1>', self._drag_start)
        self.canvas.bind('<B1-Motion>', self._drag_move)
        self.canvas.bind('<ButtonRelease-1>', self._drag_end)   # 松手才落盘 (对齐 C# MouseUp -> SavePos)
        self._drag = {'x': 0, 'y': 0}
        self._snap_h = None      # 靠边粘附: 'left'/'right'/None
        self._snap_v = None      # 'top'/'bottom'/None
        self._pad = 10
        self._fc = tkfont.Font(family='Microsoft YaHei UI', size=9)
        self._fd = tkfont.Font(family='Microsoft YaHei UI', size=11)
        # Font.measure 会同步进入 Tcl；日志已捕获普通候选单次阻塞 2.18 秒。
        # 主输入路径改用纯 Python 字符宽度估算，缓存仅保留结果，避免 Tk 偶发停顿拖死输入队列。
        self._measure_cache = {}           # (id(font), text) -> px
        self._font_px = {id(self._fc): 7.0, id(self._fd): 8.5}
        self._last_geom = None   # 低通平滑的上一次窗口位置 (x, y)
        self._hide_after = None  # 防抖隐藏的 after 句柄
        self._anchor = None
        self._ipc_place_token = 0
        self._window_anchor = {}      # hwnd -> stable fallback anchor
        self._shell_windows = {}      # hwnd -> shell process verdict; avoid process lookup on every key
        self._root_hwnd = None        # 缓存 GA_ROOT 外框句柄, 避免每键 GetAncestor
        self._overlay_styled = False  # WS_EX_NOACTIVATE 是否已应用到顶层外框
        self._last_topmost_fg = 0
        self._canvas_warmed = False
        self._last_size = None
        self._last_geom_str = None
        self._last_draw_key = None
        # 位置记忆: 没显示过的窗口 winfo_x/y 是 0,0(写进 pos.txt 会把"上次位置"清成左上角);
        # 本次会话用户拖过之后才跟随实时位置, 否则每次 show 都回到会话位置(用户放哪儿就一直在哪儿)。
        self._shown_once = False
        self._user_moved = False
        self._pos_logged = False
        # Tk/Canvas/字体的首次 Tcl 调用可能集中卡在第一键；主循环空闲时提前完成冷启动。
        self.root.after_idle(self._warm_canvas)

    def _warm_canvas(self):
        """在候选条仍隐藏时预热 Canvas 与两套字体，避免第一键承担 Tk 冷启动成本。"""
        if self._canvas_warmed:
            return
        try:
            self._measure(self._fc, 'WgIme abc 0123')
            self._measure(self._fd, '1.候选文字')
            for sample in ('预热', '😀', '𠀀'):
                item = self.canvas.create_text(-1000, -1000, text=sample, font=self._fd)
                self.canvas.delete(item)
            self.top.update_idletasks()
            wid = self.top.winfo_id()
            rh = win.top_level_hwnd(wid)
            if rh != wid:
                self._root_hwnd = rh
                self._overlay_styled = win.set_overlay_styles(rh, click_through=False)
            self._canvas_warmed = True
        except Exception:
            pass

    def set_theme(self, name):
        if name in THEMES:
            self.theme = name
            self._last_draw_key = None
            self.top.attributes('-alpha', THEMES[name]['alpha'])

    def _measure(self, font, text):
        """纯 Python 宽度估算；候选热路径不得同步调用 Tcl 的 Font.measure。"""
        key = (id(font), text)
        v = self._measure_cache.get(key)
        if v is not None:
            return v
        unit = self._font_px.get(id(font), 8.0)
        cells = 0.0
        for ch in str(text):
            if ch == '	':
                cells += 4.0
            elif unicodedata.east_asian_width(ch) in ('W', 'F'):
                cells += 2.0
            elif ch.isspace():
                cells += 0.55
            elif ch in "ilI.,'!:;|":
                cells += 0.55
            elif ch in 'mwMW@#%&':
                cells += 1.35
            else:
                cells += 1.0
        v = int(cells * unit + 0.5)
        self._measure_cache[key] = v
        if len(self._measure_cache) > 20000:
            self._measure_cache.clear()
        return v

    def _round_rect(self, c, x1, y1, x2, y2, r, **kw):
        r = min(r, (x2 - x1) // 2, (y2 - y1) // 2)
        c.create_polygon([(x1 + r, y1), (x2 - r, y1), (x2, y1), (x2, y1 + r), (x2, y2 - r), (x2, y2),
                          (x2 - r, y2), (x1 + r, y2), (x1, y2), (x1, y2 - r), (x1, y1 + r), (x1, y1)],
                         smooth=True, **kw)

    def _ipc_reposition(self, w, h, token):
        if token != getattr(self, '_ipc_place_token', 0):
            return
        try:
            if not self.top.winfo_ismapped():
                return
            pos=win.get_ipc_caret()
            if not pos:
                return
            cx,cy=pos
            ra=win.workarea_at(cx,cy)
            x,y=cx,cy+6
            if x+w>ra.right: x=ra.right-w
            if x<ra.left: x=ra.left
            if y+h>ra.bottom: y=max(ra.top,cy-h-6)
            if y<ra.top: y=ra.top
            self._set_geom('%dx%d+%d+%d'%(w,h,x,y))
            fg=win.user32.GetForegroundWindow()
            self._anchor=(x,y,fg);self._window_anchor[fg]=(x,y)
            rh = self._root_hwnd or win.top_level_hwnd(self.top.winfo_id())
            self._root_hwnd = rh
            win.set_topmost(rh, async_pos=True)
        except Exception:
            pass

    def show(self, header, code, cands, sel, page=0, total=1, follow=True, fixed=None):
        _show_t0 = time.perf_counter()
        _request_ms = 0.0
        _layout_ms = 0.0
        _position_ms = 0.0
        _caret_source = 'none'
        if follow and cands:
            _request_t0 = time.perf_counter()
            win.request_caret_refresh('bar.show code=%s cands=%d' % (code, len(cands)))
            _request_ms = (time.perf_counter() - _request_t0) * 1000.0
        # 进入时窗口是否已映射(未隐藏): 用于"刚显示(从隐藏恢复)则直接贴目标, 不做从旧位置的平滑滑动".
        was_visible = False
        try:
            was_visible = self.top.winfo_ismapped()
        except Exception:
            was_visible = False
        # 取消待执行的防抖隐藏(上屏后紧跟的下一键会让 hide 的延迟回调失效前先取消).
        try:
            if self._hide_after is not None:
                self.top.after_cancel(self._hide_after)
                self._hide_after = None
        except Exception:
            pass
        # 不在绘制前唤醒窗口；尺寸、内容和位置全部提交后再一次性显示，
        # 避免 Windows 合成旧画布、透明尾部或尚未完成圆角的中间帧。
        t = THEMES[self.theme]
        c = self.canvas
        # 候选显示截断: 超长词(整句/长词)截断 + 省略号, 避免候选条无限宽
        wa = win.screen_workarea()
        # 候选条最大宽度: 不铺满屏, 封顶 min(屏幕宽-24, 880px); ≥240
        max_w = max(240, min((wa.right - wa.left) - 24, 880))
        line1 = self._pad + self._measure(self._fc, header) + self._measure(self._fc, code)
        page_ind = '◀ %d/%d ▶' % (page + 1, total) if total > 1 else ''
        ind_w = self._measure(self._fc, page_ind) if page_ind else 0
        # 动态收紧候选截断: 候选总宽超 max_w 时**逐级退化**, 而不是把提示切一半 ——
        # 第四十五轮修 (`测试 (imya)→dvdram` 曾被均匀砍到 8 字符, 于是显示成 `测试 (imya…`,
        # 译文一个字都看不见)。候选可以是普通字符串, 也可以是 main._cand_variants 给的
        # `(词, 全提示, 只译文提示)` 三元组 —— 三元组时渲染成 `截断后的词 + 提示`, 逐级:
        #   tier0 = 每条都挂 `(码)→译`; tier1 = **只给当前选中那条**挂 (其余只显示词);
        #   tier2 = 每条只挂译文 (丢编码); tier3 = 只剩词 (丢提示)。
        #   **提示永远是完整的**, 只有"词"本身太长才会截词 + 省略号。
        # 普通字符串 (没开反查/译文时) 走老路子: 整串按 24→8 字符截断。
        # (别写成 `for c in cands`: c 是上面的 canvas!)
        cands = list(cands or [])

        def _hint(_cd, tier, _i):
            if not isinstance(_cd, tuple) or len(_cd) < 3:
                return ''
            if tier == 0:
                return _cd[1]                          # 完整提示: 词 (码)→译
            if tier == 1:
                return _cd[1] if _i == sel else ''     # 只给当前选中那条挂 (反查/译文都还在)
            if tier == 2:
                return _cd[2]                          # 只挂译文: 词→译
            return ''                                  # 只剩词

        clipped = cands
        line2 = self._pad
        for tier in (0, 1, 2, 3):
            parts = []
            for _i, _cd in enumerate(cands):
                parts.append((_cd[0] if isinstance(_cd, tuple) else _cd, _hint(_cd, tier, _i)))
            last = parts
            for n in range(24, 3, -2):        # 第五十一轮: 截断下限 8 -> 4 字 (原来 8 字仍可能远超 max_w,
                last = [(w if len(w) <= n else w[:n] + '…') + h for (w, h) in parts]   # 窗口被硬钳后
                # 宽度规划只跨 Tcl 边界测量一次整行；原实现每轮逐候选 measure，
                # 冷缓存时最多触发 4 tier * 11 长度 * N 候选次同步 Tcl 调用。
                probe = '  '.join('%d.%s' % (i2 + 1, cnd) for i2, cnd in enumerate(last))
                line2 = self._pad + self._measure(self._fd, probe) + max(0, len(last) - 1) * 8
                if line2 <= max_w or n <= 4:
                    break
            clipped = last
            if line2 <= max_w:
                break                       # 这一级装得下就不必再丢提示了
        cands = clipped
        w = max(line1 + ind_w + 18, line2 + self._pad, 120)
        w = min(w, max_w)                              # 钳制到候选条最大宽度, 不再无限长
        h = 54
        _layout_ms = (time.perf_counter() - _show_t0) * 1000.0
        # 尺寸未变时跳过 Canvas configure；内容未变时跳过全量 delete+重绘。
        if self._last_size != (w, h):
            c.configure(width=w, height=h)
            self._last_size = (w, h)
        draw_key = (header, code, tuple(cands), sel, page_ind, self.theme, w, h)
        if not was_visible or draw_key != self._last_draw_key:
            self._last_draw_key = draw_key
            c.delete('all')
            # 圆角底 (fill=主题底; 四角透明由 transparentcolor 提供)
            self._round_rect(c, 0, 0, w - 1, h - 1, 10, fill=t['bg'])
            # header + code (行1)
            y = 6
            x = self._pad
            c.create_text(x, y, anchor='nw', text=header, fill=t['accent'], font=self._fc)
            x += self._measure(self._fc, header)
            c.create_text(x, y, anchor='nw', text=code, fill=t['sub'], font=self._fc)
            if page_ind:
                c.create_text(w - self._pad, y, anchor='ne', text=page_ind, fill=t['sub'], font=self._fc)
            # candidates (行2)
            y = 26
            x = self._pad
            for i, cand in enumerate(cands):
                text = '%d.%s' % (i + 1, cand)
                tw = self._measure(self._fd, text)
                if i == sel:
                    self._round_rect(c, x - 4, y, x + tw + 8, y + 26, 6, fill=t['accent'])
                    c.create_text(x + 2, y + 13, anchor='w', text=text, fill='#FFFFFF', font=self._fd)
                else:
                    c.create_text(x + 2, y + 13, anchor='w', text=text, fill=t['text'], font=self._fd)
                x += tw + 16
        # 定位: 固定位置(fixed) > 跟随光标(多屏钳制) > 开始菜单/搜索 Shell 固定右下角 > 拖动保持
        # 进程名查询偶发阻塞；按前台窗口缓存，避免每次输入重复进入系统调用。
        _fg_now = int(win.user32.GetForegroundWindow())
        if _fg_now not in self._shell_windows:
            if len(self._shell_windows) > 512:
                self._shell_windows.clear()
            self._shell_windows[_fg_now] = win.foreground_process_name() in (
                'startmenuexperiencehost', 'searchhost', 'shellexperiencehost')
        _shell = self._shell_windows[_fg_now]
        if isinstance(fixed, (tuple, list)):
            self._set_geom('%dx%d+%d+%d' % (w, h, fixed[0], fixed[1]))
        elif fixed == 'bottom-right':
            ra = win.screen_workarea()
            self._set_geom('%dx%d+%d+%d' % (w, h, ra.right - w - 16, ra.bottom - h - 8))
        elif fixed == 'bottom-center':
            ra = win.screen_workarea()
            self._set_geom('%dx%d+%d+%d' % (w, h, ra.left + (ra.right - ra.left - w) // 2, ra.bottom - h - 8))
        elif follow and not _shell:
            fg=_fg_now
            pos=win.get_ipc_caret()
            if pos:
                _caret_source = 'helper-cache'
                cx,cy=pos
                ra=win.workarea_at(cx,cy)
                x,y=cx,cy+6
            else:
                # No fresh helper result yet. Keep current visible position, or use deterministic fallback once.
                same_window = (self._anchor is not None and self._anchor[2] == fg)
                if was_visible and same_window:
                    _caret_source = 'visible-anchor'
                    x,y=self.top.winfo_x(),self.top.winfo_y()
                    ra=win.workarea_at(x,y)
                elif fg in self._window_anchor:
                    _caret_source = 'window-anchor'
                    x,y=self._window_anchor[fg]
                    ra=win.workarea_at(x,y)
                else:
                    _caret_source = 'sync-fallback'
                    base=win.get_caret_pos()
                    cx,cy=base if base else (100,100)
                    ra=win.workarea_at(cx,cy)
                    x,y=cx,cy+6
                    self._window_anchor[fg]=(x,y)
            if x+w>ra.right: x=ra.right-w
            if x<ra.left: x=ra.left
            if y+h>ra.bottom: y=max(ra.top,y-h-12)
            if y<ra.top: y=ra.top
            self._set_geom('%dx%d+%d+%d'%(w,h,x,y))
            self._anchor=(x,y,fg)
            if len(self._window_anchor) > 512:
                self._window_anchor.clear()
            self._window_anchor[fg]=(x,y)
            # Consume the helper result after it arrives. Later keystrokes invalidate older callbacks.
            self._ipc_place_token += 1
            tok=self._ipc_place_token
            # 单次延迟复位已足够消费 helper 结果；取消第二次重复定位，避免每次按键额外触发布局。
            self.top.after(50, lambda: self._ipc_reposition(w,h,tok))
        elif _shell:
            # 开始菜单/搜索类 UI: 固定屏幕右下角并贴着任务栏上方(避开浮窗, 不遮挡中央)
            ra = win.screen_workarea()
            self._set_geom('%dx%d+%d+%d' % (w, h, ra.right - w - 16, ra.bottom - h - 8))
        else:
            # 固定模式(用户可拖动): 保持当前位置, 但候选变宽/高时 clamp 到工作区, 避免超屏看不到;
            # 若之前拖到屏幕边缘粘附过, 这里按粘附边重新贴齐 (候选条变宽也不会离开那条边)。
            cx, cy = self.top.winfo_x(), self.top.winfo_y()
            # 第五十一轮: 钳制要用**候选条所在那块屏**的工作区 —— 原来固定取主屏(SPI_GETWORKAREA),
            # 多显示器下会把拖到副屏的候选条硬拉回主屏(pos.txt 里的副屏坐标同样被钳)。取不到再退回主屏。
            try:
                ra = win.workarea_at(cx + w // 2, cy + h // 2) or win.screen_workarea()
            except Exception:
                ra = win.screen_workarea()
            if self._user_moved:
                pass          # 本次会话拖过 -> 跟随用户拖到的实时位置
            elif self._saved_pos is not None:
                # 上次拖到/粘到的位置 (重启后仍在原处); 顺带按当前尺寸重新推断该贴哪条边
                cx, cy = self._saved_pos
                _x, _y, self._snap_h, self._snap_v = snap_to_edge(cx, cy, w, h, ra)
            elif not cx and not cy:
                cx, cy = ra.left + (ra.right - ra.left - w) // 2, ra.bottom - h - 40
            self._pos_applied = True
            cx, cy = self._apply_edge_snap(cx, cy, w, h, ra)
            if cx + w > ra.right:
                cx = ra.right - w
            if cx < ra.left:
                cx = ra.left
            if cy + h > ra.bottom:
                cy = ra.bottom - h
            if cy < ra.top:
                cy = ra.top
            self._set_geom('%dx%d+%d+%d' % (w, h, cx, cy))
        _position_ms = (time.perf_counter() - _show_t0) * 1000.0 - _layout_ms
        # 记录实际几何位置供低通平滑使用(之前 _last_geom 从未赋值 -> 平滑没生效).
        # 只在窗口已映射且坐标合理时记录, 避免首次/隐藏时读到 0/0 污染平滑起始点.
        try:
            if self.top.winfo_viewable() and self.top.winfo_ismapped():
                self._last_geom = (self.top.winfo_x(), self.top.winfo_y())
        except Exception:
            pass
        # 仅在首次显示且未预热外框时同步 flush；之后只 deiconify()，交由 Tk 空闲周期绘制，避免 DWM 阻塞。
        if not was_visible:
            if not self._shown_once and not self._canvas_warmed:
                self.top.update_idletasks()
            self.top.deiconify()
        self._shown_once = True
        if not self._pos_logged:
            self._pos_logged = True
            try:
                ra = win.workarea_at(w // 2, h // 2) or win.screen_workarea()
                win._dlog('bar pos: saved=%r now=(%d,%d) user_moved=%s snap=(%s,%s) workarea=(%d,%d,%d,%d)'
                          % (self._saved_pos, self.top.winfo_x(), self.top.winfo_y(),
                             self._user_moved, self._snap_h, self._snap_v,
                             ra.left, ra.top, ra.right, ra.bottom))
            except Exception:
                pass
        # 缓存顶层外框句柄并施加 WS_EX_NOACTIVATE；仅在刚显示或前台切换时异步刷新 topmost。
        if self._root_hwnd is None:
            wid = self.top.winfo_id()
            rh = win.top_level_hwnd(wid)
            if rh != wid:
                self._root_hwnd = rh
        if self._root_hwnd:
            if not self._overlay_styled:
                self._overlay_styled = win.set_overlay_styles(self._root_hwnd, click_through=False)
            if not was_visible or _fg_now != self._last_topmost_fg:
                self._last_topmost_fg = _fg_now
                win.set_topmost(self._root_hwnd, async_pos=True)
        _total_ms = (time.perf_counter() - _show_t0) * 1000.0
        try:
            win._dlog('bar.show: request=%.2fms layout=%.2fms position=%.2fms present=%.2fms total=%.2fms caret=%s visible=%s' % (_request_ms, _layout_ms, _position_ms, max(0.0, _total_ms - _layout_ms - _position_ms), _total_ms, _caret_source, was_visible))
        except Exception:
            pass

    def _load_pos(self):
        """读上次拖到/粘到的位置 (C# `LoadPos`: DataDir\\pos.txt = "x,y"). 读不出就返回 None."""
        if not self._pos_file:
            return None
        try:
            try:
                import engine as _eng            # 用户可改的文本 -> 宽松解码 (AGENTS §28)
                txt = _eng.read_text(self._pos_file)
            except Exception:
                with open(self._pos_file, 'rb') as f:
                    txt = f.read().decode('utf-8', 'replace')
            parts = txt.strip().split(',')
            if len(parts) == 2:
                return (int(parts[0].strip()), int(parts[1].strip()))
        except Exception:
            pass
        return None

    def _save_pos(self):
        """落盘当前位置 (C# `SavePos`). 写失败不影响使用 (位置本来就只是体验).

        没显示过(winfo 还是 0,0)时**绝不写**: 否则一次多余的落盘就把"上次位置"清成左上角,
        下次启动候选条就跑到屏幕角落 —— 用户报的"重启后位置不对"就是这条路径。
        """
        if not self._pos_file or not self._shown_once:
            return
        try:
            if self.top.winfo_ismapped():
                x, y = self.top.winfo_x(), self.top.winfo_y()
            else:
                # 未映射窗口 winfo_x/y 是冻结旧值 (建窗即 withdraw 后不再跟踪 geometry) —
                # 退而解析请求的几何字符串; 已映射时仍用 winfo(真实位置, 含外部挪动)。
                # (1.2.20 perf-ux 补丁建窗加了 withdraw 引入的回归, bar-pos-test B3/B5)
                xy = self.top.geometry().split('+')
                x, y = int(xy[-2]), int(xy[-1])
            with open(self._pos_file, 'w', encoding='utf-8', newline='\n') as f:
                f.write('%d,%d' % (x, y))
            self._saved_pos = (x, y)
        except Exception:
            pass

    def save_pos(self):
        """外部落盘入口 (main 退出前调用): 位置是"退出前的位置", 不能只靠鼠标松手那一次."""
        self._save_pos()

    def _drag_start(self, e):
        self._drag['x'] = e.x_root - self.top.winfo_x()
        self._drag['y'] = e.y_root - self.top.winfo_y()

    def _drag_move(self, e):
        x = e.x_root - self._drag['x']
        y = e.y_root - self._drag['y']
        w = max(1, self.top.winfo_width())
        h = max(1, self.top.winfo_height())
        x, y, self._snap_h, self._snap_v = snap_to_edge(x, y, w, h, win.workarea_at(x + w // 2, y + h // 2))
        self.top.geometry('+%d+%d' % (x, y))
        self._user_moved = True
        fg=win.user32.GetForegroundWindow()
        self._anchor = (x, y, fg)
        self._window_anchor[fg] = (x, y)

    def _drag_end(self, _e=None):
        """拖动结束 -> 记住位置 (对齐 C# `lbl.MouseUp -> SavePos()`)."""
        self._user_moved = True
        self._save_pos()

    def _apply_edge_snap(self, x, y, w, h, ra):
        """靠边粘附的"保持"部分: 候选条变宽/变高(候选数量变化)后, 依然贴着当初粘的那条边."""
        if self._snap_h == 'left':
            x = ra.left
        elif self._snap_h == 'right':
            x = ra.right - w
        if self._snap_v == 'top':
            y = ra.top
        elif self._snap_v == 'bottom':
            y = ra.bottom - h
        return x, y

    def _set_geom(self, geom_str):
        # 缓存只信"没人动过": 无参 geometry() 返回当前请求的几何字符串(Tk 本地查询, 无系统调用),
        # 与缓存不一致 = 窗口被外部(拖动/别的程序)挪过, 必须重设 —— 否则"未拖动时每次 show 回会话
        # 位置"的契约会被缓存静默吞掉 (1.2.20 perf-ux 补丁引入的回归, bar-pos-test B2)。
        if geom_str != self._last_geom_str or geom_str != self.top.geometry():
            self._last_geom_str = geom_str
            self.top.geometry(geom_str)

    def hide(self):
        self._last_draw_key = None
        """候选窗隐藏. 加防抖: 延迟 withdraw, 若期间又 show(连续输入/上屏后紧跟下一键)则不隐藏,
        避免候选框在快速连打/上屏瞬间"闪一下消失"."""
        try:
            if self._hide_after is not None:
                self.top.after_cancel(self._hide_after)
        except Exception:
            pass
        try:
            self._hide_after = self.top.after(160, self._do_hide)
        except Exception:
            self._do_hide()

    def _do_hide(self):
        self._hide_after = None
        self._ipc_place_token += 1
        self._anchor = None
        self._last_geom = None
        try:
            self.top.withdraw()
        except Exception:
            pass
