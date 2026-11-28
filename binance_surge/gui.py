"""Tkinter UI (dark dashboard look): header with status + buttons, four stat tiles and two cards with the coin lists.

In every row: double-click a ticker = open the coin in Vataga.terminal (it runs on the same Mac); the "Chart" chip opens
a mini chart (mouse wheel / trackpad = scroll through history) and the "Copy" chip copies the ticker.
The look itself lives in theme.py.
"""

from __future__ import annotations

import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

from . import __version__, notifier, popups, theme, vataga
from .binance_api import CHART_INTERVALS, BinanceApi, Candle
from .chart import MAX_VIEW, MIN_VIEW, build_scene, clamp_offset, clamp_view, visible
from .monitor import Monitor
from .platform_utils import SleepGuard, open_file
from .settings import (
    APP_NAME, Settings, alert_times_path, alerts_log_path, clear_alerts_log, load_settings, save_settings,
)
from .theme import Card, DataTable, PillButton, Tile

MAX_LOG_LINES = 300

# (settings key, label, python type, minimum allowed value); label None = section header
SETTINGS_FIELDS = [
    ("Окно 1: всплеск объёма и NATR", None, None, None),
    ("surge_min_volume_million", "Мин. объём за 24 ч (млн USDT)", float, 0.0),
    ("surge_min_natr", "Мин. NATR за последнее окно (%)", float, 0.0),
    ("surge_volume_ratio", "Объём вырос больше чем (x от обычного)", float, 0.0),
    ("surge_natr_ratio", "NATR вырос больше чем (x от обычного)", float, 0.0),
    ("surge_cooldown_minutes", "Пауза между уведомлениями по монете (мин)", int, 0),
    ("surge_min_oi_growth_percent", "Рост открытого интереса, не меньше (%, 0 = выкл.)", float, 0.0),
    ("Окно 2: топ монет по числу сделок", None, None, None),
    ("top_min_volume_million", "Мин. объём за 24 ч (млн USDT)", float, 0.0),
    ("top_min_trades", "Мин. число сделок за последнее окно", int, 0),
    ("top_min_natr", "Мин. NATR за последнее окно (%)", float, 0.0),
    ("top_min_oi_growth_percent", "Рост открытого интереса, не меньше (%, 0 = выкл.)", float, 0.0),
    ("top_count", "Сколько монет в списке", int, 1),
    ("Общие", None, None, None),
    ("window_minutes", "Длина окна: «последние N минут»", int, 1),
    ("surge_oi_window_minutes", "Период открытого интереса для обоих окон (мин, 5 - 1440)", int, 5),
    ("baseline_minutes", "История для «обычного» уровня (мин)", int, 15),
    ("check_interval_minutes", "Интервал проверки (мин)", int, 1),
    ("popup_auto_close_sec", "Закрывать всплывающие окна через (сек, 0 = никогда)", int, 0),
]


def fmt_million(value: float) -> str:
    return f"{value / 1e6:,.1f}"


def signed_cell(value: float | None, digits: int = 1, arrow: bool = False) -> tuple[str, str]:
    """Number with a sign, green when positive and red when negative."""
    if value is None:
        return "-", theme.MUTED
    color = theme.GOOD if value > 0 else (theme.BAD if value < 0 else theme.TEXT)
    if arrow:
        return f"{'▲' if value >= 0 else '▼'} {abs(value):.{digits}f}", color
    return f"{value:+.{digits}f}", color


SURGE_COLUMNS = [
    ("ticker", "Тикер", 118, "w"),
    ("vol_x", "Объём x", 62, "e"),
    ("natr_x", "NATR x", 56, "e"),
    ("natr", "NATR %", 58, "e"),
    ("oi", "ОИ %", 52, "e"),
    ("vol24", "Об. 24ч, млн", 76, "e"),
]

TOP_COLUMNS = [
    ("ticker", "Тикер", 118, "w"),
    ("trades", "Сделки", 72, "e"),
    ("natr", "NATR %", 62, "e"),
    ("oi", "ОИ %", 56, "e"),
    ("vol24", "Об. 24ч, млн", 80, "e"),
]


class ChartWindow(tk.Toplevel):
    """Mini chart of a coin. Mouse wheel = scroll through history, Ctrl + wheel = zoom, Home / End = oldest / newest.

    1000 candles are loaded once (one small request); the newest candles are refreshed every few seconds."""

    REDRAW_MS = 1000
    REFRESH_SEC = 10

    def __init__(self, app: "App", symbol: str) -> None:
        super().__init__(app)
        self.app = app
        self.symbol = symbol
        self.title(f"{symbol} — график")
        self.geometry("860x520+140+90")
        self.candles: list[Candle] = []
        self.view = 120          # candles on the screen
        self.offset = 0          # newest candles scrolled out of view
        self.error = ""
        self._fetching = False
        self._fetched_at = 0.0
        self._full_loaded_interval = ""
        self._job = None

        self.configure(bg=theme.BG)
        top = tk.Frame(self, bg=theme.BG)
        top.pack(fill="x", padx=12, pady=(10, 6))
        tk.Label(top, text=symbol, bg=theme.BG, fg=theme.TEXT, font=theme.font(16, "bold")).pack(side="left")
        tk.Label(top, text="   Свечи", bg=theme.BG, fg=theme.MUTED, font=theme.font(10)).pack(side="left")
        self.interval_var = tk.StringVar(value="1m")
        box = ttk.Combobox(top, textvariable=self.interval_var, values=CHART_INTERVALS, width=5, state="readonly")
        box.pack(side="left", padx=6)
        box.bind("<<ComboboxSelected>>", lambda _e: self._interval_changed())
        PillButton(top, "К последним", self.go_newest, style="secondary", height=26, size=10).pack(side="left", padx=(8, 0))
        frame = tk.Frame(self, bg=theme.CARD, highlightbackground=theme.BORDER, highlightthickness=1)
        frame.pack(fill="both", expand=True, padx=12)
        self.canvas = tk.Canvas(frame, bg=theme.CARD, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.info = tk.StringVar(value="")
        tk.Label(self, textvariable=self.info, bg=theme.BG, fg=theme.MUTED, font=theme.font(10), anchor="w").pack(
            fill="x", padx=12, pady=(6, 10))

        # the wheel goes to the focused widget on Windows, so bind it on the window itself
        self.bind("<MouseWheel>", self._wheel)
        self.bind("<Control-MouseWheel>", self._ctrl_wheel)
        self.bind("<Button-4>", lambda e: self._scroll(+1))        # Linux
        self.bind("<Button-5>", lambda e: self._scroll(-1))
        self.bind("<Left>", lambda e: self._scroll(+1))
        self.bind("<Right>", lambda e: self._scroll(-1))
        self.bind("<Home>", lambda e: self._set_offset(10 ** 9))
        self.bind("<End>", lambda e: self.go_newest())
        self.canvas.bind("<Configure>", lambda _e: self._draw_safe())
        self.canvas.bind("<Enter>", lambda _e: self.canvas.focus_set())
        self.protocol("WM_DELETE_WINDOW", self._close)
        self._tick()

    # ---------------------------------------------------------------- data

    def _close(self) -> None:
        if self._job is not None:
            self.after_cancel(self._job)
        self.app.charts.pop(self.symbol, None)
        self.destroy()

    def _interval_changed(self) -> None:
        self.candles = []
        self.offset = 0
        self._fetched_at = 0.0
        self._tick(reschedule=False)

    def _tick(self, reschedule: bool = True) -> None:
        if time.time() - self._fetched_at >= self.REFRESH_SEC and not self._fetching:
            self._start_fetch()
        self._draw_safe()
        if reschedule:
            self._job = self.after(self.REDRAW_MS, self._tick)

    def _start_fetch(self) -> None:
        self._fetching = True
        interval = self.interval_var.get()
        full = not self.candles or self._full_loaded_interval != interval

        def work() -> None:
            try:
                fresh = self.app.api.klines(self.symbol, 1000 if full else 5, interval=interval)
                if interval == self.interval_var.get():
                    if full:
                        self.candles = fresh
                        self._full_loaded_interval = interval
                    else:   # replace / append the newest candles
                        by_time = {c.open_time: c for c in self.candles}
                        by_time.update({c.open_time: c for c in fresh})
                        self.candles = [by_time[t] for t in sorted(by_time)][-2000:]
                self.error = ""
            except Exception as exc:
                self.error = str(exc)
            finally:
                self._fetched_at = time.time()
                self._fetching = False

        threading.Thread(target=work, daemon=True).start()

    # -------------------------------------------------------------- scrolling

    def _step(self) -> int:
        return max(1, self.view // 10)

    def _set_offset(self, offset: int) -> None:
        total = len(self.candles)
        self.view = clamp_view(self.view, total)
        self.offset = clamp_offset(offset, total, self.view)
        self._draw_safe()

    def go_newest(self) -> None:
        self._set_offset(0)

    def _scroll(self, direction: int) -> None:
        """direction +1 = back in time (older candles), -1 = forward."""
        self._set_offset(self.offset + direction * self._step())

    @staticmethod
    def _wheel_direction(event) -> int:
        delta = getattr(event, "delta", 0)
        return 1 if delta > 0 else (-1 if delta < 0 else 0)

    def _wheel(self, event) -> None:
        direction = self._wheel_direction(event)
        if direction:
            self._scroll(direction)

    def _ctrl_wheel(self, event) -> None:
        """Ctrl + wheel up = zoom in (fewer candles), down = zoom out."""
        direction = self._wheel_direction(event)
        if not direction:
            return
        factor = 0.8 if direction > 0 else 1.25
        self.view = max(MIN_VIEW, min(MAX_VIEW, int(round(self.view * factor))))
        self._set_offset(self.offset)

    # ------------------------------------------------------------------ draw

    def _draw_safe(self) -> None:
        try:
            self._draw()
        except Exception as exc:  # a drawing problem must never break the app
            self.info.set(f"Ошибка графика: {exc}")

    def _draw(self) -> None:
        c = self.canvas
        c.delete("all")
        width, height = max(c.winfo_width(), 300), max(c.winfo_height(), 160)
        if not self.candles:
            c.create_text(width / 2, height / 2, fill=theme.MUTED, text=self.error or "Загрузка свечей...")
            return
        total = len(self.candles)
        self.view = clamp_view(self.view, total)
        self.offset = clamp_offset(self.offset, total, self.view)
        shown = visible(self.candles, self.view, self.offset)
        last_price = self.candles[-1].close
        scene = build_scene(shown, last_price, width, height)
        right = width - 76
        for y, value in scene.ticks:
            c.create_line(8, y, right, y, fill=theme.BORDER, dash=(2, 4))
            c.create_text(right + 6, y, anchor="w", fill=theme.MUTED, font=theme.font(9), text=f"{value:.6g}")
        for x, y_high, y_low, y_open, y_close, is_up in scene.candles:
            color = theme.GOOD if is_up else theme.BAD
            c.create_line(x, y_high, x, y_low, fill=color)
            half = scene.body_width / 2
            c.create_rectangle(x - half, min(y_open, y_close), x + half, max(y_open, y_close) + 1, fill=color, outline=color)
        if scene.price_y is not None:
            c.create_line(8, scene.price_y, right, scene.price_y, fill=theme.PINK, dash=(4, 3))
            c.create_text(right + 6, scene.price_y - 10, anchor="w", fill=theme.PINK, font=theme.font(10, "bold"),
                          text=f"{last_price:.6g}")
        first = time.strftime("%d.%m %H:%M", time.localtime(shown[0].open_time / 1000))
        last = time.strftime("%d.%m %H:%M", time.localtime(shown[-1].open_time / 1000))
        self.info.set(
            f"{self.interval_var.get()} candles: showing {len(shown)} of {total}  ({first} - {last}).  "
            "Колесо = прокрутка истории, Ctrl + колесо = масштаб, Home / End = начало / конец."
        )


class SettingsDialog(tk.Toplevel):
    """Settings in cards: window 1 and window 2 on the left, general / notifications / Vataga on the right."""

    LEFT = ("Окно 1: всплеск объёма и NATR", "Окно 2: топ монет по числу сделок")

    def __init__(self, app: "App") -> None:
        super().__init__(app)
        self.app = app
        self.title("Настройки")
        self.configure(bg=theme.BG)
        self.resizable(False, False)
        self.transient(app)

        settings = load_settings()
        self.vars: dict[str, tk.StringVar] = {}
        self.types: dict[str, tuple] = {}
        self.labels: dict[str, str] = {}

        outer = tk.Frame(self, bg=theme.BG)
        outer.pack(fill="both", expand=True, padx=16, pady=14)
        left = tk.Frame(outer, bg=theme.BG)
        right = tk.Frame(outer, bg=theme.BG)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        right.grid(row=0, column=1, sticky="nsew")

        card = None
        row = 0
        for key, label, py_type, minimum in SETTINGS_FIELDS:
            if label is None:   # a new card
                column = left if key in self.LEFT else right
                accent = theme.ACCENT if key == self.LEFT[0] else (theme.PINK if key == self.LEFT[1] else theme.WARN)
                card = Card(column, accent=accent)
                card.pack(fill="x", pady=(0, 10))
                card.body.columnconfigure(0, weight=1)
                tk.Label(card.body, text=key, bg=theme.CARD, fg=theme.TEXT, font=theme.font(12, "bold")).grid(
                    row=0, column=0, columnspan=2, sticky="w", pady=(0, 4))
                row = 1
                continue
            var = tk.StringVar()
            value = getattr(settings, key)
            var.set(f"{value:g}" if isinstance(value, float) else str(value))
            self.vars[key], self.types[key], self.labels[key] = var, (py_type, minimum), label
            tk.Label(card.body, text=label, bg=theme.CARD, fg=theme.MUTED, font=theme.font(10), anchor="w",
                     justify="left", wraplength=250).grid(row=row, column=0, sticky="w", pady=3, padx=(0, 12))
            ttk.Entry(card.body, textvariable=var, width=8, justify="right").grid(row=row, column=1, sticky="e", pady=3)
            row += 1

        self.sound_var = tk.BooleanVar(value=settings.sound_enabled)
        self.popup_var = tk.BooleanVar(value=settings.popup_enabled)
        self.toast_var = tk.BooleanVar(value=settings.toast_enabled)
        self.autostart_var = tk.BooleanVar(value=settings.autostart_monitoring)
        self.sleep_var = tk.BooleanVar(value=settings.prevent_sleep)
        self.clear_log_var = tk.BooleanVar(value=settings.clear_alerts_log_on_exit)

        notes = Card(right, accent=theme.GOOD)
        notes.pack(fill="x", pady=(0, 10))
        tk.Label(notes.body, text="Уведомления (только окно 1) и приложение", bg=theme.CARD, fg=theme.TEXT,
                 font=theme.font(12, "bold")).pack(anchor="w", pady=(0, 4))
        for text, var in (
            ("Звуковой сигнал", self.sound_var),
            ("Всплывающее окно с кнопками (поверх всех окон)", self.popup_var),
            ("Уведомление macOS (баннер)", self.toast_var),
            ("Не давать Mac засыпать во время мониторинга", self.sleep_var),
            ("Запускать мониторинг при открытии приложения", self.autostart_var),
            ("Очищать журнал уведомлений при закрытии", self.clear_log_var),
        ):
            ttk.Checkbutton(notes.body, text=text, variable=var).pack(anchor="w", pady=1)

        vcard = Card(right, accent=theme.BAD)
        vcard.pack(fill="x", pady=(0, 10))
        tk.Label(vcard.body, text="Vataga.terminal", bg=theme.CARD, fg=theme.TEXT, font=theme.font(12, "bold")).pack(
            anchor="w", pady=(0, 4))
        vrow = tk.Frame(vcard.body, bg=theme.CARD)
        vrow.pack(fill="x")
        self.vtype_var = tk.StringVar(value=settings.vataga_type)
        self.vport_var = tk.StringVar(value=str(settings.vataga_port))
        tk.Label(vrow, text="Рынок", bg=theme.CARD, fg=theme.MUTED, font=theme.font(10)).pack(side="left")
        ttk.Combobox(vrow, textvariable=self.vtype_var, values=["F", "S"], width=3, state="readonly").pack(side="left", padx=6)
        tk.Label(vrow, text="Порт", bg=theme.CARD, fg=theme.MUTED, font=theme.font(10)).pack(side="left", padx=(8, 0))
        ttk.Entry(vrow, textvariable=self.vport_var, width=6, justify="right").pack(side="left", padx=6)
        PillButton(vrow, "Проверить Vataga", self.test_vataga, style="secondary", height=26, size=10, bg=theme.CARD).pack(side="right")
        tk.Label(vcard.body, text="F = фьючерсы, S = спот", bg=theme.CARD, fg=theme.MUTED, font=theme.font(9)).pack(anchor="w", pady=(4, 0))

        buttons = tk.Frame(right, bg=theme.BG)
        buttons.pack(fill="x", pady=(2, 0))
        PillButton(buttons, "Сохранить", self.save, style="primary").pack(side="right")
        PillButton(buttons, "Отмена", self.destroy, style="secondary").pack(side="right", padx=8)

    def read(self) -> Settings | None:
        values: dict = {}
        for key, var in self.vars.items():
            py_type, minimum = self.types[key]
            raw = var.get().strip().replace(",", ".")
            try:
                value = py_type(raw)
            except ValueError:
                messagebox.showerror(APP_NAME, f"«{self.labels[key]}» должно быть числом.", parent=self)
                return None
            if value < minimum:
                messagebox.showerror(APP_NAME, f"«{self.labels[key]}» не может быть меньше {minimum:g}.", parent=self)
                return None
            values[key] = value
        try:
            port = int(self.vport_var.get().strip())
            if not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            messagebox.showerror(APP_NAME, "Порт должен быть числом от 1 до 65535.", parent=self)
            return None
        return Settings(
            sound_enabled=self.sound_var.get(),
            popup_enabled=self.popup_var.get(),
            toast_enabled=self.toast_var.get(),
            autostart_monitoring=self.autostart_var.get(),
            prevent_sleep=self.sleep_var.get(),
            clear_alerts_log_on_exit=self.clear_log_var.get(),
            vataga_type=self.vtype_var.get() or "F",
            vataga_port=port,
            vataga_partner_id=load_settings().vataga_partner_id,
            **values,
        )

    def save(self) -> None:
        settings = self.read()
        if settings is None:
            return
        try:
            save_settings(settings)
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"Не удалось сохранить настройки: {exc}", parent=self)
            return
        self.app.add_log("Настройки сохранены")
        self.app.settings_saved()
        self.destroy()

    def test_vataga(self) -> None:
        settings = self.read()
        if settings is None:
            return
        ok, message = vataga.open_symbol("BTCUSDT", settings)
        if ok:
            messagebox.showinfo(APP_NAME, "Запрос отправлен. BTCUSDT должен открыться в окне, привязанном к «Screener».", parent=self)
        else:
            messagebox.showerror(APP_NAME, message, parent=self)




class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        theme.apply_theme(self)
        self.title(f"{APP_NAME} {__version__}")
        self.geometry("+60+30")   # the size follows the content, so there is no empty space
        self.charts: dict[str, ChartWindow] = {}

        self.api = BinanceApi()
        self.sleep_guard = SleepGuard()
        self.monitor: Monitor | None = None
        self.messages: queue.Queue = queue.Queue()
        self.last_settings = load_settings()

        self._build_widgets()
        self._fit_to_content()
        notifier.alert_listener = lambda symbol, title, message, direction=0: self.messages.put(
            ("popup", (symbol, title, message, direction))
        )

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        if sys.platform == "darwin":
            self.createcommand("::tk::mac::Quit", self._on_close)  # Cmd+Q
        self.after(200, self._drain_messages)
        if self.last_settings.autostart_monitoring:
            self.after(500, self.start_monitoring)

    # ------------------------------------------------------------------ UI

    def _build_widgets(self) -> None:
        root = tk.Frame(self, bg=theme.BG)
        root.pack(fill="both", expand=True, padx=16, pady=(12, 12))

        # header: title + status on the left, buttons on the right
        header = tk.Frame(root, bg=theme.BG)
        header.pack(fill="x")
        titles = tk.Frame(header, bg=theme.BG)
        line = tk.Frame(titles, bg=theme.BG)
        line.pack(anchor="w")
        tk.Label(line, text="Surge Monitor", bg=theme.BG, fg=theme.TEXT, font=theme.font(20, "bold")).pack(side="left")
        tk.Label(line, text=f"  v{__version__}", bg=theme.BG, fg=theme.MUTED,
                 font=theme.font(10)).pack(side="left", pady=(6, 0))
        status_row = tk.Frame(root, bg=theme.BG)
        status_row.pack(fill="x", pady=(6, 0))
        self.dot = tk.Canvas(status_row, width=12, height=12, bg=theme.BG, highlightthickness=0)
        self.dot.pack(side="left", padx=(0, 6), pady=(2, 0))
        self._dot_item = self.dot.create_oval(1, 1, 11, 11, fill=theme.MUTED, outline="")
        self.status_var = tk.StringVar(value="Остановлено")
        self.status_label = tk.Label(status_row, textvariable=self.status_var, bg=theme.BG, fg=theme.MUTED,
                                     font=theme.font(10), anchor="w", justify="left", wraplength=500)
        self.status_label.pack(side="left", fill="x")

        buttons = tk.Frame(header, bg=theme.BG)
        buttons.pack(side="right")
        self.start_button = PillButton(buttons, "Старт", self.start_monitoring, style="primary")
        self.start_button.pack(side="left")
        self.stop_button = PillButton(buttons, "Стоп", self.stop_monitoring, style="danger")
        self.stop_button.pack(side="left", padx=6)
        self.stop_button.config(state="disabled")
        self.check_button = PillButton(buttons, "Проверить", self.check_now, style="secondary")
        self.check_button.pack(side="left")
        self.check_button.config(state="disabled")
        PillButton(buttons, "Настройки", self.open_settings, style="secondary").pack(side="left", padx=(6, 0))
        titles.pack(side="left", fill="x", expand=True)

        # four statistic tiles
        tiles = tk.Frame(root, bg=theme.BG)
        tiles.pack(fill="x", pady=(8, 8))
        for i in range(4):
            tiles.columnconfigure(i, weight=1)
        self.tile_surge = Tile(tiles, "Всплески")
        self.tile_top = Tile(tiles, "Топ")
        self.tile_check = Tile(tiles, "Проверка")
        self.tile_state = Tile(tiles, "Статус")
        for i, tile in enumerate((self.tile_surge, self.tile_top, self.tile_check, self.tile_state)):
            tile.grid(row=0, column=i, sticky="we", padx=(0 if i == 0 else 5, 0 if i == 3 else 5))
        self.tile_surge.set("0")
        self.tile_top.set("0")
        self.tile_check.set("--:--:--", theme.MUTED)
        self.tile_state.set("Остановлен", theme.MUTED)
        self.status_var.trace_add("write", self._status_changed)

        # card 1: surge
        self.heading_var = tk.StringVar(value="")
        self.surge_card = Card(root, accent=theme.ACCENT, title="Всплеск объёма и NATR", subtitle_var=self.heading_var)
        self.surge_card.pack(fill="x")
        self.surge_list = DataTable(
            self.surge_card.body, SURGE_COLUMNS, self.open_symbol, self.copy_symbol, self.open_chart, visible_rows=3
        )
        self.surge_list.pack(fill="x")

        # card 2: top by trades
        self.top_heading_var = tk.StringVar(value="Ожидание первой проверки...")
        self.top_card = Card(root, accent=theme.PINK, title="Топ монет по числу сделок", subtitle_var=self.top_heading_var)
        self.top_card.pack(fill="x", pady=(10, 0))
        self.top_list = DataTable(
            self.top_card.body, TOP_COLUMNS, self.open_symbol, self.copy_symbol, self.open_chart, visible_rows=7
        )
        self.top_list.pack(fill="x")

        # footer: hint + log
        footer = tk.Frame(root, bg=theme.BG)
        footer.pack(fill="both", expand=True, pady=(8, 0))
        bar = tk.Frame(footer, bg=theme.BG)
        bar.pack(fill="x")
        PillButton(bar, "Тест", self.test_notification, style="ghost", height=24, size=10, pad_x=10).pack(side="right")
        PillButton(bar, "Журнал", self.open_alerts_log, style="ghost", height=24, size=10, pad_x=10).pack(side="right")
        PillButton(bar, "Закрыть окна", popups.close_all, style="ghost", height=24, size=10, pad_x=10).pack(side="right")
        tk.Label(bar, text="СОБЫТИЯ", bg=theme.BG, fg=theme.MUTED, font=theme.font(9, "bold")).pack(side="left")
        self.hint_var = tk.StringVar(value="Двойной клик по тикеру — открыть в Vataga")
        tk.Label(bar, textvariable=self.hint_var, bg=theme.BG, fg=theme.MUTED, font=theme.font(10)).pack(side="left", padx=12)
        log_frame = tk.Frame(footer, bg=theme.CARD_LO, highlightbackground=theme.BORDER, highlightthickness=1)
        log_frame.pack(fill="both", expand=True, pady=(4, 0))
        self.log_widget = tk.Text(
            log_frame, height=4, state="disabled", wrap="word", bg=theme.CARD_LO, fg=theme.MUTED, bd=0,
            highlightthickness=0, padx=8, pady=6, font=(theme.MONO, 10), insertbackground=theme.ACCENT,
            selectbackground=theme.BORDER,
        )
        self.log_widget.pack(fill="both", expand=True)

    def _fit_to_content(self) -> None:
        """Window width = width of the tables; the texts wrap to that width instead of making the window wider."""
        self.update_idletasks()
        width = max(self.surge_list.winfo_reqwidth(), self.top_list.winfo_reqwidth())
        self.surge_list.widen(width - self.surge_list.winfo_reqwidth())
        self.top_list.widen(width - self.top_list.winfo_reqwidth())
        for card in (self.surge_card, self.top_card):
            card.subtitle.config(wraplength=width)
        self.status_label.config(wraplength=width + 40)
        self.update_idletasks()
        self.minsize(self.winfo_reqwidth(), self.winfo_reqheight())

    def _status_changed(self, *_args) -> None:
        text = self.status_var.get()
        if text.startswith("Ошибка"):
            color, state = theme.BAD, "Ошибка"
        elif text.startswith("Остановлено"):
            color, state = theme.MUTED, "Остановлен"
        elif text.startswith("Запуск"):
            color, state = theme.WARN, "Запуск"
        else:
            color, state = theme.GOOD, "Работает"
        self.dot.itemconfigure(self._dot_item, fill=color)
        self.tile_state.set(state, color)

    # ------------------------------------------------------------- actions

    def open_settings(self) -> None:
        SettingsDialog(self)

    def settings_saved(self) -> None:
        self.last_settings = load_settings()
        if self.monitor is not None and self.monitor.is_alive():
            self.monitor.check_now()  # apply the new conditions right away

    def start_monitoring(self) -> None:
        if self.monitor is not None and self.monitor.is_alive():
            return
        self.monitor = Monitor(
            api=self.api,
            load_settings=load_settings,
            on_results=lambda surge, top, since, now: self.messages.put(("results", (surge, top, since, now))),
            on_alert=lambda row, settings: notifier.show_surge(
                row.symbol, row.volume_ratio, row.natr_ratio, row.natr, row.volume_window,
                settings.window_minutes, sound=settings.sound_enabled, oi_growth=row.oi_growth,
            ),
            log=lambda text: self.messages.put(("log", text)),
            set_status=lambda text: self.messages.put(("status", text)),
            warn=lambda title, text: notifier.show_warning(title, text, sound=load_settings().sound_enabled),
            state_path=alert_times_path(),
        )
        if load_settings().prevent_sleep:
            self.sleep_guard.start()
        self.monitor.start()
        self.start_button.config(state="disabled")
        self.stop_button.config(state="normal")
        self.check_button.config(state="normal")
        self.status_var.set("Запуск: первая проверка загружает свечи всех монет и занимает больше времени...")

    def stop_monitoring(self) -> None:
        if self.monitor is not None:
            self.monitor.stop()
        self.sleep_guard.stop()
        self.stop_button.config(state="disabled")
        self.check_button.config(state="disabled")

    def check_now(self) -> None:
        if self.monitor is not None and self.monitor.is_alive():
            self.monitor.check_now()
            self.status_var.set("Проверка...")

    def copy_symbol(self, symbol: str) -> None:
        """Put the ticker (e.g. INITUSDT) on the clipboard."""
        try:
            self.clipboard_clear()
            self.clipboard_append(symbol)
            self.update_idletasks()
            self.hint_var.set(f"{symbol} скопирован в буфер обмена")
        except tk.TclError as exc:
            self.hint_var.set(f"Не удалось скопировать {symbol}: {exc}")

    def open_chart(self, symbol: str) -> None:
        """Open (or raise) the mini chart of a coin."""
        window = self.charts.get(symbol)
        if window is not None and window.winfo_exists():
            window.deiconify()
            window.lift()
            window.focus_force()
            return
        self.charts[symbol] = ChartWindow(self, symbol)

    def open_symbol(self, symbol: str) -> None:
        """Open a coin in Vataga.terminal (called on double-click; the request runs in a thread)."""
        settings = load_settings()
        self.hint_var.set(f"Отправляю {symbol} в Vataga.terminal...")

        def work() -> None:
            ok, message = vataga.open_symbol(symbol, settings)
            self.messages.put(("hint", f"{symbol} открыт в Vataga.terminal" if ok else message))

        threading.Thread(target=work, daemon=True).start()

    def test_notification(self) -> None:
        try:
            notifier.show_test(sound=load_settings().sound_enabled)
        except Exception as exc:
            messagebox.showerror(APP_NAME, f"Не удалось показать уведомление: {exc}")

    def open_alerts_log(self) -> None:
        path = alerts_log_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch(exist_ok=True)
            open_file(path)
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"Не удалось открыть {path}: {exc}")

    # ---------------------------------------------------------------- misc

    def add_log(self, text: str) -> None:
        self.log_widget.config(state="normal")
        self.log_widget.insert("end", f"{time.strftime('%H:%M:%S')}  {text}\n")
        lines = int(self.log_widget.index("end-1c").split(".")[0])
        if lines > MAX_LOG_LINES:
            self.log_widget.delete("1.0", f"{lines - MAX_LOG_LINES + 1}.0")
        self.log_widget.see("end")
        self.log_widget.config(state="disabled")

    def _show_results(self, surge, top, since, now) -> None:
        s = load_settings()
        oi_text = f", ОИ >= +{s.surge_min_oi_growth_percent:g}%/{s.surge_oi_window_minutes} мин" if s.surge_min_oi_growth_percent > 0 else ""
        self.heading_var.set(
            f"Последние {s.window_minutes} мин против предыдущих {s.baseline_minutes} мин: объём 24ч > {s.surge_min_volume_million:g}M, "
            f"NATR >= {s.surge_min_natr:g}%, объём > x{s.surge_volume_ratio:g}, NATR > x{s.surge_natr_ratio:g}{oi_text}"
        )
        top_oi = f", ОИ >= +{s.top_min_oi_growth_percent:g}%/{s.surge_oi_window_minutes} мин" if s.top_min_oi_growth_percent > 0 else ""
        self.top_heading_var.set(
            f"Топ {s.top_count} по сделкам за {s.window_minutes} мин: объём 24ч > {s.top_min_volume_million:g}M, "
            f"сделок >= {s.top_min_trades}, NATR >= {s.top_min_natr:g}%{top_oi}"
        )
        self.surge_list.set_rows(
            [
                [
                    r.symbol,
                    (f"{r.volume_ratio:.1f}", theme.ACCENT),
                    (f"{r.natr_ratio:.1f}", theme.ACCENT),
                    f"{r.natr:.2f}",
                    signed_cell(r.oi_growth),
                    fmt_million(r.volume_24h),
                ]
                for r in surge
            ]
        )
        self.top_list.set_rows(
            [
                [r.symbol, f"{r.trades:,}", f"{r.natr:.2f}", signed_cell(r.oi_growth), fmt_million(r.volume_24h)]
                for r in top
            ]
        )
        self.surge_card.set_badge(f"{len(surge)} найдено", theme.ACCENT if surge else theme.BORDER)
        self.top_card.set_badge(f"{len(top)} монет", theme.PINK if top else theme.BORDER)
        self.tile_surge.set(str(len(surge)), theme.ACCENT if surge else theme.TEXT)
        self.tile_top.set(str(len(top)), theme.PINK if top else theme.TEXT)
        self.tile_check.set(time.strftime("%H:%M:%S", time.localtime(now)))

    def _drain_messages(self) -> None:
        """Move messages from the monitor thread into the UI. One bad message never stops the loop."""
        while True:
            try:
                kind, payload = self.messages.get_nowait()
            except queue.Empty:
                break
            try:
                if kind == "log":
                    self.add_log(payload)
                elif kind == "status":
                    self.status_var.set(payload)
                elif kind == "hint":
                    self.hint_var.set(payload)
                elif kind == "results":
                    self._show_results(*payload)
                elif kind == "popup":
                    popups.show_popup(self, *payload)
            except Exception as exc:
                try:
                    self.add_log(f"Ошибка интерфейса ({kind}): {exc}")
                except Exception:
                    pass

        if self.monitor is not None and not self.monitor.is_alive():
            self.monitor = None
            self.sleep_guard.stop()
            self.start_button.config(state="normal")
            self.stop_button.config(state="disabled")
            self.check_button.config(state="disabled")
        self.after(200, self._drain_messages)

    def _on_close(self) -> None:
        monitor = self.monitor
        if monitor is not None:
            monitor.stop()
            monitor.join(timeout=2.0)   # let it finish writing alerts.log before the file is emptied
        self.sleep_guard.stop()
        try:
            if load_settings().clear_alerts_log_on_exit:
                clear_alerts_log()
        except Exception:
            pass
        self.destroy()


def main() -> None:
    App().mainloop()
