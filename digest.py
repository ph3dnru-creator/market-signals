#!/usr/bin/env python3
"""Проверяет рынок и отправляет в Telegram только изменения сигналов."""

import json
import re
import http.client
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from signals import (evaluate, format_event, format_status, load_plan,
                     plan_snapshot, format_plan_change, evaluate_plan,
                     format_plan_entry, rub)
from video_watch import CHANNELS, recent_videos
from video_analysis import analyze_video, plan_proposal, AnalysisError

TOKEN = os.environ.get("TG_TOKEN", "")
CHAT_ID = os.environ.get("TG_CHAT_ID", "")
STATE = Path(os.environ.get("STATE_PATH", str(Path(__file__).parent / "state.json")))
CTX = ssl.create_default_context()
UA = {"User-Agent": "Mozilla/5.0 (market-signals)"}
MSK = ZoneInfo("Europe/Moscow")
VIDEO_REPORTS = Path(__file__).parent / "video_reports.jsonl"
VIDEO_BASELINE = Path(__file__).parent / "video_seen.json"


def http_get(url, tries=3):
    last = None
    for attempt in range(tries):
        try:
            request = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(request, timeout=30, context=CTX) as response:
                return response.read()
        except (urllib.error.URLError, TimeoutError, http.client.HTTPException) as error:
            last = error
            if attempt < tries - 1:
                time.sleep(5 * (attempt + 1))
    raise last


def yahoo(symbol):
    url = "https://query1.finance.yahoo.com/v8/finance/chart/%s?interval=1d&range=1y" % symbol
    data = json.loads(http_get(url))
    result = data["chart"]["result"][0]
    price = float(result["meta"]["regularMarketPrice"])
    closes = [float(x) for x in result["indicators"]["quote"][0]["close"] if x is not None]
    peak = max(closes + [price])
    return price, (price / peak - 1) * 100


def get_crypto():
    url = ("https://api.coingecko.com/api/v3/simple/price"
           "?ids=bitcoin,ethereum&vs_currencies=usd")
    try:
        data = json.loads(http_get(url))
        return float(data["bitcoin"]["usd"]), float(data["ethereum"]["usd"])
    except (urllib.error.URLError, TimeoutError, http.client.HTTPException, KeyError, ValueError):
        btc, _ = yahoo("BTC-USD")
        eth, _ = yahoo("ETH-USD")
        return btc, eth


def cbr_usd():
    root = ET.fromstring(http_get("https://www.cbr.ru/scripts/XML_daily.asp").decode("windows-1251"))
    for currency in root.findall("Valute"):
        if currency.findtext("CharCode") == "USD":
            value = float(currency.findtext("Value").replace(",", "."))
            nominal = float(currency.findtext("Nominal").replace(",", "."))
            raw_date = root.get("Date")
            quoted_at = datetime.strptime(raw_date.replace(".", "/"), "%d/%m/%Y").date()
            if (datetime.now(MSK).date() - quoted_at).days > 7:
                raise ValueError("Курс ЦБ устарел: %s" % quoted_at)
            return value / nominal, root.get("Date")
    raise ValueError("USD not found in CBR XML")


def fetch_quotes():
    btc, eth = get_crypto()
    usd, usd_date = cbr_usd()
    try:
        jpy, _ = yahoo("JPY=X")
    except (urllib.error.URLError, TimeoutError, http.client.HTTPException, KeyError, ValueError):
        data = json.loads(http_get("https://api.frankfurter.app/latest?from=USD&to=JPY"))
        jpy = float(data["rates"]["JPY"])
    try:
        ndx, drawdown = yahoo("%5EIXIC")
    except (urllib.error.URLError, TimeoutError, http.client.HTTPException, KeyError, ValueError):
        ndx = drawdown = None
    return {"btc": btc, "eth": eth, "usd": usd, "usd_date": usd_date,
            "jpy": jpy, "ndx": ndx, "ndx_drawdown": drawdown}


def telegram(method, fields, photo=None, timeout=30):
    import requests
    if not TOKEN or not CHAT_ID:
        raise RuntimeError("Telegram credentials missing")
    files = {"photo": ("capital.png", photo, "image/png")} if photo else None
    try:
        response = requests.post(f"https://api.telegram.org/bot{TOKEN}/{method}",
                                 data=fields, files=files, timeout=(6, timeout))
        data = response.json()
    except (requests.RequestException, ValueError):
        raise RuntimeError("Telegram network error") from None
    if not data.get("ok"):
        raise RuntimeError(f"Telegram {method} failed ({response.status_code})")
    return data["result"]


def telegram_text(message, paper=False, demo=False):
    from html import escape
    lines = message.strip().splitlines()
    result = []
    if demo:
        result.append("<b>🧪 ТЕСТ · ПРИМЕР</b>")
    if not paper and lines:
        lines[0] = lines[0].replace("Капитал · ", "").replace("Капитал: ", "")
        if lines[0][:1].isalnum():
            icon = "💳" if " · до " in lines[0] else "📋"
            lines[0] = icon + " " + lines[0]
        labels = (("Первый транш ", "💼 Сумма: "), ("Вывод · ", "💡 Вывод: "),
                  ("Действие: ", "👉 Действие: "), ("Свободный бюджет: ", "💰 Бюджет: "),
                  ("Срок пересмотра: ", "📅 Пересмотр: "), ("Цена по плану — ", "🎯 Цена по плану: "),
                  ("Возможная покупка на ", "💼 Сумма: "), ("Подготовить ", "💳 Подготовить: "))
        for i, line in enumerate(lines):
            for source, label in labels:
                if line.startswith(source):
                    lines[i] = label + line[len(source):]
                    break
    for index, line in enumerate(lines):
        text = escape(line, quote=False)
        if index == 0 or line.startswith(("🧠 ", "🎯 Цели", "💰 Итог", "💰 После расходов")):
            text = f"<b>{text}</b>"
        elif line.startswith(("https://", "http://")):
            pass
        elif re.match(r"^[^:]{1,28}: ", line):
            label, value = text.split(": ", 1)
            text = f"<b>{label}:</b> {value}"
        elif line.startswith(("Вывод · ", "Первый транш ", "Подготовить ", "Возможная покупка ")):
            text = f"<b>{text}</b>"
        elif index > 1 and not lines[index-1] and (" · " in line or "разборы" in lines[0]):
            text = f"<b>{text}</b>"
        result.append(text)
        if paper and index == 0:
            result.append("<i>СИМУЛЯЦИЯ · без реальных денег</i>\n")
    if not paper and len("\n".join(lines).encode("utf-16-le")) > 8180:
        return escape(message, quote=False)
    return "\n".join(result)


def result_card(message, demo=False):
    """Draw only stated values. No invented price series or leveraged returns."""
    from PIL import Image, ImageDraw, ImageFont
    from io import BytesIO
    lines = message.splitlines()
    if not lines or not lines[0].endswith("· Шорт закрыт"):
        return None
    pair = lines[0].split()[1]
    values = {s.split(" ", 1)[1].split(": ", 1)[0]: s.split(": ", 1)[1]
              for s in lines[1:] if ": " in s and " " in s}
    pnl = values["Итог"]
    color = "#57edb7" if pnl.startswith("+") else "#ff8392"
    img = Image.new("RGB", (1080, 660), "#0b1321")
    draw = ImageDraw.Draw(img)
    def write(x, y, value, size, fill="#f3f6ff", bold=False, width=940):
        root = "/usr/share/fonts/truetype/dejavu/DejaVuSans"
        path = root + ("-Bold.ttf" if bold else ".ttf")
        if not Path(path).exists():
            path = "/System/Library/Fonts/Supplemental/Arial" + (" Bold.ttf" if bold else ".ttf")
        font = ImageFont.truetype(path, size)
        while draw.textlength(value, font) > width and size > 20:
            size -= 2
            font = ImageFont.truetype(path, size)
        draw.text((x,y), value, font=font, fill=fill, anchor="lt")
    muted = "#afc0d8"
    draw.rounded_rectangle((62,49,80,87), radius=8, fill=color)
    write(100,56,"КАПИТАЛ",32,bold=True)
    tag = "ТЕСТ  /  СИМУЛЯЦИЯ" if demo else "СИМУЛЯЦИЯ"
    write(610,56,tag,31,muted,True,410)
    write(60,144,pair,61,bold=True,width=565)
    write(656,160,"ШОРТ ЗАКРЫТ",37,muted,True,360)
    write(56,240,pnl,96,color,True)
    write(63,353,"После расходов  ·  " + values["К объёму позиции"] + " к объёму позиции",34,muted)
    draw.rounded_rectangle((54,428,1026,600),radius=30,fill="#18263a")
    exit_key = "Последний выход" if "Последний выход" in values else "Выход"
    for x, label in [(90,"Вход"),(380,exit_key),(705,"Причина")]:
        write(x,464,label,30,muted,width=290)
        write(x,521,values[label],39,bold=True,width=268)
    buf = BytesIO()
    img.save(buf,format="PNG")
    return buf.getvalue()


def send(message, *, paper=False, demo=False, silent=False):
    fields = {"chat_id":CHAT_ID, "parse_mode":"HTML", "disable_web_page_preview":"true",
              "disable_notification": "true" if silent else "false"}
    body = telegram_text(message, paper, demo)
    if paper:
        buttons = [[{"text":"📂 Позиции", "callback_data":"cap:open"},
                    {"text":"📊 Статистика", "callback_data":"cap:stats"}],
                   [{"text":"🧠 Стратегии", "callback_data":"cap:rules"}]]
        pair = re.search(r"^\S+ ([A-Z0-9]+)/USDT ·", message)
        if pair:
            buttons[1].append({"text":"📈 График", "url":
                "https://www.tradingview.com/chart/?symbol=BINGX%3A"+pair[1]+"USDT.P"})
        fields["reply_markup"] = json.dumps({"inline_keyboard":buttons})
        if len(body.encode("utf-16-le")) < 2000:
            try:
                card = result_card(message, demo)
            except Exception as error:
                print("Capital card rendering failed",type(error).__name__,flush=True)
                card = None
            if card:
                # The photo already shows prices and P&L. Keep the caption short.
                lines = message.splitlines()
                fields["caption"] = telegram_text("\n".join([lines[0], lines[1], *lines[6:]]), True, demo)
                try:
                    return telegram("sendPhoto",fields,card)
                except RuntimeError as error:
                    if str(error) != "Telegram sendPhoto failed (400)":
                        raise
                    fields.pop("caption")
                    print("Capital photo rejected, delivering as text",flush=True)
    fields["text"] = body
    return telegram("sendMessage",fields)


def menu_text(action, snapshot):
    import capital_short as paper
    days = snapshot.get("days", {})
    if action == "cap:stats":
        return paper.summary(days, final=bool(snapshot.get("done")))
    if action == "cap:rules":
        return ("🧠 Стратегии шорта\n\n"
                "A · Рост от 5% за сутки при слабом BTC. Цель −10%.\n\n"
                "B · Как A, но нужен откат за 4 часа. Выход по стопу или в конце суток.\n\n"
                "C · Рост от 15%, всплеск оборота и пробой минимума.\n\n"
                "D · Часть сделок C со снижением сборов. Второй раз не считается.\n\n"
                "E · На всплеске цена растёт, открытый интерес падает. Плечо 10×.\n\n"
                "F · Шорт ETH после отбоя от средней. Плечо 10×, три цели.")
    if action == "cap:open":
        trades = [t for d in days.values() for t in d["trades"] if "net" not in t]
        lines = ["📂 Открытые шорты"]
        for t in trades:
            left = t["amount"]*(3-len(t.get("parts", [])))/3
            lines.append(f"{t['symbol']} · {t['rule']}\nВход: {t['price']:.7g}  ·  Осталось {left:.2f} USDT" +
                         ("\n⚠️ Нет цены выхода" if t.get('unpriced') else ""))
        if not trades:
            lines.append("Открытых позиций нет.")
        return "\n\n".join(lines)
    raise ValueError("Unknown menu action")


def handle_button(query):
    if (str(query.get("from",{}).get("id")) != CHAT_ID or
            str(query.get("message",{}).get("chat",{}).get("id")) != CHAT_ID or
            query.get("data") not in {"cap:stats","cap:open","cap:rules"}):
        return
    telegram("answerCallbackQuery", {"callback_query_id":query["id"]}, timeout=5)
    snapshot = load_state().get("paper_20261228", {})
    reply = menu_text(query["data"],snapshot)
    if snapshot.get("updated") and query["data"] != "cap:rules":
        reply += "\n\n🕒 Данные на " + snapshot["updated"]
    send(reply, paper=True, silent=True)


def buttons_until(deadline):
    # Leave the volume free before the next hourly cron invocation.
    offset = 0
    while time.time() < deadline - 10:
        wait = min(25, int(deadline - time.time())-9)
        try:
            updates = telegram("getUpdates", {"offset":offset,"timeout":wait,
                               "allowed_updates":'["callback_query"]'}, timeout=wait+5)
            for item in updates:
                offset = item["update_id"]+1
                if "callback_query" in item:
                    handle_button(item["callback_query"])
        except Exception as error:
            print("Capital menu error",type(error).__name__,flush=True)
            time.sleep(5)


def load_state():
    if not STATE.exists() or STATE.stat().st_size == 0:
        return {"version": 2, "statuses": {}, "error_alerted": False}
    data = json.loads(STATE.read_text(encoding="utf-8"))
    if data.get("version") != 2:
        # Миграция старого fired/near1: первый новый прогон фиксирует базу без спама.
        return {"version": 2, "statuses": {}, "error_alerted": False}
    return data


def save_state(state):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    temp = STATE.with_name(STATE.name + ".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, STATE)


def send_video_reports(state):
    """Deliver each reviewed video once, retaining progress across cron runs."""
    if not VIDEO_REPORTS.exists():
        return 0
    sent = set(state.get("video_report_ids", []))
    count = 0
    for line in VIDEO_REPORTS.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        report = json.loads(line)
        if report.get("members"):
            continue
        video_id = report["id"]
        if video_id in sent:
            continue
        message = report["message"]
        if not isinstance(message, str) or len(message) > 4000:
            raise ValueError("Invalid video report message for %s" % video_id)
        send(message)
        sent.add(video_id)
        state["video_report_ids"] = sorted(sent)
        save_state(state)
        count += 1
    return count


def check_new_videos(state, now, plan=None):
    """Discover, recover old link-only notifications, analyze and deliver once daily."""
    today = now.date().isoformat()
    delivery_only = state.get("last_video_check") == today
    if now.hour < 9 or (delivery_only and (not plan or state.get("last_video_digest") == today)):
        return 0
    baseline = json.loads(VIDEO_BASELINE.read_text(encoding="utf-8"))
    state.setdefault("video_seen", baseline)
    pending = state.setdefault("video_pending", {})
    sent = set(state.get("video_report_ids", []))
    reviewed = set(state.get("video_reviewed_ids", [])) if plan else sent
    completed = sent | reviewed
    # Old code marked link-only notices as seen. They still need a real report.
    for handle, ids in state["video_seen"].items():
        if handle not in CHANNELS:
            continue
        for video_id in ids:
            if video_id not in baseline.get(handle, []) and video_id not in completed and video_id not in state.get("video_restricted", {}):
                pending.setdefault(video_id, {"id": video_id, "channel": CHANNELS[handle]})
    discovery_failed = False
    for handle in (() if delivery_only else CHANNELS):
        try:
            videos = recent_videos(handle)
        except Exception:
            discovery_failed = True
            print("Video discovery failed for @" + handle, file=sys.stderr)
            continue
        known = set(state["video_seen"].get(handle, []))
        for video in reversed(videos):
            if video["id"] in state.get("video_restricted", {}):
                del state["video_restricted"][video["id"]]
                if video["id"] not in completed:
                    pending[video["id"]] = video
            if video["id"] in pending:
                pending[video["id"]].update(video)
            if video["id"] not in known and video["id"] not in completed:
                pending.setdefault(video["id"], video)
                state["video_seen"].setdefault(handle, []).append(video["id"])
                known.add(video["id"])
    prepared = {}
    if plan and not plan.get("decisions_only") and VIDEO_REPORTS.exists():
        for line in VIDEO_REPORTS.read_text().splitlines():
            if line.strip():
                report = json.loads(line)
                if not report.get("members") and report.get("plan_version") == plan["version"] and report["id"] not in completed:
                    prepared[report["id"]] = report["message"]
                    pending.setdefault(report["id"], {"id": report["id"]})
    if delivery_only and not prepared:
        return 0
    # Attempts, including failures, are daily. Pending items survive until delivered.
    state["last_video_check"] = today
    save_state(state)
    count = 0
    failed = discovery_failed
    failures = {k:v for k,v in state.get("video_failures", {}).items() if k in pending}
    items = list(pending.items())
    summaries = []
    if plan:
        # Retry failed videos in rotation, reserving slots for new uploads.
        ordered = dict(reversed(items))
        fresh = [i for i in ordered if i not in state.get("video_failures", {})]
        ids = list(dict.fromkeys([*prepared, *fresh[:3], *pending]))
        items = [(i, pending[i]) for i in (list(prepared) if prepared else ids[:6])]
    for video_id, video in items:
        if video_id in completed:
            del pending[video_id]
            continue
        if video_id in prepared:
            summaries.append((video_id, prepared[video_id]))
            continue
        try:
            message = analyze_video(video, STATE.parent / "video_analysis")
            proposal = plan_proposal(video, STATE.parent / "video_analysis", plan) if plan else None
        except Exception as error:
            failed = True
            code = ("api_credits_exhausted" if isinstance(error, AnalysisError) and str(error) == "OpenAI API credits exhausted" else "youtube_text_unavailable" if isinstance(error, AnalysisError) and str(error) in ("YouTube captions and audio unavailable", "Complete transcript unavailable") else "analysis_failed")
            failures[video_id] = {"stage": "analysis", "code": code, "date": today}
            print("Video report pending: %s; stage=analysis; code=%s" % (video_id, code), file=sys.stderr)
            # Rotate failed items behind the oldest retries.
            pending[video_id] = pending.pop(video_id)
            if code == "api_credits_exhausted":
                break
            continue
        if plan:
            keys = set(state.get("plan_proposal_keys", []))
            proposal_key = (plan['version'] + ':' + proposal[0]) if proposal else None
            if not proposal or proposal_key in keys:
                if plan.get("decisions_only"):
                    reviewed.add(video_id)
                    state["video_reviewed_ids"] = sorted(reviewed)
                    del pending[video_id]
                    save_state(state)
                    continue
                cache = STATE.parent / "video_analysis" / (video_id + ".json")
                if cache.exists():
                    report = json.loads(cache.read_text())["report"]
                    fact = re.sub(r"^\s*(?:\[1\]|1[.)])\s*", "", report["facts"])
                    fact = re.split(r"\s+(?:\[2\]|2[.)])\s+", fact, maxsplit=1)[0]
                    if len(fact) > 250:
                        fact = fact[:245].rsplit(" ", 1)[0] + "…"
                    action = report["strategy"].replace("balance_pending", "ждём сверки баланса")
                    if len(action) > 280:
                        action = action[:275].rsplit(" ", 1)[0] + "…"
                    short = (report["title"][:90] + "\n" + fact +
                             "\nВывод · " + action +
                             "\nhttps://youtu.be/" + video_id + "\n" + report["sources"][0])
                else:
                    short = message[:470]
                summaries.append((video_id, short))
                continue
            message = proposal[1]
        try:
            send(message)
        except Exception:
            failed = True
            failures[video_id] = {"stage": "delivery", "code": "telegram_failed", "date": today}
            print("Video report pending: %s; stage=delivery; code=telegram_failed" % video_id, file=sys.stderr)
            continue
        if plan:
            keys.add(proposal_key)
            state["plan_proposal_keys"] = sorted(keys)
            reviewed.add(video_id)
            state["video_reviewed_ids"] = sorted(reviewed)
        else:
            sent.add(video_id)
            state["video_report_ids"] = sorted(sent)
        del pending[video_id]
        save_state(state)
        count += 1
    if summaries:
        digest_text = "📺 Капитал · разборы за " + now.strftime("%d.%m") + "\n\n"
        included = []
        for vid, short in summaries:
            if len((digest_text + short).encode("utf-16-le")) > 7900:
                break
            digest_text += short + "\n\n"
            included.append(vid)
        if included:
            send(digest_text.strip())
            for vid in included:
                reviewed.add(vid)
                del pending[vid]
            state["last_video_digest"] = today
            count += len(included)
            state["video_reviewed_ids"] = sorted(reviewed)
            save_state(state)
    state["video_failures"] = {k:v for k,v in failures.items() if k in pending}
    print("Queue remaining", len(pending), "restricted", len(state.get("video_restricted", {})))
    if plan:
        state["video_stalls"] = state.get("video_stalls", 0) + 1 if failed and not count else 0
        if not plan.get("decisions_only") and state["video_stalls"] >= 2 and not state.get("video_error_alerted"):
            send("Капитал · два дня без готовых разборов из-за ошибок. В очереди: " + str(len(pending)) + ". Этап: " + ", ".join(sorted({v["code"] for v in failures.values()} or {"обнаружение каналов"})))
            state["video_error_alerted"] = True
    if failed and not state.get("video_error_alerted") and not plan:
        reason = ("Не настроен OPENAI_API_KEY в Railway." if not os.environ.get("OPENAI_API_KEY")
                  else "YouTube не предоставил текст или аудио для разбора." if failures and all(f["code"] == "youtube_text_unavailable" for f in failures.values())
                  else "Готовый отчёт не удалось отправить в Telegram." if failures and all(f["stage"] == "delivery" for f in failures.values())
                  else "Не удалось завершить разбор или обнаружить новые видео; этапы сбоя записаны в журнал.")
        send("⚙️ Капитал: сбой автоматического разбора видео. " + reason +
             " Видео сохранены в очереди; повтор — при следующей ежедневной проверке.")
        state["video_error_alerted"] = True
    elif not failed:
        state["video_error_alerted"] = False
    save_state(state)
    return count


def fetch_plan_quotes(plan):
    quotes = {}
    if not plan["broker_ready"]:
        return quotes
    for row in plan["rows"]:
        if not row.get("symbol"):
            continue
        try:
            symbol = urllib.parse.quote(row["symbol"], safe="")
            result = json.loads(http_get("https://query1.finance.yahoo.com/v8/finance/chart/" + symbol + "?interval=1d&range=5d"))["chart"]["result"][0]
            meta = result["meta"]
            quotes[row["id"]] = {"price": float(meta["regularMarketPrice"]),
                                  "timestamp": float(meta["regularMarketTime"]),
                                  "currency": meta["currency"]}
        except Exception as error:
            print("Plan quote unavailable: %s; %s" % (row["id"], type(error).__name__), file=sys.stderr)
    return quotes


def run_plan(state, plan, now):
    """One daily run; only persisted action changes can reach Telegram."""
    if now.hour < 9:
        return
    # A published catch-up groups many reviews into one Telegram receipt.
    if not plan.get("decisions_only") and state.get("video_pending") and VIDEO_REPORTS.exists():
        for line in VIDEO_REPORTS.read_text().splitlines():
            if not line.strip():
                continue
            batch = json.loads(line)
            if not batch.get("members") or batch.get("plan_version") != plan["version"]:
                continue
            if batch["id"] in state.get("video_report_ids", []):
                continue
            members = set(batch["members"])
            if not members.intersection(state["video_pending"]):
                continue
            send(batch["message"])
            state.setdefault("video_report_ids", []).append(batch["id"])
            state["video_reviewed_ids"] = sorted(set(state.get("video_reviewed_ids", [])) | members)
            for vid in members:
                state["video_pending"].pop(vid, None)
                state.get("video_failures", {}).pop(vid, None)
            for vid in batch.get("restricted", []):
                if vid in state["video_pending"]:
                    state.setdefault("video_restricted", {})[vid] = state["video_pending"].pop(vid)
                    state.get("video_failures", {}).pop(vid, None)
            save_state(state)
            print("Archive delivered", len(members), "pending", len(state["video_pending"]), flush=True)
    if state.get("last_plan_check") == now.date().isoformat() and state.get("plan_snapshot") == plan_snapshot(plan):
        if state.get("last_video_check") == now.date().isoformat() and state.get("video_release") != plan["version"]:
            delivered = check_new_videos(state, now, plan=plan)
            state["video_release"] = plan["version"]
            save_state(state)
            print("Video notifications delivered: %s" % delivered)
        return
    message = format_plan_change(plan, state.get("plan_snapshot"))
    if message:
        send(message)
        state["plan_snapshot"] = plan_snapshot(plan)
        save_state(state)
    keys = set(state.get("plan_notification_keys", []))
    quotes = fetch_plan_quotes(plan)
    statuses, entries = evaluate_plan(plan, quotes, state.get("plan_statuses", {}), now)
    for entry in entries:
        key = plan["version"] + ':' + entry["id"] + ':entry'
        if key not in keys:
            send(format_plan_entry(entry))
            keys.add(key)
            state["plan_notification_keys"] = sorted(keys)
            save_state(state)
    for obligation in plan["obligations"]:
        days = (datetime.fromisoformat(obligation["due"]).date() - now.date()).days
        key = obligation["id"] + ':prepare'
        if not obligation["paid"] and 0 <= days <= obligation["remind_days"] and key not in keys:
            due = datetime.fromisoformat(obligation["due"])
            send(f"{obligation['asset']} · до {due:%d.%m.%Y}\n\n"
                 f"Подготовить {rub(obligation['amount_rub'])} из резерва. "
                 "Это сумма после налогов и комиссий.")
            keys.add(key)
            state["plan_notification_keys"] = sorted(keys)
            save_state(state)
    for event in plan.get("events", []):
        if "remind_days" not in event:
            continue
        due = datetime.strptime(event["date"], "%d.%m.%Y").date()
        key = event["title"] + ":" + event["date"]
        if 0 <= (due - now.date()).days <= event["remind_days"] and key not in keys:
            send(f"{event['title']} · {event['date']}\n\n{event['action']}")
            keys.add(key)
            state["plan_notification_keys"] = sorted(keys)
            save_state(state)
    review = datetime.fromisoformat(plan["review_by"]).date()
    if now.date() > review and "Пересмотр:" + review.strftime("%d.%m.%Y") not in keys and plan["version"] + ':expired' not in keys:
        send("Капитал · срок плана истёк\n\nНе выставлять заявки по старым ценам до пересмотра бюджета.")
        keys.add(plan["version"] + ':expired')
    state["plan_notification_keys"] = sorted(keys)
    state["plan_statuses"] = statuses
    save_state(state)
    # Keep research internal unless it changes an actionable decision.
    delivered = check_new_videos(state, now, plan=plan)
    print("Video notifications delivered: %s" % delivered)
    state["video_release"] = plan["version"]
    state["last_plan_check"] = now.date().isoformat()
    state["last_success"] = now.isoformat()
    state["error_alerted"] = False
    state["consecutive_failures"] = 0
    save_state(state)
    print("OK: plan-only daily check; quotes=%d; proposals processed" % len(quotes))


def paper_run(state):
    import capital_short as paper
    from copy import deepcopy

    key = "paper_20261228"
    snapshot = deepcopy(state.get(key, {}))
    if snapshot.get('done') and not snapshot.get('pending'):
        return
    try:
        if not snapshot.get("pending"):
            message = paper.tick(snapshot, paper.Market(http_get), int(time.time()*1000))
            if message:
                snapshot["pending"] = message.split("\f")
            snapshot["updated"] = datetime.now(MSK).strftime("%d.%m · %H:%M МСК")
            if snapshot != state.get(key, {}):
                state[key] = snapshot
                save_state(state)
        if isinstance(snapshot.get("pending"), str):
            snapshot["pending"] = [snapshot["pending"]]
        while snapshot.get("pending"):
            send(snapshot["pending"][0], paper=True)
            snapshot["pending"].pop(0)
            if not snapshot["pending"]:
                snapshot.pop("pending")
            state[key] = snapshot
            save_state(state)
            print("Capital Short: paper report delivered", flush=True)
            if snapshot.get("pending"):
                time.sleep(1.2)
    except Exception as error:
        print("Capital Short: simulation check failed", type(error).__name__, file=sys.stderr)


def preview_notifications(state):
    """Explicit, single-use preview on the owner's existing private bot."""
    import capital_short as paper
    request = os.getenv("CAPITAL_PREVIEW_UNTIL", "")
    if not request.isdigit() or not 0 < int(request)-time.time() <= 3600:
        return False
    if not CHAT_ID.isdigit() or state.get("preview_sent") == request:
        return False
    state["preview_sent"] = request
    save_state(state)
    trade = dict(rule="C", symbol="CETUS-USDT", price=.01706, amount=15,
                 ratio=5.3, change=.302, start=paper.START+2*paper.DAY+5*paper.HOUR+50*60000)
    win = dict(trade, net=2.20, exit=.014501, reason="цель", hour=trade["start"]+255*60000)
    loss = dict(trade, net=-2.30, exit=.019619, reason="стоп", hour=trade["start"]+80*60000)
    examples = [paper.opened(trade,trade["start"]), paper.closed(win), paper.closed(loss),
                "📋 Пример изменения плана\n\n🏷 Актив: Пример\n💵 Лимит: 100 ₽\n📦 Объём: 10 лотов по 1 акции\n💼 Сумма: 1 000 ₽\n\nЗаявка не выставлена. Это проверка оформления."]
    for index, example in enumerate(examples):
        reply = send(example, paper=index<3, demo=True, silent=index>0)
        print("Capital preview",index+1,"photo" if reply.get("photo") else "text",
              "accepted",reply["message_id"],flush=True)
        time.sleep(1.2)
    return True


def main():
    state = load_state()
    if os.getenv("RAILWAY_SERVICE_NAME") == "market-signals":
        try:
            if preview_notifications(state):
                return
        except Exception as error:
            print("Capital preview failed", type(error).__name__, flush=True)
    plan = load_plan()
    if plan is not None:
        if os.environ.get("RAILWAY_SERVICE_NAME") == "market-signals" and TOKEN and CHAT_ID:
            paper_run(state)
        run_plan(state, plan, datetime.now(MSK))
        return
    video_reports_sent = send_video_reports(state)
    new_videos = check_new_videos(state, datetime.now(MSK))
    quotes = fetch_quotes()
    now = datetime.now(MSK)
    statuses, events = evaluate(quotes, state.get("statuses", {}))
    first_run = not state.get("statuses")
    if os.environ.get("SEND_STATUS") == "1":
        send(format_status(quotes, statuses, now))
    if not first_run:
        for event in events:
            message = format_event(event, now)
            if message:
                send(message)
            # После отправки фиксируем переход по одному: повторный запуск
            # продолжит остальные события, не рассылая уже учтённые.
            state["statuses"][event["key"]] = event["status"]
            save_state(state)
    state["statuses"] = statuses
    state["last_success"] = now.isoformat()
    state["error_alerted"] = False
    state["consecutive_failures"] = 0
    save_state(state)
    print("OK: проверено %s; новых событий %d; новых видео %d; разборов видео %d" %
          (now.isoformat(), 0 if first_run else len(events), new_videos, video_reports_sent))


def record_failure():
    state = load_state()
    state["consecutive_failures"] = state.get("consecutive_failures", 0) + 1
    save_state(state)
    # Technical diagnostics remain in Railway logs. They are not portfolio changes.
    try:
        if load_plan() is not None:
            return
    except Exception:
        print("FAIL: plan configuration invalid; trading notifications disabled", file=sys.stderr)
        return
    if state["consecutive_failures"] >= 3 and not state.get("error_alerted") and TOKEN and CHAT_ID:
        send("⚠️ Капитал: проверка рынка временно недоступна\n\n"
             "Три запуска подряд завершились ошибкой. Последние данные могут быть устаревшими.\n\n"
             "Действие: не совершать сделки по старым сигналам бота.\n"
             "Повторная проверка — при следующем запуске; повторных предупреждений во время этого сбоя не будет.")
        state["error_alerted"] = True
        save_state(state)


if __name__ == "__main__":
    deadline = (int(time.time())//3600 + 1)*3600 - 20
    try:
        main()
        if os.getenv("RAILWAY_SERVICE_NAME") == "market-signals" and TOKEN and CHAT_ID:
            buttons_until(deadline)
    except Exception as error:
        # Do not expose URLs, credentials or raw provider error text.
        print("FAIL: %s" % type(error).__name__, file=sys.stderr)
        try:
            record_failure()
        except Exception as alert_error:
            print("FAIL alert: %s" % type(alert_error).__name__, file=sys.stderr)
        sys.exit(1)
