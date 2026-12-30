"""Seven UTC sessions of paper trading. Public market data only, no order API."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.client import HTTPException
import json
import math
import time
from urllib.parse import urlencode

HOUR = 3600000
DAY = HOUR * 24
START = int(datetime(2026, 12, 28, tzinfo=timezone.utc).timestamp()*1000)
END = START + 7 * DAY
SIZE = 15
CAP = 90
BOOK = 500
COST = 0.0015
RULES = ("A", "B", "C", "E", "F")
SPIKES = ("C", "E")
STEP = HOUR // 12
TITLE = "🧪 СИМУЛЯЦИЯ · Старт проверки"
# Frozen universe used in the original backtest, BTC only defines the regime.
UNIVERSE = """
ETH-USDT LINK-USDT BCH-USDT ADA-USDT XRP-USDT LTC-USDT XTZ-USDT DOT-USDT AVAX-USDT
THETA-USDT ALGO-USDT AXS-USDT DYDX-USDT CELR-USDT ICP-USDT SAND-USDT KSM-USDT VET-USDT
SUSHI-USDT SOL-USDT NEAR-USDT ATOM-USDT BSV-USDT UNI-USDT FIL-USDT AAVE-USDT DOGE-USDT
ENJ-USDT MANA-USDT CHZ-USDT TRX-USDT SKL-USDT ZRX-USDT SNX-USDT CRV-USDT YFI-USDT 1INCH-USDT
COMP-USDT GRT-USDT MASK-USDT CVC-USDT AR-USDT ENS-USDT BAT-USDT IOTX-USDT CTSI-USDT IMX-USDT
XLM-USDT ZEC-USDT DASH-USDT XMR-USDT WAVES-USDT ONT-USDT ONE-USDT EGLD-USDT HBAR-USDT
CELO-USDT KAVA-USDT BNB-USDT GALA-USDT YGG-USDT ALICE-USDT CHR-USDT APE-USDT RSR-USDT
KNC-USDT ZIL-USDT FLOW-USDT GMT-USDT RUNE-USDT RVN-USDT NEO-USDT IOST-USDT ETC-USDT
ROSE-USDT MINA-USDT CFX-USDT API3-USDT AGLD-USDT SLP-USDT JST-USDT JASMY-USDT CTK-USDT
MTL-USDT PEOPLE-USDT ANKR-USDT WOO-USDT CRO-USDT OGN-USDT HOT-USDT LUNC-USDT LUNA-USDT
OP-USDT LDO-USDT INJ-USDT APT-USDT ETHW-USDT QNT-USDT ARPA-USDT SFP-USDT MAGIC-USDT FET-USDT
GTC-USDT GMX-USDT CORE-USDT COTI-USDT METIS-USDT ASTR-USDT DUSK-USDT BLUR-USDT STX-USDT
ACH-USDT TRB-USDT FLOKI-USDT ILV-USDT ZEN-USDT RLC-USDT LPT-USDT CKB-USDT QTUM-USDT CVX-USDT
SUN-USDT IOTA-USDT SSV-USDT BICO-USDT TLM-USDT XCN-USDT TWT-USDT LQTY-USDT ID-USDT ARB-USDT
JOE-USDT EDU-USDT SUI-USDT TURBO-USDT ORDI-USDT UMA-USDT OKB-USDT NMR-USDT MAV-USDT XVG-USDT
WLD-USDT PENDLE-USDT ARKM-USDT CYBER-USDT SEI-USDT 1000PEPE-USDT ARK-USDT KAS-USDT
BIGTIME-USDT WAXP-USDT RIF-USDT POLYX-USDT POWR-USDT GAS-USDT TIA-USDT CAKE-USDT MEME-USDT
10000SATS-USDT
""".split()


def positive(value):
    x = float(value)
    if not math.isfinite(x) or x <= 0:
        raise ValueError("Invalid price")
    return x


class Market:
    def __init__(self, http_get):
        self.get = http_get

    def query(self, route, **params):
        url = 'https://open-api.bingx.com/openApi/swap/' + route + '?' + urlencode(params)
        reply = json.loads(self.get(url, tries=1))
        if reply.get("code") != 0 or not isinstance(reply.get("data"), list):
            raise ValueError("Market response invalid")
        return reply["data"]

    def bars(self, symbol, interval, start, end):
        step = {"5m": STEP, "1h": HOUR, "1d": DAY}[interval]
        count = (end - start) // step
        data = self.query("v3/quote/klines", symbol=symbol, interval=interval,
                          endTime=end-1, limit=count+2)
        by_time = {int(r["time"]): r for r in data}
        return [by_time[k] for k in range(start, end, step)]

    def oi_change(self, symbol, t):
        # Both observations precede entry. Do not substitute current OI on gaps.
        pair = symbol.replace("-", "")
        params = urlencode(dict(symbol=pair, period="5m", startTime=t-13*STEP,
                                endTime=t-STEP, limit=14))
        rows = json.loads(self.get("https://fapi.binance.com/futures/data/openInterestHist?" + params, tries=1))
        if not isinstance(rows, list):
            raise ValueError("Invalid OI")
        oi = {int(r["timestamp"]): positive(r["sumOpenInterest"]) for r in rows
              if r["symbol"] == pair}
        return oi[t-STEP] / oi[t-13*STEP] - 1

    def funding(self, symbol, start, end, entry):
        if end <= start:
            return 0., False
        try:
            rates = self.query("v2/quote/fundingRate", symbol=symbol, limit=100,
                               endTime=end)
        except (OSError, ValueError):
            return -.0005, True
        events = {int(r["fundingTime"]): r for r in rates}
        # Only count settlements strictly after the simulated opening.
        result = 0.
        for t, r in events.items():
            if start < t <= end:
                rate = float(r["fundingRate"])
                if not math.isfinite(rate) or abs(rate) > 1:
                    raise ValueError("Invalid funding")
                result += rate * positive(r["markPrice"]) / entry
        stamps = sorted(t for t in events if start < t <= end)
        if any(b-a > 8*HOUR for a,b in zip([start]+stamps, stamps+[end])):
            return -.0005, True
        return result, False


def regime(market, day):
    closes = [positive(r["close"]) for r in market.bars("BTC-USDT", "1d", day-50*DAY, day)]
    price, mean = closes[-1], sum(closes)/50
    change = price/closes[-21]-1
    return price < mean and change < 0, f"BTC {price:.0f} · средняя 50 дней {mean:.0f} · за 20 дней {change:+.1%}"


def leaders(market, day):
    def score(symbol):
        time.sleep(.35)
        try:
            rows = market.bars(symbol, '1d', day-30*DAY, day)
            vol = [positive(r['close'])*float(r['volume']) for r in rows[-7:]]
            if not all(math.isfinite(x) and x >= 0 for x in vol):
                raise ValueError("Bad volume")
            change = positive(rows[-1]['close'])/positive(rows[-2]['close'])-1
            if change >= .05 and min(vol[-1],sum(vol)/7) >= 1e6:
                return change, symbol
            return 0, symbol
        except (OSError, KeyError, ValueError, TypeError):
            return None
    with ThreadPoolExecutor(5) as pool:
        scores = list(pool.map(score, UNIVERSE))
    missing = scores.count(None)
    if missing > len(UNIVERSE)*.1:
        raise ValueError("Insufficient coverage")
    return sorted((x for x in scores if x and x[0]), reverse=True)[:3], missing


def open_day(market, day, enabled=True):
    active, reason = regime(market, day)
    record = dict(reason=reason, trades=[], skipped=[], missing=0)
    if not enabled or not active:
        record['skip'] = "лимит потерь или нет цены выхода" if not enabled else "фильтр BTC не пройден"
        return record
    picks, record["missing"] = leaders(market, day)
    if not picks:
        record["skip"] = "нет ликвидных монет с ростом от 5%"
    for change,symbol in picks:
        bars = market.bars(symbol,"1h",day,day+5*HOUR)
        entry = positive(bars[4]["open"])
        pullback = positive(bars[3]["close"]) / positive(bars[0]["open"]) - 1
        for rule in RULES[:2]:
            if rule == 'B' and pullback >= 0:
                record['skipped'].append(f"B · {symbol} пропуск, за 4 ч {pullback:+.2%}")
                continue
            if (len(record['trades'])+1)*SIZE > CAP:
                raise ValueError("Paper exposure limit")
            record['trades'].append(dict(rule=rule, symbol=symbol, price=entry,
                change=change, pullback=pullback, amount=SIZE))
    return record


def settle(market, day, trade, now):
    start = day + 4*HOUR
    end = min(day+DAY, now//HOUR*HOUR)
    if end <= start or 'net' in trade:
        return
    symbol,entry = trade['symbol'],trade['price']
    rows = market.bars(symbol,'1h',start,end)
    for i,bar in enumerate(rows):
        high, low = positive(bar['high']),positive(bar['low'])
        if low > high:
            raise ValueError("Inverted candle")
        if high >= entry*1.15:
            price,why = max(positive(bar['open']),entry*1.15), "стоп"
        elif trade['rule']=='A' and low <= entry*.9:
            price,why = entry*.9, "цель"
        else:
            continue
        exit_time = start + i*HOUR
        break
    else:
        if end < day+DAY:
            return
        exit_time,why = end,"конец суток"
        price = positive(market.bars(symbol,'1h',end,end+HOUR)[0]['open'])
    close_trade(market, trade, start, exit_time, price, why)


def close_trade(market, trade, start, exit_time, price, why):
    symbol,entry = trade['symbol'],trade['price']
    try:
        rate,estimate = market.funding(symbol,start,exit_time,entry)
    except (OSError, KeyError, ValueError, TypeError):
        rate,estimate = -.0005, True
    exit_cost = .0002 if trade["rule"] == "E" and why == "цель" else COST
    fees = trade['amount']*(COST+exit_cost*price/entry)
    funding = rate*trade['amount']
    trade.pop('unpriced',None)
    trade.update(exit=price, reason=why, hour=exit_time, fees=fees,
                 funding=funding, estimated=estimate,
                 net=trade['amount']*(1-price/entry)-fees+funding)


def totals(days):
    closed = [t for d in days.values() for t in d['trades'] if 'net' in t]
    return [sum(t['net'] for t in closed if t['rule']==r) for r in RULES]


# D selects a subset of C. Never add duplicate exposure or P&L to RULES.
FEE_CHAINS = dict(ETH="Ethereum", ARB="Arbitrum", OP="Optimism", AVAX="Avalanche",
    SUI="Sui", APT="Aptos", NEAR="Near", INJ="Injective", ADA="Cardano",
    ALGO="Algorand", IOTX="IoTeX", FIL="Filecoin", SOL="Solana", MOVE="Movement",
    STX="Stacks", XRP="XRPL", STRK="Starknet", SEI="Sei", IMX="Immutable%20zkEVM",
    DYDX="dYdX")
FEE_PROTOCOLS = dict(AAVE="aave", LDO="lido", CRV="curve-finance", UNI="uniswap",
    RUNE="thorchain", JUP="jupiter", ENA="ethena", ONDO="ondo-finance", BLUR="blur")


def fee_change(market, symbol, day):
    if symbol in FEE_CHAINS:
        path = "overview/fees/" + FEE_CHAINS[symbol]
    else:
        path = "summary/fees/" + FEE_PROTOCOLS[symbol]
    url = "https://api.llama.fi/" + path + "?excludeTotalDataChartBreakdown=true"
    response = json.loads(market.get(url, tries=1))
    # Exclude today and yesterday. No forward fill across missing days.
    series = {int(ts)*1000: value for ts,value in response["totalDataChart"]}
    values = [float(series[day-i*DAY]) for i in range(2,37)]
    if not all(math.isfinite(v) and v >= 0 for v in values) or not sum(values[7:]):
        raise ValueError("Invalid daily fees")
    return 4*sum(values[:7])/sum(values[7:])-1


def daily_fees(state, market, day):
    cache = state.setdefault("d_fees", {})
    key = str(day)
    if key in cache:
        return cache[key]
    def fetch(symbol):
        try:
            return symbol, fee_change(market, symbol, day)
        except (HTTPException, OSError, TypeError, KeyError, ValueError, OverflowError):
            return symbol, None
    symbols = sorted(set(FEE_CHAINS) | set(FEE_PROTOCOLS))
    with ThreadPoolExecutor(4) as pool:
        result = {s:v for s,v in pool.map(fetch, symbols) if v is not None}
    print(f"Capital Short D: {len(result)}/{len(symbols)} fee series, shared C entries", flush=True)
    if len(result) >= .9*len(symbols):
        cache[key] = result
    return result


STRATEGIES = {
    "A": "Рост за сутки от 5%",
    "B": "Откат после роста",
    "C": "Всплеск объёма",
    "C+D": "Всплеск объёма и снижение сборов",
    "E": "Падение открытого интереса",
    "F": "Отбой ETH от средней",
}


def stamp(ms):
    return datetime.fromtimestamp((ms+3*HOUR)/1000, timezone.utc).strftime("%d.%m · %H:%M МСК")


def opened(t, when):
    rule, entry, amount = t['rule'], t['price'], t['amount']
    label = "C+D" if t.get('d_match') else rule
    stop = {"E": 1.03, "F": 1.04}.get(rule, 1.15)
    lines = [f"🔻 {t['symbol'].replace('-', '/')} · Открыт шорт",
             f"💵 Вход: {entry:.7g}", f"💼 Позиция: {amount:.6g} USDT"]
    if rule in ('E', 'F'):
        lines.append(f"⚡ Плечо: 10×  ·  Маржа {amount/10:.2f} USDT")
    lines.append(f"🛑 Стоп: {entry*stop:.7g}")
    if rule == 'F':
        fast, slow = t["ema"]
        lines += ["", "🎯 Цели по ⅓ позиции"]
        lines += [f"{i}   {entry*(10-i)/10:.2f}" for i in range(1, 4)]
        reason = f"Отбой от EMA20 ({fast:.2f}) ниже EMA60 ({slow:.2f})."
    else:
        if rule != 'B':
            lines.append(f"🎯 Цель: {entry*(.85 if rule=='C' else .90):.7g}")
        reason = f"📈 За сутки: {t['change']:+.1%}"
        if rule in ('A', 'B'):
            reason += f"  ·  За 4 ч {t['pullback']:+.1%}\nФильтр снижения BTC пройден."
        else:
            reason += f"\n📊 Оборот за час: ×{t['ratio']:.1f}\nЦена пробила минимум."
            if rule == 'E':
                reason += f"\nЗа час цена выросла, открытый интерес {t['oi']:+.2%}."
            if t.get('d_match'):
                reason += f"\nСборы за неделю {t['fee_change']:+.1%} к средней за 28 дней."
    limit = '14 суток' if rule == 'F' else 'до 03:00 МСК' if rule in ('A','B') else 'до 12 ч'
    lines += [f"⏳ Срок: {limit}", "", f"🧠 {label} · {STRATEGIES[label]}", reason, "", "🕒 " + stamp(when)]
    return "\n".join(lines)


def closed(t, part=None):
    fill = part or t
    complete = "net" in t
    pnl = t["net"] if complete else sum(p["net"] for p in t["parts"])
    rule = "C+D" if t.get("d_match") else t["rule"]
    icon = "✅" if pnl > 0 else "🔴" if pnl < 0 else "⚪"
    name = t['symbol'].replace('-', '/')
    title = 'Шорт закрыт' if complete else f"Закрыто {len(t['parts'])}/3"
    lines = [f"{icon} {name} · {title}", f"💰 Итог: {pnl:+.2f} USDT"]
    if complete:
        lines.append(f"📊 К объёму позиции: {pnl/t['amount']:+.2%}")
    lines += [f"🔹 Вход: {t['price']:.7g}", f"🔸 {'Последний выход' if part else 'Выход'}: {fill['exit']:.7g}",
              f"🏁 Причина: {fill['reason']}", f"🧠 {rule} · {STRATEGIES[rule]}"]
    if part:
        lines.append("Все части закрыты" if complete else "Итог по закрытым частям")
    if t.get('estimated') or any(p['estimated'] for p in t.get('parts', [])):
        lines.append("Финансирование оценено приблизительно.")
    lines.append("🕒 " + stamp(fill['hour']))
    return "\n".join(lines)


def summary(days, final=True):
    trades = [t for d in days.values() for t in d["trades"] if "net" in t]
    wins = sum(t["net"] > 0 for t in trades)
    losses = sum(t["net"] < 0 for t in trades)
    lines = ["📊 Итог симуляции" if final else "📊 Статистика симуляции",
             f"💰 После расходов: {sum(totals(days)):+.2f} USDT",
             f"🔄 Закрыто: {len(trades)}", f"✅ В плюс: {wins}   🔴 В минус: {losses}"]
    if trades:
        lines.append(f"🎯 Доля прибыльных: {wins/len(trades):.1%}")
    lines += ["", "🧠 По стратегиям"]
    for rule,pnl in zip(RULES,totals(days)):
        count = sum(t["rule"] == rule for t in trades)
        lines.append(f"{'🟢' if pnl>0 else '🔴' if pnl<0 else '⚪'} {rule} · {pnl:+.2f} USDT · закрыто {count}")
    checked = [t for t in trades if "fee_change" in t]
    selected = [t for t in checked if t.get("d_match")]
    known = sum(t["fee_change"] is not None for t in checked)
    lines += ["", f"D · внутри C · {len(selected)} из {known} с данными · "
              f"{sum(t['net'] for t in selected):+.2f} USDT · без данных {len(checked)-known}."]
    if any(t.get('estimated') for t in trades):
        lines.append("Часть финансирования оценена приблизительно.")
    gaps = sum(bool(d.get("gap")) for d in days.values())
    if gaps:
        lines.append(f"⚠️ Дней с пропусками: {gaps}")
    lines.append("Входы 28.12–03.01 · только закрытые сделки")
    return "\n".join(lines)


def f_signal(rows):
    """Completed UTC days only. Return EMA20 and EMA60 on a rejected bounce."""
    if len(rows) < 60:
        return
    fast = slow = positive(rows[0]["close"])
    for row in rows[1:]:
        close = positive(row["close"])
        fast += (close-fast)*2/21
        slow += (close-slow)*2/61
    if fast < slow and positive(row["high"]) >= fast > close and close < positive(row["open"]):
        return fast, slow


def f_exit(market, trade, when, price, why, notes):
    # Settle each third from inception so funding follows the remaining quantity.
    parts = trade["parts"]
    qty = trade["amount"]/3 if why == "цель" else trade["amount"]*(3-len(parts))/3
    part = dict(rule="F", symbol=trade["symbol"], price=trade["price"], amount=qty)
    close_trade(market, part, trade["start"], when, price, why)
    parts.append(part)
    total = sum(p["net"] for p in parts)
    estimated = any(p["estimated"] for p in parts)
    done = why != "цель" or len(parts) == 3
    if done:
        trade.update(net=total, hour=when, exit=price, reason=why, estimated=estimated)
    notes.append(closed(trade, part))


def f_tick(state, market, now, notes):
    days = state["days"]
    trades = [r for d in days.values() for r in d["trades"]]
    active = [r for r in trades if "net" not in r]
    pos = next((r for r in active if r["rule"] == "F"), None)
    day = now//DAY*DAY
    if pos:
        state["f_day"] = day
        deadline = pos["start"]+14*DAY
        end = min(now//HOUR*HOUR, deadline)
        begin = pos["cursor"]
        if end <= begin:
            return
        rows = market.bars("ETH-USDT","1h",begin,end + (HOUR if end == deadline else 0))
        entry = pos["price"]
        for i, row in enumerate(rows):
            when = begin+i*HOUR
            o = positive(row["open"])
            if when == deadline:
                f_exit(market,pos,when,o,"14 суток",notes)
                return
            h,l = positive(row["high"]), positive(row["low"])
            if not l <= o <= h:
                raise ValueError("Invalid ETH candle")
            if h >= entry*1.10/1.01:
                f_exit(market,pos,when,entry*1.10,"ликвидация по оценке",notes)
                return
            if h >= entry*1.04:
                f_exit(market,pos,when,max(o,entry*1.04),"стоп",notes)
                return
            while len(pos["parts"]) < 3:
                target = entry*(9-len(pos["parts"]))/10
                if l > target:
                    break
                f_exit(market,pos,when,target,"цель",notes)
            if "net" in pos:
                return
            pos["cursor"] = when+HOUR
        return
    if not START <= day < END or now-day >= HOUR or state.get("f_day") == day:
        return
    pnl = totals(days)
    amount = (BOOK + pnl[RULES.index("F")])*.10
    if (sum(pnl) <= -BOOK*.1 or min(pnl) <= -BOOK*.05 or
            any(t.get("unpriced") or t["symbol"]=="ETH-USDT" for t in active) or
            sum(t["amount"] for t in active)+amount > CAP):
        state["f_day"] = day
        return
    rows = market.bars("ETH-USDT","1d",day-200*DAY,day)
    signal = f_signal(rows)
    if signal:
        price = positive(market.bars("ETH-USDT","1h",day,day+HOUR)[0]["open"])
        key = datetime.fromtimestamp(day/1000,timezone.utc).strftime("%d.%m")
        days.setdefault(key,dict(early=True,trades=[]))["trades"].append(
            dict(rule="F",symbol="ETH-USDT",price=price,amount=amount,
                 parts=[],start=day,cursor=day,ema=signal))
        notes.append(opened(days[key]["trades"][-1], day))
    state["f_day"] = day


def tick(state, market, now):
    """One idempotent hourly observation. UTC days are never opened twice."""
    if state.get('done') or now < START-DAY or (now >= END and not state.get('started')):
        return
    days = state.setdefault('days',{})
    if not state.get("started"):
        active, reason = regime(market, now//DAY*DAY)
        state['started'] = now
        return (TITLE+"\n28 декабря — 3 января · только виртуальные сделки\n\n"
                "A · после роста от 5%, цель −10%.\nB · ждём отката за 4 часа.\n"
                "Обе стратегии требуют слабого BTC. Стоп +15%.\n\n"
                "По 500 виртуальных USDT, A/B/C по 15, E/F 1% маржи ×10, всего до 90 одновременно.\n"
                +reason+"\n"+("Фильтр пройден." if active else "Пока без входа."))
    notes = []
    try:
        f_tick(state, market, now, notes)
    except (HTTPException, OSError, KeyError, ValueError, TypeError, IndexError) as err:
        state["f_errors"] = state.get("f_errors",0)+1
        print("Capital Short F: ETH data unavailable",type(err).__name__,flush=True)
    f_live = any(t["rule"]=="F" and "net" not in t for d in days.values() for t in d["trades"])
    if state.get("week_closed"):
        if not f_live:
            state["done"] = True
            notes.append(summary(days))
        return "\f".join(notes) or None
    for day in range(START,END,DAY):
        if now < day+4*HOUR:
            break
        key = datetime.fromtimestamp(day/1000,timezone.utc).strftime('%d.%m')
        if key not in days or days[key].get("early"):
            prior = days.get(key,{}).get("trades",[])
            if now >= day+5*HOUR:
                days[key] = dict(trades=prior,gap=True,skip="пропущен час входа")
                notes.append(f'{key} · нет данных к сроку, вход пропущен.')
                continue
            enabled = not any(t.get('unpriced') for d in days.values() for t in d['trades']) and sum(totals(days)) > -BOOK*.1 and min(totals(days)) > -BOOK*.05
            d = days[key] = open_day(market,day,enabled)
            if f_live:
                d["trades"] = [t for t in d["trades"] if t["symbol"] != "ETH-USDT"]
            occupied = sum(t["amount"] for t in prior if "net" not in t) + sum(t["amount"] for rec in days.values() if rec is not d for t in rec["trades"] if "net" not in t)
            slots = max(0, int((CAP - occupied)//SIZE))
            if len(d["trades"]) > slots:
                del d["trades"][slots:]
            if not enabled:
                notes.append("⚠️ Входы приостановлены\nПричина: " + d["skip"])
            for index, trade in enumerate(d["trades"]):
                note = opened(trade, day+4*HOUR)
                if index == len(d["trades"])-1:
                    note += f"\n💼 Занято: {occupied+len(d['trades'])*SIZE:.6g}/{CAP} USDT"
                notes.append(note)
            d["trades"].extend(prior)
        for t in days[key]['trades']:
            if 'net' in t or t["rule"] in SPIKES or t["rule"]=="F":
                continue
            try:
                settle(market,day,t,now)
            except (OSError, KeyError, ValueError, TypeError):
                if now < day + DAY + 2*HOUR:
                    raise
                days[key]['gap'] = True
                t['unpriced'] = True
                if not t.get('reported_gap'):
                    notes.append(f"{key} · {t['symbol']} нет цены выхода. Тест приостановлен.")
                    t['reported_gap'] = True
                continue
            if 'net' in t:
                notes.append(closed(t))
    if START <= now and (now < END or "cursor" in state):
        spikes(state, market, now, notes)
    if now >= END:
        if state.get("oi_missing"):
            notes.append(f"E · проверок без открытого интереса: {state['oi_missing']}.")
        if state.get("spike_gap"):
            notes.append("C/E · были пропуски данных.")
        if state.get("f_errors"):
            notes.append(f"F · сбоев получения данных: {state['f_errors']}.")
        if any("net" not in t and t["rule"]!="F" for d in days.values() for t in d["trades"]):
            notes.append("Неполный итог. Есть сделки без цены выхода, они исключены.")
        if f_live:
            state["week_closed"] = True
            notes.append(summary(days, final=False) + "\nВходы остановлены. F открыта, результат пока исключён.")
        else:
            state["done"] = True
            notes.append(summary(days))
    return "\f".join(notes) or None


SPIKE_SYMBOLS = UNIVERSE + """
MOVE-USDT BEAM-USDT RATS-USDT PYTH-USDT 1000BONK-USDT SUPER-USDT ONG-USDT AXL-USDT
JTO-USDT AUCTION-USDT ACE-USDT CETUS-USDT XAI-USDT WIF-USDT MANTA-USDT ONDO-USDT
LSK-USDT ALT-USDT TAO-USDT JUP-USDT ZETA-USDT RON-USDT DYM-USDT PIXEL-USDT MAVIA-USDT
STRK-USDT GLM-USDT PORTAL-USDT AEVO-USDT BOME-USDT ETHFI-USDT ENA-USDT W-USDT TNSR-USDT
SAGA-USDT MERL-USDT MEW-USDT REZ-USDT BB-USDT NOT-USDT IO-USDT
""".split()


def spike_data(market, first, last):
    def fetch(symbol):
        time.sleep(.32)
        try:
            rows = market.bars(symbol, "5m", first-301*STEP, last+STEP)
            data = []
            for r in rows[:-1]:
                o,h,l,c = (positive(r[k]) for k in ("open","high","low","close"))
                v = float(r["volume"])*c
                if not math.isfinite(v) or v < 0 or not l <= min(o,c) <= max(o,c) <= h:
                    raise ValueError("Invalid candle")
                data.append((o,h,l,c,v))
            return symbol, data + [(positive(rows[-1]["open"]),)]
        except (OSError, KeyError, TypeError, ValueError, IndexError):
            return symbol, None
    with ThreadPoolExecutor(5) as pool:
        return {s:a for s,a in pool.map(fetch, SPIKE_SYMBOLS) if a}


def spike_signal(a, k):
    if a[k-1][3] >= a[k-2][2]:
        return
    for i in range(k-2,k-14,-1):
        gain = a[i][3]/a[i-288][3]-1
        if gain >= .15:
            hour = sum(b[4] for b in a[i-11:i+1])
            mean = sum(b[4] for b in a[i-287:i-11])/23
            if hour >= 100000 and mean > 0 and hour >= 5*mean:
                return hour/mean, gain, k-i
        if a[i][3] < a[i-1][2]:
            break


def spikes(state, market, now, notes):
    last = min(END, now//STEP*STEP)
    first = state.setdefault("cursor", last)
    days = state["days"]
    if first > last:
        return
    trades = [t for d in days.values() for t in d["trades"] if t["rule"] in SPIKES]
    active = {t["symbol"]:t for t in trades if "net" not in t}
    exited = {t["symbol"]:t["hour"] for t in trades if "net" in t}
    if last-first > 48*HOUR:
        if active:
            state["spike_gap"] = True
            return
        first = last
        state["spike_gap"] = True
    try:
        data = spike_data(market, first, last)
    except (OSError, ValueError):
        data = {}
    print(f"Capital Short C/E: {len(data)}/{len(SPIKE_SYMBOLS)} symbols, {1+(last-first)//STEP} intervals", flush=True)
    if len(data) < .9*len(SPIKE_SYMBOLS) or active.keys()-data.keys():
        if now >= END or last-first >= 3*HOUR:
            state["spike_gap"] = True
        if now >= END:
            notes.append("C/E · неполные данные для итога.")
        return
    latest_allocation = max((d+4*HOUR for d in range(START,END,DAY)
        if any(r["rule"] in ("A","B") for r in days.get(
            datetime.fromtimestamp(d/1000,timezone.utc).strftime("%d.%m"),{}).get("trades",[]))), default=START)
    fee_days = {}
    for k,t in enumerate(range(first,last+STEP,STEP),301):
        for sym,pos in list(active.items()):
            o,h,l,_,_ = data[sym][k-1]
            entry = pos["price"]
            when = t-STEP
            is_e = pos["rule"] == "E"
            stop, target = (1.03, .90) if is_e else (1.15, .85)
            if is_e and o >= entry*1.10/1.01:
                price,why = entry*1.10,"ликвидация по оценке"
            elif h >= entry*stop:
                price,why = max(o,entry*stop),"стоп"
            elif l <= entry*target*(.999 if is_e else 1):
                price,why = entry*target,"цель"
            elif t >= min(pos["start"]+12*HOUR,END):
                price,why,when = data[sym][k][0],"по времени",t
            else:
                continue
            close_trade(market,pos,pos["start"],when,price,why)
            exited[sym] = when
            del active[sym]
            notes.append(closed(pos))
        if t >= END:
            break
        day = t//DAY*DAY
        key = datetime.fromtimestamp(day/1000,timezone.utc).strftime("%d.%m")
        # A/B use hourly candles. Reserve the entire hour containing their exit.
        held = sum(r["rule"] in ("A","B") and (r.get("unpriced") or
                   (d==key and t < r.get("hour",END)+HOUR))
                   for d,rec in days.items() for r in rec["trades"])
        # Do not recreate entries across a daily allocation already made by A/B.
        if t < latest_allocation:
            continue
        pnl = totals(days)
        if min(pnl) <= -BOOK*.05 or sum(pnl) <= -BOOK*.1:
            continue
        if day not in fee_days:
            fee_days[day] = daily_fees(state, market, day)
        reserved = [r for d in days.values() for r in d["trades"]
                    if r["rule"]=="F" and ("net" not in r or t < r["hour"]+HOUR)]
        picks = []
        for sym,a in data.items():
            if reserved and sym == "ETH-USDT":
                continue
            if sym in active:
                continue
            signal = spike_signal(a,k)
            if signal and t-signal[2]*STEP > exited.get(sym,0):
                picks.append((-signal[0],sym,signal[1],t-signal[2]*STEP))
        for neg,sym,gain,signal_time in sorted(picks):
            free = CAP - held*SIZE - sum(r["amount"] for r in reserved) - sum(p["amount"] for p in active.values())
            if free < SIZE:
                break
            entry = data[sym][k][0]
            # E takes priority on a shared signal. Never stack C and E.
            amount = (BOOK + pnl[RULES.index("E")]) * .10
            if data[sym][k-1][3] > data[sym][k-13][3] and amount <= free:
                try:
                    change = market.oi_change(sym, t)
                except (HTTPException, OSError, KeyError, TypeError, ValueError, OverflowError):
                    state["oi_missing"] = state.get("oi_missing", 0) + 1
                else:
                    if change < -.03 - 1e-12:
                        pos = dict(rule="E", symbol=sym, start=t, price=entry,
                                   amount=amount, ratio=-neg, change=gain, oi=change)
                        active[sym] = pos
                        days.setdefault(key,dict(early=True,trades=[]))["trades"].append(pos)
                        notes.append(opened(pos, t))
                        continue
            pos = dict(rule="C",symbol=sym,start=t,price=entry,amount=SIZE,ratio=-neg,change=gain)
            signal_day = signal_time//DAY*DAY
            if signal_day not in fee_days:
                fee_days[signal_day] = daily_fees(state, market, signal_day)
            change = fee_days[signal_day].get(sym.split("-")[0])
            pos.update(fee_change=change, d_match=change is not None and change < -.20)
            active[sym] = pos
            days.setdefault(key,dict(early=True,trades=[]))["trades"].append(pos)
            notes.append(opened(pos, t))
    state["cursor"] = last+STEP
