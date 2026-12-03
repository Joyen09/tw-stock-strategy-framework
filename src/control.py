"""執行期設定 + Telegram 雙向控制。

讓你用 Telegram 傳指令動態調整參數（預算、最大檔數、暫停），不必改程式或重設排程。
- runtime.json 存可動態覆寫的設定（已被 .gitignore 忽略）。
- scan 每次執行會讀 runtime.json，覆寫對應參數。
- `python main.py listen` 持續監聽 Telegram 指令並更新 runtime.json（只接受你的 chat_id）。

支援指令：
  /budget 60000   單檔預算改成 60000
  /maxpos 5       最多持有檔數改成 5
  /pause          暫停買進（仍會執行賣出/出場）
  /resume         恢復買進
  /status         查目前設定
"""
from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request
from typing import Optional, Tuple

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNTIME_FILE = os.path.join(_ROOT, "runtime.json")

DEFAULTS = {"budget": None, "max_positions": None, "paused": False}

# 單一持股佔帳戶市值的兩段門檻。這些帳戶只持有 2~3 檔，三成本來就是正常配置，
# 所以低門檻只在該筆後面標個佔比（純資訊），高門檻才另外拉一行示警。
# 小帳戶買高價股特別容易踩到：預算 1 萬買 7 千多的股票只買得起 1 股，
# 之後它一漲，整個帳戶的績效就等於那一股的績效。
CONCENTRATION_NOTE = 0.30   # 標佔比
CONCENTRATION_WARN = 0.50   # 一檔就超過帳戶一半 → 出警告


def load_runtime() -> dict:
    """讀取執行期設定；檔案不存在或壞掉時回預設。"""
    try:
        with open(RUNTIME_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return {**DEFAULTS, **data}
    except Exception:
        return dict(DEFAULTS)


def save_runtime(cfg: dict) -> None:
    keep = {k: cfg.get(k) for k in DEFAULTS}
    with open(RUNTIME_FILE, "w", encoding="utf-8") as f:
        json.dump(keep, f, ensure_ascii=False, indent=2)


def apply_command(text: str, cfg: dict) -> Tuple[str, dict]:
    """解析一行指令，回傳 (要回覆的訊息, 更新後的設定)。純函式，方便測試。"""
    cfg = {**DEFAULTS, **cfg}
    parts = (text or "").strip().split()
    if not parts:
        return "", cfg
    cmd = parts[0].lower().lstrip("/")
    arg = parts[1] if len(parts) > 1 else None

    if cmd == "budget":
        try:
            v = int(float(arg))
            if v <= 0:
                raise ValueError
            cfg["budget"] = v
            return f"✅ 單檔預算改為 {v:,}", cfg
        except (TypeError, ValueError):
            return "用法：/budget 60000（單檔最大投入金額）", cfg
    if cmd in ("maxpos", "maxpositions"):
        try:
            v = int(arg)
            if v <= 0:
                raise ValueError
            cfg["max_positions"] = v
            return f"✅ 最多持有檔數改為 {v}", cfg
        except (TypeError, ValueError):
            return "用法：/maxpos 5（最多同時持有幾檔）", cfg
    if cmd == "pause":
        cfg["paused"] = True
        return "⏸ 已暫停買進（仍會執行賣出/出場）", cfg
    if cmd == "resume":
        cfg["paused"] = False
        return "▶️ 已恢復買進", cfg
    if cmd == "status":
        b = f"{cfg['budget']:,}" if cfg.get("budget") else "(用指令預設)"
        m = cfg["max_positions"] if cfg.get("max_positions") else "(用指令預設)"
        p = "暫停中" if cfg.get("paused") else "運作中"
        return f"📊 目前設定\n單檔預算：{b}\n最多檔數：{m}\n狀態：{p}", cfg
    if cmd in ("help", "start"):
        return ("可用指令：\n/budget 60000\n/maxpos 5\n/pause\n/resume\n/status\n"
                "/holdings（看持倉，成本計）\n/report（看績效，市值計含報酬率）\n"
                "/trades（看已實現損益與交易成本）\n"
                "/sell 2330 或 /sell all（手動賣）", cfg)
    return "", cfg  # 不認得的訊息不回（避免洗版）


# --- 需要券商連線的指令 (/holdings, /sell)；apply_command 只處理設定類 ---
def is_broker_command(text: str) -> bool:
    parts = (text or "").strip().lstrip("/").split()
    return bool(parts) and parts[0].lower() in (
        "holdings", "positions", "sell", "report", "pnl", "trades", "log")


def handle_broker_command(text: str, broker) -> str:
    parts = (text or "").strip().split()
    cmd = parts[0].lower().lstrip("/")
    arg = parts[1] if len(parts) > 1 else None
    if broker is None:
        return "此指令需要 Shioaji 連線；等你 API 金鑰設定好、模擬盤接上後就能用。"

    # 本地持久化模擬盤：重讀磁碟，讓 /holdings /sell 反映排程 scan 這段時間寫入的最新狀態。
    if hasattr(broker, "reload"):
        broker.reload()

    # 多帳戶模擬盤 (雙策略各自記帳)：合併顯示、賣出自動路由到持有的帳戶。
    if hasattr(broker, "brokers"):
        return _handle_multi_paper(cmd, arg, broker)

    # PaperBroker 系需帶價格才能撮合 (賣出用持倉均價成交)；Shioaji 用 None=市價。
    is_paper = hasattr(broker, "account")

    if cmd in ("holdings", "positions"):
        ps = [p for p in broker.positions() if p.shares > 0]
        if not ps:
            return "📭 目前無持倉"
        lines = ["📦 目前持倉："]
        for p in ps:
            lines.append(f"　{p.symbol} {p.shares} 股 @ {p.avg_price:.1f}")
        try:
            lines.append(f"現金 {broker.cash():,.0f}")
        except Exception:
            pass
        return "\n".join(lines)

    if cmd == "sell":
        if not arg:
            return "用法：/sell 2330（賣某檔）或 /sell all（全部賣出）"
        from src.broker.base import Order, OrderSide

        ps = [p for p in broker.positions() if p.shares > 0]
        targets = ps if arg.lower() == "all" else [p for p in ps if p.symbol == arg]
        if not targets:
            return f"找不到 {arg} 的持倉"
        done = []
        for p in targets:
            price = p.avg_price if is_paper else None  # 模擬盤用均價撮合；實單/Shioaji 用市價
            broker.place_order(Order(p.symbol, OrderSide.SELL, p.shares, price, "Telegram 手動賣出"))
            done.append(f"{p.symbol} {p.shares} 股")
        return "🔴 已送出賣單：\n　" + "\n　".join(done)

    return ""


def _handle_multi_paper(cmd: str, arg, broker) -> str:
    """多帳戶模擬盤的 /holdings /sell：合起來一則訊息看總帳。"""
    if cmd in ("holdings", "positions"):
        sections = broker.holdings_by_account()
        any_pos = any(ps for _, ps, _, _ in sections)
        lines = ["📦 目前持倉（各策略帳戶合計）：" if any_pos else "📭 目前無持倉"]
        for label, ps, cash, exists in sections:
            if not exists and not ps:
                continue  # 還沒開始跑的帳戶不顯示，避免誤導
            lines.append(f"【{label}】")
            for p in ps:
                lines.append(f"　{p.symbol} {p.shares} 股 @ {p.avg_price:.1f}"
                             f"（{p.shares * p.avg_price:,.0f} 元）")
            if not ps:
                lines.append("　(無持倉)")
            lines.append(f"　現金 {cash:,.0f}")
        lines.append(f"💰 總資產（成本計）：{broker.total_equity():,.0f}")
        return "\n".join(lines)

    if cmd == "sell":
        if not arg:
            return "用法：/sell 2330（賣某檔，自動找持有的帳戶）或 /sell all（全部帳戶出清）"
        done = broker.sell(arg)
        if not done:
            return f"找不到 {arg} 的持倉"
        return "🔴 已送出賣單：\n　" + "\n　".join(
            f"[{label}] {sym} {shares} 股" for label, sym, shares in done)

    if cmd in ("report", "pnl"):
        return _format_report(broker.report(_latest_price_fn()))

    if cmd in ("trades", "log"):
        return _format_trades(broker.realized_summary())

    return ""


def _format_trades(rows) -> str:
    """把 realized_summary() 排成訊息：把「已實現虧損」與「交易成本」攤開來看。"""
    if not rows:
        return "📭 尚無已建檔的模擬帳戶。"
    lines = ["🧾 已實現損益（帳戶開始跑之後的所有平倉）："]
    tot_real = tot_fee = 0.0
    any_trade = False
    for r in rows:
        tot_real += r["realized"]
        tot_fee += r["fees_est"]
        closed = r["wins"] + r["losses"]
        if r["n_buy"] or r["n_sell"]:
            any_trade = True
        sign = "🟢" if r["realized"] >= 0 else "🔴"
        lines.append(f"【{r['label']}】{sign} 已實現 {r['realized']:+,.0f}"
                     f"（{closed} 筆平倉：{r['wins']} 賺 / {r['losses']} 賠）")
        lines.append(f"　買 {r['n_buy']} 次、賣 {r['n_sell']} 次｜手續費+稅約 {r['fees_est']:,.0f}")
        for t in r["recent"]:
            pnl = f"　損益 {t['realized']:+,.0f}" if "realized" in t else ""
            lines.append(f"　{t['date']} {t['side']} {t['symbol']} {t['shares']}股"
                         f" @ {t['price']:.1f}{pnl}")
    lines.append("━━━━━━━━━━")
    lines.append(f"合計已實現 {tot_real:+,.0f}｜交易成本約 {tot_fee:,.0f}")
    if not any_trade:
        lines.append("⚠️ 目前沒有任何成交紀錄——成交記帳是這次才加的，")
        lines.append("　 在此之前的買賣沒被記下來，只有從現在開始的交易才查得到。")
    return "\n".join(lines)


def _latest_price_fn():
    """回傳 price_fn(symbol)->最新收盤價 或 None。用磁碟快取的 FinMind，
    同日重查 0 請求；抓不到（無 token/停牌）回 None，report 會退回用成本價（不灌水）。"""
    try:
        from src.data.finmind import FinMindProvider
        from src.data.cache import DiskCachingProvider
    except Exception:
        return lambda sym: None
    try:
        provider = DiskCachingProvider(FinMindProvider())
    except Exception:
        return lambda sym: None
    # 用「今天」當 end；start 取近兩週足夠抓到最後一個交易日收盤
    end = _today_str()
    start = _days_ago_str(14)

    def _price(sym: str):
        try:
            df = provider.history(sym, start, end)
            if df is None or df.empty:
                return None
            return float(df["close"].iloc[-1])
        except Exception:
            return None

    return _price


def _today_str() -> str:
    import datetime as _dt
    return _dt.date.today().isoformat()


def _days_ago_str(n: int) -> str:
    import datetime as _dt
    return (_dt.date.today() - _dt.timedelta(days=n)).isoformat()


def _taiex_return_since(start_date: str):
    """大盤 (TAIEX) 從 start_date 到今天的報酬率；抓不到回 None。
    用磁碟快取的 FinMind benchmark（含 15s timeout / 逾時回 None），同日重查 0 請求。"""
    if not start_date:
        return None
    try:
        from src.data.finmind import FinMindProvider
        from src.data.cache import DiskCachingProvider
        provider = DiskCachingProvider(FinMindProvider())
        s = provider.benchmark(start_date, _today_str())
        if s is None or len(s) < 2:
            return None
        first, last = float(s.iloc[0]), float(s.iloc[-1])
        return (last / first - 1) if first > 0 else None
    except Exception:
        return None


def _taiex_returns_by_start(starts) -> dict:
    """各帳戶「自己的起算日」到今天的大盤報酬 → {start_date: 報酬率}。

    為什麼要分開算：三個帳戶啟用日不同 (例如 mid100 晚兩週才開)，
    若全部拿最早那天當基準，晚開的帳戶會被拿去比一段它根本沒參與的行情。
    只打一次 API 抓最早起算日至今，其餘用切片，額外成本 0。
    """
    starts = [s for s in starts if s]
    if not starts:
        return {}
    try:
        import pandas as pd

        from src.data.finmind import FinMindProvider
        from src.data.cache import DiskCachingProvider
        provider = DiskCachingProvider(FinMindProvider())
        s = provider.benchmark(min(starts), _today_str())
        if s is None or len(s) < 2:
            return {}
        last = float(s.iloc[-1])
        out = {}
        for sd in set(starts):
            sub = s[s.index >= pd.Timestamp(sd)]  # 起算日之後的第一個交易日
            if len(sub) < 2:
                continue
            first = float(sub.iloc[0])
            if first > 0:
                out[sd] = last / first - 1
        return out
    except Exception:
        return {}


def _format_report(rows) -> str:
    """把 MultiPaperBroker.report() 的結果排成一則績效訊息。"""
    if not rows:
        return "📭 尚無已建檔的模擬帳戶，還沒有績效可看。"
    lines = ["📊 模擬盤績效（市值計，最新收盤價）："]
    tot_init = tot_mtm = tot_unreal = 0.0
    any_estimated = False
    concentrated = []
    # 各帳戶用「自己的起算日」對照大盤：晚開的帳戶不該被拿去比它沒參與的行情。
    benches = _taiex_returns_by_start([r.get("start_date") for r in rows])
    for r in rows:
        tot_init += r["initial"]
        tot_mtm += r["mtm"]
        tot_unreal += r["unreal"]
        sign = "🟢" if r["ret"] >= 0 else "🔴"
        lines.append(f"【{r['label']}】{sign} 報酬 {r['ret']:+.2%}"
                     f"（市值 {r['mtm']:,.0f} / 初始 {r['initial']:,.0f}）")
        b = benches.get(r.get("start_date"))
        if b is not None:
            d = r["ret"] - b
            lines.append(f"　📈 同期大盤 {b:+.2%}｜{'🟢 領先' if d >= 0 else '🔴 落後'} {d:+.2%}"
                         f"（{r['start_date']} 起算）")
        for d in r["positions"]:
            mark = "" if d["priced"] else "⚠成本價"
            # 單一持股佔比過高＝績效被一檔綁架，賺是運氣、賠是重傷。
            w = (d["shares"] * d["last"] / r["mtm"]) if r["mtm"] > 0 else 0.0
            if w >= CONCENTRATION_NOTE:
                mark += f" 佔{w:.0%}"
            if w >= CONCENTRATION_WARN:
                concentrated.append((r["label"], d["symbol"], w))
            lines.append(f"　{d['symbol']} {d['shares']}股：{d['pnl']:+,.0f} 元 "
                         f"(現 {d['last']:.1f} / 成本 {d['avg']:.1f}){mark}")
            if not d["priced"]:
                any_estimated = True
        if not r["positions"]:
            lines.append("　(無持倉，全現金)")
        # 已實現 = 市值 − 初始 − 未實現（含已付手續費與證交稅）。
        # 分開看才知道虧的是「已經砍掉的」還是「帳面上的」——兩者意義完全不同。
        realized = r["mtm"] - r["initial"] - r["unreal"]
        lines.append(f"　現金 {r['cash']:,.0f}｜未實現 {r['unreal']:+,.0f}"
                     f"｜已實現 {realized:+,.0f}")
    tot_ret = (tot_mtm / tot_init - 1) if tot_init > 0 else 0.0
    tot_pnl = tot_mtm - tot_init
    tot_realized = tot_pnl - tot_unreal
    tsign = "🟢" if tot_ret >= 0 else "🔴"
    lines.append(f"━━━━━━━━━━")
    lines.append(f"💰 {len(rows)} 帳戶合計 {tsign} {tot_ret:+.2%}"
                 f"（市值 {tot_mtm:,.0f} / 初始 {tot_init:,.0f}｜損益 {tot_pnl:+,.0f}）")
    lines.append(f"　已實現 {tot_realized:+,.0f}｜未實現 {tot_unreal:+,.0f}")
    # 合計的大盤對照用最早起算日（涵蓋整個空跑期間）。
    starts = [r["start_date"] for r in rows if r.get("start_date")]
    if starts:
        bench = benches.get(min(starts))
        if bench is not None:
            diff = tot_ret - bench
            vs = "🟢 領先大盤" if diff >= 0 else "🔴 落後大盤"
            lines.append(f"📈 同期大盤 (TAIEX) {bench:+.2%}｜{vs} {diff:+.2%}")
            cash = sum(r["cash"] for r in rows)
            if tot_mtm > 0:
                pos_ratio = 1 - cash / tot_mtm
                lines.append(f"　（持股水位 {pos_ratio:.0%}、現金 {cash:,.0f}）")
                # 把「領先大盤」拆成兩塊：有多少只是因為錢沒進場，有多少才是選股。
                # 2026-12 實例：合計 -4.45% vs 大盤 -11.94%，帳面領先 +7.49% 很漂亮，
                # 但持股水位只有 32%——光是「沒滿倉」就該有 32%×(-11.94%)=-3.82%，
                # 選股實際貢獻是 -0.63%（負的）。只寫「有一部分來自沒滿倉」不夠，
                # 不把數字算出來，看報告的人還是會把配置的功勞記到選股頭上。
                expected = pos_ratio * bench
                selection = tot_ret - expected
                ssign = "🟢" if selection >= 0 else "🔴"
                lines.append(f"　拆解：持股水位 {pos_ratio:.0%} × 大盤 {bench:+.2%}"
                             f" = {expected:+.2%}（光是沒滿倉就該有的）")
                lines.append(f"　　→ {ssign} 選股實際貢獻 {selection:+.2%}"
                             f"（= 總報酬 {tot_ret:+.2%} 減掉上面那塊）")
                lines.append("　　※ 水位取「現在」這一刻，期間內會變動，所以是估算不是精算")
    # 單一持股綁架整個帳戶時要講白：這種領先大盤是集中押注的結果，不是穩定實力。
    for label, sym, w in concentrated:
        lines.append(f"⚠️ 【{label}】{sym} 佔該帳戶 {w:.0%}——績效被單一持股主導，"
                     f"它漲是運氣、跌會重傷")
    if any_estimated:
        lines.append("⚠標記者抓不到最新價，暫用成本價（顯示 0 損益）")
    lines.append("ℹ️ 樣本期間短，數字仍多為市場波動、參考即可；重點看長期與回撤。")
    return "\n".join(lines)


def _try_broker(simulation: bool = True, paper: bool = False, paper_path=None):
    if paper:
        # 本地持久化模擬盤。paper_path 可以是：
        #   單一路徑字串（單帳戶，維持舊行為）
        #   [(標籤, 路徑), ...] 多帳戶 → 用 MultiPaperBroker 合併檢視/賣出
        if isinstance(paper_path, (list, tuple)):
            from src.broker.multi_paper import MultiPaperBroker
            return MultiPaperBroker(list(paper_path))
        from src.broker.persistent_paper import PersistentPaperBroker
        return PersistentPaperBroker(path=paper_path)
    try:
        from src.broker.shioaji_broker import ShioajiBroker
        return ShioajiBroker(simulation=simulation)
    except Exception as e:
        print(f"[listen] 未連 Shioaji（{e}）；/holdings /sell 暫不可用，設定類指令仍正常")
        return None


# --- Telegram 長輪詢監聽 ---
API = "https://api.telegram.org"


def _get_updates(token: str, offset: Optional[int], timeout: int = 30):
    q = {"timeout": timeout}
    if offset is not None:
        q["offset"] = offset
    url = f"{API}/bot{token}/getUpdates?" + urllib.parse.urlencode(q)
    with urllib.request.urlopen(url, timeout=timeout + 10) as r:
        return json.loads(r.read().decode()).get("result", [])


def poll_loop(simulation: bool = True, paper: bool = False, paper_path=None):
    # paper_path：單一路徑字串，或 [(標籤, 路徑), ...] 多帳戶 (見 _try_broker)
    """持續監聽 Telegram 指令（阻塞），只處理設定好的 chat_id。給 `main.py listen` 用。"""
    from src.notify import TelegramNotifier

    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("未設定 TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID，無法監聽。")
        return
    notifier = TelegramNotifier()
    # 沒有 API 也能跑，只是 /holdings /sell 暫不可用；paper=True 則對本地持久化模擬盤帳戶
    broker = _try_broker(simulation, paper=paper, paper_path=paper_path)
    notifier.send("🤖 控制器已上線。傳 /help 看指令、/status 查設定。")
    print("監聽中... (Ctrl+C 結束)")

    offset = None
    while True:
        try:
            updates = _get_updates(token, offset)
        except Exception as e:
            print(f"[listen] 取訊息失敗，5 秒後重試：{e}")
            time.sleep(5)
            continue
        for u in updates:
            offset = u["update_id"] + 1
            msg = u.get("message") or {}
            if str(msg.get("chat", {}).get("id")) != str(chat_id):
                continue  # 安全：只聽自己的 chat_id
            text = msg.get("text", "")
            if is_broker_command(text):
                reply = handle_broker_command(text, broker)
            else:
                reply, cfg = apply_command(text, load_runtime())
                if reply:
                    save_runtime(cfg)
            if reply:
                notifier.send(reply)
                print(f"[listen] 指令「{text}」→ {reply.splitlines()[0]}")
