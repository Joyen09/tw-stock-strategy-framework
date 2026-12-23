"""實單/模擬盤執行器：抓最新資料 -> 跑策略 -> 透過 Broker 下單。

設計成「跑一次 = 掃一輪標的」，由外部排程器 (cron / APScheduler) 在盤中或收盤後觸發，
而不是在程式內 while True，方便控制與除錯。

安全預設：dry_run=True 只印出「會下什麼單」但不真的送出，確認無誤再關閉。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional

import pandas as pd

from ..broker.base import Broker, Order, OrderSide
from ..data.adjust import adjust_ohlcv
from ..data.base import DataProvider
from ..models import Action, Position
from ..strategies.base import Strategy, StrategyContext

LOT = 1000


@dataclass
class TradePlan:
    symbol: str
    action: str
    shares: int
    price: float
    reason: str
    sent: bool = False


class LiveTrader:
    def __init__(
        self,
        provider: DataProvider,
        broker: Broker,
        strategy: Strategy,
        position_budget: float = 200_000.0,
        dry_run: bool = True,
        lookback_days: int = 400,
        quote_fn=None,
        notifier=None,
        allow_odd_lot: bool = True,
        regime_filter: bool = False,
        regime_ma: int = 200,
        max_positions: int = 0,
        paused: bool = False,
        max_order_value: Optional[float] = None,
        cooldown_days: int = 5,
    ):
        self.provider = provider
        self.broker = broker
        self.strategy = strategy
        self.position_budget = position_budget
        self.dry_run = dry_run
        # 保險絲：單筆買單金額 (股數×價) 上限。正常路徑下 shares*price <= position_budget，
        # 所以任何超過 position_budget*1.5 的買單都代表 sizing/報價/資料異常，直接拒單。
        # None = 自動 (position_budget*1.5)；<=0 = 關閉保險絲。
        self.max_order_value = position_budget * 1.5 if max_order_value is None else max_order_value
        self.lookback_days = lookback_days
        self.allow_odd_lot = allow_odd_lot
        # 最多同時持有幾檔 (只買訊號最強的前 N 檔)；0=不限制。
        self.max_positions = max_positions
        # 暫停：只出場、不買進 (由 Telegram /pause 控制)。
        self.paused = paused
        # 大盤風向濾網：與回測一致，加權指數跌破年線時禁止做多。
        self.regime_filter = regime_filter
        self.regime_ma = regime_ma
        # 賣出後 N 個交易日內不重買 (防洗盤)。回測 Backtester 預設就是 5，
        # 實盤這邊過去漏掉了——等於實盤跑的不是回測驗證過的那套系統。0=關閉。
        self.cooldown_days = cooldown_days
        # quote_fn(symbol) -> 即時價 (盤中用)，把今天這根 K 換成現價，讓突破/停損即時生效。
        self.quote_fn = quote_fn
        self.notifier = notifier
        # 本輪被拒絕/未成交的單 (每次 scan 重置)。沒有這個，資金不足的買單會靜默失敗：
        # 訂單沒成交就不進 plans，心跳只會說「無交易訊號」，跟「策略真的沒看上任何股票」
        # 長得一模一樣。2026-09 lynch-mid100 就是這樣卡了很久沒人發現。
        self.rejected: List[str] = []

    def _in_cooldown(self, symbol: str, df: pd.DataFrame) -> bool:
        """這檔最近賣出後還沒過冷卻期？用帳戶的成交紀錄判斷 (跨排程執行有效)。

        交易日數以價格資料的索引計算，與回測「第幾根 K」的語意一致。
        券商沒有成交紀錄 (例如 Shioaji) 時不阻擋，只是失去這層保護。
        """
        if self.cooldown_days <= 0:
            return False
        trades = getattr(self.broker, "trades", None)
        if not trades:
            return False
        last_sell = None
        for t in trades:
            if t.get("symbol") == symbol and t.get("side") == "SELL":
                last_sell = t.get("date")  # 紀錄按時間追加，最後一筆即最近一次
        if not last_sell:
            return False
        try:
            bars_after = (df.index > pd.Timestamp(last_sell)).sum()
        except Exception:
            return False
        return bool(bars_after < self.cooldown_days)

    def _apply_realtime(self, df: pd.DataFrame, symbol: str, end: str) -> pd.DataFrame:
        """盤中用即時報價更新/補上「今天」這根 K，使日線策略能即時反應。"""
        if self.quote_fn is None:
            return df
        try:
            live = self.quote_fn(symbol)
        except Exception as e:  # 取價失敗就用原始日 K，不中斷
            print(f"[realtime] {symbol} 取即時價失敗: {e}")
            return df
        if not live or live <= 0:
            return df
        today = pd.Timestamp(end).normalize()
        df = df.copy()
        if df.index[-1].normalize() == today:
            df.iloc[-1, df.columns.get_loc("close")] = live
            df.iloc[-1, df.columns.get_loc("high")] = max(df["high"].iloc[-1], live)
            df.iloc[-1, df.columns.get_loc("low")] = min(df["low"].iloc[-1], live)
        else:
            row = df.iloc[-1].copy()
            row["open"] = row["high"] = row["low"] = row["close"] = live
            row["volume"] = 0
            df = pd.concat([df, row.to_frame().T])
            df.index = list(df.index[:-1]) + [today]
        return df

    def _current_position(self, symbol: str) -> Optional[Position]:
        for p in self.broker.positions():
            if p.symbol == symbol and p.shares > 0:
                return p
        return None

    def scan(self, symbols: List[str], end: str) -> List[TradePlan]:
        """掃描標的，回傳本輪要執行的交易計畫 (並視 dry_run 決定是否真的送單)。"""
        self.rejected = []  # 每輪重算，不累積上一輪的
        start = (pd.Timestamp(end) - pd.Timedelta(days=self.lookback_days * 2)).strftime("%Y-%m-%d")
        bench = self.provider.benchmark(start, end)
        plans: List[TradePlan] = []

        # 大盤風向：加權指數是否在年線之上 (空頭則本輪禁止做多)。
        bull_market = True
        if self.regime_filter and bench is not None and len(bench) >= self.regime_ma:
            bull_market = float(bench.iloc[-1]) >= float(bench.rolling(self.regime_ma).mean().iloc[-1])

        # 第一輪：評估所有股票，分出「賣出」與「買進候選 (含訊號強度)」
        sells: List[TradePlan] = []
        buy_cands: List[tuple] = []  # (strength, plan)
        for sym in symbols:
            df = self.provider.history(sym, start, end)
            if df.empty:
                continue
            # 分割/配股還原（最新價不變）：否則股數雖已調整，均線與近期低點仍是舊價位，會誤觸出場
            df = adjust_ohlcv(self._apply_realtime(df, sym, end))
            price = float(df["close"].iloc[-1])
            pos = self._current_position(sym)
            b = bench.reindex(df.index).ffill() if bench is not None else None
            # 籌碼類策略才抓法人買賣超；實盤用「已公布的全部資料」(法人盤後公布，天然無前視)。
            chips = None
            if getattr(self.strategy, "requires_chips", False):
                chips = self.provider.institutional(sym, start, end)
            ctx = StrategyContext(
                symbol=sym,
                prices=df,
                fundamentals=self.provider.fundamentals(sym),
                benchmark=b,
                position=pos,
                chips=chips,
            )
            sig = self.strategy.evaluate(ctx)
            if not sig.is_actionable:
                continue

            if sig.action == Action.BUY and pos is None:
                if not bull_market:  # 大盤空頭，禁止做多 (與回測一致)
                    continue
                if self._in_cooldown(sym, df):  # 剛停損出場，冷卻期內不追回 (與回測一致)
                    continue
                budget = self.position_budget * sig.strength
                shares = int(budget // price) if self.allow_odd_lot else int(budget // (price * LOT)) * LOT
                if shares <= 0:
                    continue
                buy_cands.append((sig.strength, TradePlan(sym, "BUY", shares, price, sig.reason)))
            elif sig.action == Action.SELL and pos is not None:
                sells.append(TradePlan(sym, "SELL", pos.shares, price, sig.reason))

        # 先執行賣出 (出場不設上限)，釋出資金與部位額度
        plans: List[TradePlan] = []
        for plan in sells:
            if self._execute(plan):  # 只記錄真的成交的
                plans.append(plan)

        # 買進：只挑訊號最強的，且不超過最大持倉檔數 (避免資金被撒太散)
        buy_cands.sort(key=lambda x: x[0], reverse=True)
        held = len([p for p in self.broker.positions() if p.shares > 0])
        if self.paused:  # 暫停中：只出場、不買進
            buy_cands = []
        slots = (self.max_positions - held) if self.max_positions else len(buy_cands)
        for _, plan in buy_cands[: max(0, slots)]:
            if self._execute(plan):  # 資金不足會回 False，不誤報
                plans.append(plan)

        self.last_notify_ok = self._notify(plans, end)
        return plans

    def _reject(self, plan: TradePlan, reason: str) -> None:
        """記下並印出「這筆單沒送出去/沒成交」，讓失敗看得見。

        被拒的單不會進 plans，所以不記下來的話它在通知裡完全不存在——
        使用者只會看到「無交易訊號」，誤以為策略沒看上任何股票。
        """
        notional = plan.shares * plan.price
        detail = (f"{plan.action} {plan.symbol} {plan.shares} 股 @ {plan.price:,.2f}"
                  f"（{notional:,.0f} 元）：{reason}")
        self.rejected.append(detail)
        print(f"[order] ⚠️ 未成交 {detail}")

    def _execute(self, plan: TradePlan) -> bool:
        """執行下單；回傳是否真的成交 (dry-run 視為假設成立)。"""
        # 保險絲：買單金額異常放大時拒單 (賣出是出清持倉、金額本來就可能大，不設限)。
        if plan.action == "BUY" and self.max_order_value > 0:
            notional = plan.shares * plan.price
            if notional > self.max_order_value:
                plan.sent = False
                self._reject(plan, f"超過單筆金額上限 {self.max_order_value:,.0f}（保險絲）")
                return False
        if self.dry_run:
            return True
        side = OrderSide.BUY if plan.action == "BUY" else OrderSide.SELL
        order = self.broker.place_order(Order(plan.symbol, side, plan.shares, plan.price, plan.reason))
        plan.sent = bool(getattr(order, "filled", False))
        if not plan.sent:
            self._reject(plan, self._reject_reason(plan, order))
        return plan.sent

    def _reject_reason(self, plan: TradePlan, order) -> str:
        """從券商回報推出未成交原因；資金不足時補上「差多少」才看得出要加多少錢。"""
        note = (getattr(order, "note", "") or "")
        # PaperBroker 把原因接在原本的理由後面 (" | 資金不足，未成交")，取最後一段就好。
        reason = note.rsplit("|", 1)[-1].strip() if "|" in note else "券商未回報成交"
        reason = reason.replace("，未成交", "")  # 前綴已經說「未成交」了，不重複
        if plan.action == "BUY" and "資金不足" in reason:
            try:
                cash = self.broker.cash()
            except Exception:
                return reason
            # 下單金額算的是 budget×訊號強度，不會自動縮到剩餘現金，所以買單是「全有全無」。
            return (f"{reason}（需約 {plan.shares * plan.price:,.0f}，"
                    f"帳上現金 {cash:,.0f}）")
        return reason

    def _notify(self, plans: List[TradePlan], end: str) -> bool:
        """有訊號推交易明細；無訊號推一行「心跳」。回傳是否成功送出。

        心跳的目的：讓「沒訊號」和「系統掛了/被暫停」看得出差別——每天固定時間
        該出現的訊息沒出現 = 該去查 journalctl；訊息裡也會標出 ⏸ 暫停狀態
        （曾發生 /pause 忘了解除、空跑一週買不了東西卻無從察覺的事故）。
        """
        if self.notifier is None or not getattr(self.notifier, "enabled", False):
            return False
        if not plans:
            return self._heartbeat(end)
        import html

        mode = "✅ 已下單" if not self.dry_run else "🧪 模擬(未下單)"
        lines = [f"<b>📈 {html.escape(self.strategy.name)} 策略訊號</b> ({end}) {mode}"]
        for p in plans:
            emoji = "🟢買" if p.action == "BUY" else "🔴賣"
            # 理由含 PEG<=1.2、>0 等 < > 符號，HTML 模式須跳脫，否則 Telegram 回 400。
            reason = html.escape(p.reason)
            lines.append(f"{emoji} <b>{html.escape(p.symbol)}</b> {p.shares}股 @ {p.price:.2f}\n　{reason}")
        lines += self._rejected_lines()
        return self.notifier.send("\n".join(lines))

    def _rejected_lines(self, limit: int = 3) -> List[str]:
        """未成交明細 (最多 limit 筆)，附在通知末尾。沒有就回空清單。"""
        if not self.rejected:
            return []
        import html

        out = [f"⚠️ <b>{len(self.rejected)} 筆未成交</b>"]
        out += [f"　{html.escape(r)}" for r in self.rejected[:limit]]
        if len(self.rejected) > limit:
            out.append(f"　…另外 {len(self.rejected) - limit} 筆")
        return out

    def _heartbeat(self, end: str) -> bool:
        """無訊號時的一行心跳：證明掃描有跑完，並揭露暫停狀態/持倉/現金。

        有單被拒時**不能**說「無交易訊號」——那是兩件完全不同的事：
        前者是策略沒看上任何股票，後者是策略選好了但送不出去（例如現金不夠）。
        講錯會讓一個買不進東西的帳戶看起來一切正常。
        """
        held = len([p for p in self.broker.positions() if p.shares > 0])
        try:
            cash = f"{self.broker.cash():,.0f}"
        except Exception:
            cash = "?"
        state = "⏸ 暫停買進中" if self.paused else "運作正常"
        what = "無交易訊號" if not self.rejected else f"有訊號但 {len(self.rejected)} 筆未成交"
        msg = (f"🫀 {self.strategy.name} 掃描完成 ({end})：{what}｜"
               f"持倉 {held} 檔｜現金 {cash}｜{state}")
        if self.rejected:
            msg = "\n".join([msg] + self._rejected_lines())
        return self.notifier.send(msg)
