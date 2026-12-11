import os
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo
import requests
import yfinance as yf
from google import genai

FF_CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.xml"

RSS_FEEDS = [
    "https://www.fxempire.com/api/v1/en/articles/rss/news",
    "https://www.dailyforex.com/rss/forexnews.xml",
    "https://www.myfxbook.com/rss/latest-forex-news",
    "https://feeds.finance.yahoo.com/rss/2.0/headline?s=EURUSD=X,GBPUSD=X,AUDUSD=X&region=US&lang=en-US",
]

DEFAULT_MODEL = "gemini-3.8-flash"
FALLBACK_MODELS = ["gemini-3.8-flash", "gemini-4-hydrogen", "gemini-3.6-flash", "gemini-3.5-flash-lite"]

MACRO_KEYWORDS = ("fomc", "cpi", "inflation", "nfp", "non-farm", "rate", "powell", "ecb", "boe", "rba")


def validate_secrets() -> None:
    for var in ("GEMINI_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        if not os.environ.get(var, "").strip():
            raise RuntimeError(f"Missing or empty GitHub Secret: {var}")


def detect_session_mode() -> str | None:
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        ist_hour = datetime.now(ZoneInfo("Asia/Kolkata")).hour
        return "NY_CLOSE" if (ist_hour >= 21 or ist_hour < 6) else "LONDON_OPEN"

    london_now = datetime.now(ZoneInfo("Europe/London"))
    if london_now.weekday() < 5 and london_now.hour == 8 and london_now.minute < 30:
        return "LONDON_OPEN"

    ny_now = datetime.now(ZoneInfo("America/New_York"))
    if ny_now.weekday() < 5 and ny_now.hour == 17 and ny_now.minute < 30:
        return "NY_CLOSE"

    return None


def et_to_ist_label(date_str: str, time_et: str) -> str:
    try:
        dt_et = datetime.strptime(f"{date_str} {time_et.lower()}", "%m-%d-%Y %I:%M%p").replace(
            tzinfo=ZoneInfo("America/New_York")
        )
        return dt_et.astimezone(ZoneInfo("Asia/Kolkata")).strftime("%I:%M %p IST")
    except Exception:
        return f"{time_et} ET"


def get_forexfactory_events(mode: str) -> str:
    ny_now = datetime.now(ZoneInfo("America/New_York"))
    today_str = ny_now.strftime("%m-%d-%Y")
    yesterday_str = (ny_now - timedelta(days=1)).strftime("%m-%d-%Y")
    tomorrow_str = (ny_now + timedelta(days=1)).strftime("%m-%d-%Y")

    primary_lines = []
    secondary_lines = []
    try:
        r = requests.get(FF_CALENDAR_URL, timeout=12, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        root = ET.fromstring(r.content)
        for ev in root.findall(".//event"):
            country = (ev.findtext("country") or "").strip()
            impact = (ev.findtext("impact") or "").strip()
            date_val = (ev.findtext("date") or "").strip()
            title = (ev.findtext("title") or "").strip()
            time_et = (ev.findtext("time") or "").strip()
            actual = (ev.findtext("actual") or "—").strip()
            forecast = (ev.findtext("forecast") or "—").strip()
            previous = (ev.findtext("previous") or "—").strip()
            is_macro = any(k in title.lower() for k in MACRO_KEYWORDS)

            if country in ("USD", "EUR", "GBP", "AUD") and (impact == "High" or is_macro):
                ist_lbl = et_to_ist_label(date_val, time_et)
                tag = "RED" if impact == "High" else "MACRO"
                if date_val == today_str:
                    primary_lines.append(
                        f"[{tag}] {country} | {title} @ {ist_lbl} (Act: {actual}, Fcst: {forecast}, Prev: {previous})"
                    )
                elif mode == "LONDON_OPEN" and date_val == yesterday_str and impact == "High" and is_macro:
                    secondary_lines.append(f"Yesterday {country}: {title} (Act: {actual}, Fcst: {forecast})")
                elif mode == "NY_CLOSE" and date_val == tomorrow_str:
                    secondary_lines.append(f"Tomorrow [{tag}] {country}: {title} @ {ist_lbl}")
    except Exception as exc:
        print(f"ForexFactory fetch warning: {exc}")

    sec_label = "RECENT FOMC/CPI CARRYOVER" if mode == "LONDON_OPEN" else "TOMORROW'S UPCOMING NEWS"
    return (
        "TODAY EVENTS:\n" + ("\n".join(primary_lines) if primary_lines else "None")
        + f"\n\n{sec_label}:\n" + ("\n".join(secondary_lines) if secondary_lines else "None")
    )


def get_live_headlines(limit: int = 12) -> str:
    items = []
    seen = set()
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; ForexBriefBot/1.0; +https://github.com)",
        "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    }
    for url in RSS_FEEDS:
        try:
            r = requests.get(url, timeout=10, headers=headers)
            r.raise_for_status()
            root = ET.fromstring(r.content)
            for item in root.findall(".//item")[:5]:
                title = re.sub(r"\s+", " ", (item.findtext("title") or "")).strip()
                if title and title.lower() not in seen:
                    seen.add(title.lower())
                    items.append(f"- {title}")
                if len(items) >= limit:
                    break
        except Exception as exc:
            print(f"RSS info ({url}): {exc}")
        if len(items) >= limit:
            break
    return "\n".join(items) or "No live RSS headlines available."


def get_pair_metrics(ticker: str, decimals: int) -> str:
    try:
        df = yf.download(ticker, period="3d", interval="15m", progress=False, auto_adjust=False)
        if df.empty:
            return "Price/volume data unavailable."
        if hasattr(df.columns, "levels"):
            df.columns = df.columns.get_level_values(0)

        df_utc = df.tz_convert("UTC") if df.index.tz is not None else df.tz_localize("UTC")
        ny_now = datetime.now(ZoneInfo("America/New_York"))
        df_ny = df_utc.tz_convert("America/New_York")
        today_ny = ny_now.date()
        yday_ny = today_ny - timedelta(days=1)

        today_bars = df_ny[df_ny.index.date == today_ny]
        yday_bars = df_ny[df_ny.index.date == yday_ny]

        today_utc = datetime.now(ZoneInfo("UTC")).date()
        asia_bars = df_utc[
            (df_utc.index.date == today_utc)
            & (df_utc.index.time >= time(0, 0))
            & (df_utc.index.time < time(8, 0))
        ]

        fmt = f"{{:.{decimals}f}}"
        last_px = float(df_ny["Close"].iloc[-1])

        day_hi = float(today_bars["High"].max()) if not today_bars.empty else float(df_ny["High"].tail(32).max())
        day_lo = float(today_bars["Low"].min()) if not today_bars.empty else float(df_ny["Low"].tail(32).min())
        asia_hi = float(asia_bars["High"].max()) if not asia_bars.empty else day_hi
        asia_lo = float(asia_bars["Low"].min()) if not asia_bars.empty else day_lo
        pdh = float(yday_bars["High"].max()) if not yday_bars.empty else day_hi
        pdl = float(yday_bars["Low"].min()) if not yday_bars.empty else day_lo

        def candle_tilt(sub_df) -> tuple[str, int, int]:
            if sub_df.empty:
                return "Flat", 50, 50
            opens = sub_df["Open"]
            closes = sub_df["Close"]
            vols = sub_df["Volume"] if "Volume" in sub_df.columns else None
            if vols is not None and float(vols.sum()) > 0:
                buy_v = float(vols[closes >= opens].sum())
                sell_v = float(vols[closes < opens].sum())
                tot = max(buy_v + sell_v, 1e-9)
                buy_pct = round((buy_v / tot) * 100)
            else:
                green = int((closes >= opens).sum())
                total = max(len(sub_df), 1)
                buy_pct = round((green / total) * 100)
            sell_pct = 100 - buy_pct
            tilt = "Buyers" if buy_pct >= 55 else ("Sellers" if sell_pct >= 55 else "Balanced")
            return tilt, buy_pct, sell_pct

        y_tilt, _, _ = candle_tilt(yday_bars)
        t_tilt, t_buy, t_sell = candle_tilt(today_bars if not today_bars.empty else asia_bars)

        return (
            f"Close/Spot={fmt.format(last_px)} | Today H/L={fmt.format(day_hi)}/{fmt.format(day_lo)} | "
            f"Asia H/L={fmt.format(asia_hi)}/{fmt.format(asia_lo)} | PDH/PDL={fmt.format(pdh)}/{fmt.format(pdl)} | "
            f"YdayTilt={y_tilt} | TodayTilt={t_tilt} (Buy {t_buy}% / Sell {t_sell}%)"
        )
    except Exception as exc:
        return f"Metrics warning: {exc}"


def sanitize_telegram_html(text: str, max_len: int = 3900) -> str:
    # Convert markdown bold/backticks to Telegram HTML safely
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", text)
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.MULTILINE)

    # Escape all angle brackets, then restore only valid Telegram HTML tags
    text = text.replace("<", "&lt;").replace(">", "&gt;")
    allowed = ("b", "i", "code", "blockquote")
    for tag in allowed:
        text = re.sub(rf"&lt;{tag}&gt;", f"<{tag}>", text, flags=re.IGNORECASE)
        text = re.sub(rf"&lt;/{tag}&gt;", f"</{tag}>", text, flags=re.IGNORECASE)

    # Truncate cleanly on a line boundary before balancing tags
    if len(text) > max_len:
        text = text[:max_len].rsplit("\n", 1)[0]

    # Balance every allowed tag so Telegram never throws "Can't find end tag"
    stack = []
    out = []
    for token in re.split(r"(</?(?:b|i|code|blockquote)>)", text):
        if not token:
            continue
        low = token.lower()
        if low in ("<b>", "<i>", "<code>", "<blockquote>"):
            tag = low[1:-1]
            # Avoid nesting identical tags (e.g. <code> inside <code>)
            if tag not in stack:
                stack.append(tag)
                out.append(f"<{tag}>")
        elif low in ("</b>", "</i>", "</code>", "</blockquote>"):
            tag = low[2:-1]
            if stack and stack[-1] == tag:
                stack.pop()
                out.append(f"</{tag}>")
        else:
            out.append(token)

    while stack:
        out.append(f"</{stack.pop()}>")

    return "".join(out).strip()


def build_forex_brief(mode: str, calendar_text: str, headlines: str, eur_m: str, gbp_m: str, aud_m: str) -> str:
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"].strip())
    ist_now = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%a, %d %b %Y • %I:%M %p IST")

    if mode == "NY_CLOSE":
        title_line = "<b>🇺🇸 NY SESSION CLOSE WRAP</b>"
        focus_note = (
            "Summarize what actually happened across London + NY today: which highs/lows were swept, "
            "who won the day (Buyers vs Sellers), what news moved price, and what carries into tomorrow."
        )
        news_header = "<b>📰 TODAY'S NEWS IMPACT &amp; TOMORROW'S RADAR</b>"
    else:
        title_line = "<b>🇬🇧 LONDON OPEN BRIEF</b>"
        focus_note = (
            "Prepare the trader for London Open: flag RED/FOMC/CPI news per pair, compare Yesterday vs Today "
            "volume tilt, Buyers vs Sellers strength, and where Big Money liquidity pools sit."
        )
        news_header = "<b>📰 NEWS BY PAIR (RED / FOMC / CPI)</b>"

    prompt = f"""You are a straight-talking intraday FX assistant ({ist_now}).
{focus_note}
Keep wording simple, clear, and readable (no Wall Street jargon). Keep the total response under 2,600 characters.

INPUT DATA:
[FOREXFACTORY & FOMC/CPI]
{calendar_text}

[HEADLINES]
{headlines}

[PAIR METRICS]
- EURUSD: {eur_m}
- GBPUSD: {gbp_m}
- AUDUSD: {aud_m}

STRICT FORMAT RULES:
- Use ONLY <b>, <code>, and <blockquote> HTML tags. Never use backticks (`) or markdown (**).
- Put ------ on its own line with a blank line above and below between EVERY section.
- Separate news strictly by pair: EURUSD, GBPUSD, AUDUSD (explicitly call out FOMC/CPI/RED if present or "None").
- Include Yesterday vs Today volume tilt, Buyers vs Sellers strength, and Big Money / institutional levels.
- Put OVERALL MARKET CONDITION as the very last section.

TEMPLATE:
{title_line}
<code>{ist_now}</code>

------

{news_header}
• <b>EURUSD:</b> [Yes/No + details]
• <b>GBPUSD:</b> [Yes/No + details]
• <b>AUDUSD:</b> [Yes/No + details]

------

<b>📊 EURUSD</b>
• <b>Volume Tilt:</b> [Yday] → [Today]
• <b>Strength:</b> Buyers <code>X%</code> vs Sellers <code>Y%</code>
• <b>Big Money:</b> [Key H/L swept or resting liquidity note]

------

<b>📊 GBPUSD</b>
• <b>Volume Tilt:</b> [Yday] → [Today]
• <b>Strength:</b> Buyers <code>X%</code> vs Sellers <code>Y%</code>
• <b>Big Money:</b> [Key H/L swept or resting liquidity note]

------

<b>📊 AUDUSD</b>
• <b>Volume Tilt:</b> [Yday] → [Today]
• <b>Strength:</b> Buyers <code>X%</code> vs Sellers <code>Y%</code>
• <b>Big Money:</b> [Key H/L swept or resting liquidity note]

------

<b>🧭 OVERALL MARKET CONDITION</b>
<blockquote>• <b>Health &amp; Volume:</b> [Summary + where volume is tilted]
• <b>Control &amp; Takeaway:</b> [Who has edge + <code>0.5%</code> risk &amp; <code>15m</code> news buffer]</blockquote>"""

    preferred = os.environ.get("GEMINI_MODEL", DEFAULT_MODEL).strip()
    candidates = [preferred] + [m for m in FALLBACK_MODELS if m != preferred]

    last_err = None
    for model_name in candidates:
        try:
            resp = client.models.generate_content(model=model_name, contents=prompt)
            if resp.text:
                return sanitize_telegram_html(resp.text)
        except Exception as exc:
            print(f"Model {model_name} failed: {exc}")
            last_err = exc

    raise RuntimeError(f"All Gemini models failed. Last error: {last_err}")


def send_telegram(html_message: str) -> None:
    token = os.environ["TELEGRAM_BOT_TOKEN"].strip()
    chat_id = os.environ["TELEGRAM_CHAT_ID"].strip()
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": html_message,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    r = requests.post(url, json=payload, timeout=15)
    if not r.ok:
        print(f"HTML parse warning ({r.status_code}): {r.text}. Retrying as plain text...")
        plain = re.sub(r"</?(?:b|i|code|blockquote)>", "", html_message)
        r2 = requests.post(
            url,
            json={"chat_id": chat_id, "text": plain[:4090], "disable_web_page_preview": True},
            timeout=15,
        )
        if not r2.ok:
            raise RuntimeError(f"Telegram API error {r2.status_code}: {r2.text}")


if __name__ == "__main__":
    validate_secrets()
    mode = detect_session_mode()
    if not mode:
        print("Outside London Open (08:00 London) and NY Close (17:00 NY) windows; skipping.")
        sys.exit(0)

    cal = get_forexfactory_events(mode)
    news = get_live_headlines()
    eur_m = get_pair_metrics("EURUSD=X", decimals=5)
    gbp_m = get_pair_metrics("GBPUSD=X", decimals=5)
    aud_m = get_pair_metrics("AUDUSD=X", decimals=5)

    brief = build_forex_brief(mode, cal, news, eur_m, gbp_m, aud_m)
    send_telegram(brief)
    print(f"{mode} brief sent successfully.")
