"""Seven UTC sessions of paper trading. Public market data only, no order API."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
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
RULES = ("A", "B")
TITLE = "Капитал · Шорты · СИМУЛЯЦИЯ"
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
        step = HOUR if interval == "1h" else DAY
        count = (end - start) // step
        data = self.query("v3/quote/klines", symbol=symbol, interval=interval,
                          endTime=end-1, limit=count+2)
        by_time = {int(r["time"]): r for r in data}
        return [by_time[k] for k in range(start, end, step)]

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
        for rule in RULES:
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
    rate,estimate = market.funding(symbol,start,exit_time,entry)
    fees = trade['amount']*COST*(1+price/entry)
    funding = rate*trade['amount']
    trade.pop('unpriced',None)
    trade.update(exit=price, reason=why, hour=exit_time, fees=fees,
                 funding=funding, estimated=estimate,
                 net=trade['amount']*(1-price/entry)-fees+funding)


def totals(days):
    closed = [t for d in days.values() for t in d['trades'] if 'net' in t]
    return [sum(t['net'] for t in closed if t['rule']==r) for r in RULES]


def summary(days):
    lines = [TITLE,"Итог 7 дней · 28.12–03.01"]
    for rule,pnl in zip(RULES,totals(days)):
        trades = [t for d in days.values() for t in d['trades'] if t['rule']==rule and 'net' in t]
        lines.append(f"{rule} · {len(trades)} сделок · {sum(t['net']>0 for t in trades)} в плюс · {pnl:+.2f} USDT")
    lines.append(f"Всего {sum(totals(days)):+.2f} USDT после расходов. Пропущено дней из-за данных: {sum(bool(d.get('gap')) for d in days.values())}.")
    lines.append("Тест остановлен. Реальные сделки отключены.")
    return '\n'.join(lines)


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
                "По 500 виртуальных USDT, вход 15, всего до 90 одновременно.\n"
                +reason+"\n"+("Фильтр пройден." if active else "Пока без входа."))
    notes = []
    for day in range(START,END,DAY):
        if now < day+4*HOUR:
            break
        key = datetime.fromtimestamp(day/1000,timezone.utc).strftime('%d.%m')
        if key not in days:
            if now >= day+5*HOUR:
                days[key] = dict(trades=[],gap=True,skip="пропущен час входа")
                notes.append(f'{key} · нет данных к сроку, вход пропущен.')
                continue
            enabled = not any(t.get('unpriced') for d in days.values() for t in d['trades']) and sum(totals(days)) > -BOOK*.1 and min(totals(days)) > -BOOK*.05
            d = days[key] = open_day(market,day,enabled)
            if d.get('skip'):
                if len(days)==1 or list(days.values())[-2].get("skip") != d["skip"]:
                    notes.append(f"{key} · входов нет, {d['skip']}.\n{d['reason']}")
            else:
                notes.append(f"{key} · шорт в 07:00 МСК по часовой свече\n"+d['reason'])
                for t in d['trades']:
                    notes.append(f"{t['rule']} · {t['symbol']} +{t['change']:.1%} за сутки, 4 ч {t['pullback']:+.1%} · {t['amount']} USDT по {t['price']:.7g}")
                notes.extend(d['skipped'])
                notes.append(f"Входы {len(d['trades'])*SIZE}/{CAP} USDT · вне выборки {d['missing']}")
        for t in days[key]['trades']:
            if 'net' in t:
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
                notes.append(f"{t['rule']} · {t['symbol']} · {t['reason']} по {t['exit']:.7g} · {t['net']:+.2f} USDT"+
                             (" (финансирование оценочно)" if t['estimated'] else ""))
    if now >= END:
        if any("net" not in t for d in days.values() for t in d["trades"]):
            notes.append("Неполный итог. Есть сделки без цены выхода, они исключены.")
        state['done'] = True
        notes.append(summary(days))
    if notes:
        return (TITLE+"\n\n" if not state.get('done') else "")+'\n\n'.join(notes)
