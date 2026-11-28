# Binance Surge Monitor 1.1.0 for macOS

Same as the Windows version: one window, two lists (Binance USDT-M perpetuals, public endpoints only, no API keys).

1. **Volume + NATR surge** - volume and NATR of the last 15 min > 4x the previous 180 min. Filters: 24h volume > 15M USDT, NATR >= 0.7 %. New coins trigger sound + popup + macOS banner (cooldown 30 min per coin, saved on disk).
2. **Top 7 by number of trades** in the last 15 min (24h volume > 30M, trades >= 10000, NATR >= 0.7). No notifications.

Checked every 5 minutes ("Check now" forces a check). Volume/NATR settings are separate for each list (Settings button). Double-click a ticker -> opens it in Vataga.terminal.

## Build (GitHub Actions)
Upload the folder (with hidden `.github`) to a GitHub repo -> Actions -> "Build macOS app" -> download the artifact:
`BinanceSurgeMonitor-mac-apple-silicon` (M1/M2/M3/M4 only; Intel Macs are no longer built). Open the DMG, drag the app to Applications.
Or locally: `./build.sh`.

## First launch
The app is not notarized. Right-click -> Open, or:
`xattr -dr com.apple.quarantine /Applications/BinanceSurgeMonitor.app`

## Notifications
Banners are sent through `osascript`, so macOS may show them as "Script Editor": allow them in System Settings -> Notifications -> Script Editor. Popups with buttons ("Open in Vataga", "Open on Binance") always work, even if banners are muted.

## Vataga.terminal on Mac
Enable "Application integration" in Vataga settings and link the window to the "Screener" group (partner id `BinanceSurgeMonitor`, port 5005).

## Other
- "Keep the Mac awake while monitoring" uses `caffeinate`.
- Data: `~/Library/Application Support/BinanceSurgeMonitor/` (settings.json, alert_times.json, alerts.log).
- Traffic: REST only, candles loaded incrementally, symbol list refreshed every 10 min.
- Run from source: `pip install -r requirements.txt && python3 run.py`.
- Not built/tested on a real Mac by the author - report any issue.

## 1.2.0
Every row of both lists has a "Copy" cell: one click copies the ticker (e.g. INITUSDT) to the clipboard. Double-click on the ticker still opens it in Vataga.

## 1.3.0 (rebuilt from the Windows 1.3.0 version)
- **Chart** cell in every row (next to Copy): mini chart of the coin. **Mouse wheel / trackpad two-finger scroll = scroll through history**, Ctrl + wheel = zoom, Home / End = oldest / newest, arrows also scroll. 1000 candles are loaded once, the newest are refreshed every 10 seconds; intervals 1m ... 1d.
- `alerts.log` is emptied when the app is closed (Settings > "Empty the alerts log when the app is closed", on by default).
- Compact window (660x540).

## 1.4.0 (macOS, Apple Silicon only)
New condition for list 1: **open interest growth over the last hour** (Settings: "Open interest growth, at least (%, 0 = off)", default 2%, and the period in minutes, default 60).
- Public endpoint `/futures/data/openInterestHist` (5-minute points, no API key). Growth is measured in contracts, so a price move alone does not count.
- To save requests it is loaded only for coins that already pass the volume / NATR conditions. If the data of a coin cannot be loaded, the coin is skipped in that check (it is logged).
- The list has a new "OI %" column; the notification and alerts.log show the growth. Set the value to 0 to switch the condition off.
- The Windows version is unchanged (1.3.0).

## 1.5.0 (macOS, Apple Silicon only)
- The open interest condition now works for **both lists**. List 2 has its own threshold ("Open interest growth, at least (%, 0 = off)", default 2%); the period (default 60 minutes) is one setting for both lists.
- List 2 has a new "OI %" column and no "#" column. To save requests, open interest is loaded for at most 60 coins of list 2 (those with the most trades) per check.
- Window layout: list 1 shows 3 rows, list 2 shows 7 rows (both scroll).

## 1.6.0 (macOS, Apple Silicon only): новый интерфейс на русском
- Тёмный интерфейс в стиле дашборда: шапка со статусом и кнопками-«таблетками», четыре плашки статистики (всплески, топ по сделкам, время проверки, состояние мониторинга), две карточки со списками, журнал событий внизу.
- В каждой строке кнопки «График» и «Копир.», двойной клик по тикеру открывает монету в Vataga.terminal. Значения ОИ % и изменения цены окрашены (зелёный рост, красный падение).
- Окно настроек разбито на карточки; график и всплывающие окна оформлены в том же стиле.
- Весь текст интерфейса, уведомлений, журнала и сообщений об ошибках переведён на русский. Код и комментарии остались на английском.
- Логика мониторинга не менялась (отдельный файл `binance_surge/theme.py` содержит оформление).

## 1.6.1
- List 1: the "Change %" and "Since" columns are removed.
- The window is as wide as the tables (no empty space in the middle of the lists); the long status line is under the buttons.
- The four statistic tiles are half as high (value and caption in one line).
