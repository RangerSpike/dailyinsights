import html
import os
import sys
import xml.etree.ElementTree as ET
from datetime import datetime
from zoneinfo import ZoneInfo
import requests
from google import genai

RSS_FEEDS = [
    "https://www.forexlive.com/feed/news",
    "https://www.fxstreet.com/rss/news",
]
FF_CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.xml"

DEFAULT_MODEL = "gemini-3.5-flash-lite"
FALLBACK_MODELS = ["gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-3.8-flash"]


def validate_secrets() -> None:
    for var in ("GEMINI_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        if not os.environ.get(var, "").strip():
            raise RuntimeError(f"Missing or empty GitHub Secret: {var}")


def is_london_open_window() -> bool:
    # Always allow manual runs via GitHub Actions "Run workflow" button
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        return True
    london_now = datetime.now(ZoneInfo("Europe/London"))
    return london_now.hour == 8 and london_now.minute < 30


def et_to_ist_label(date_str: str, time_et: str) -> str:
    try:
        dt_et = datetime.strptime(f"{date_str} {time_et.lower()}", "%m-%d-%Y %I:%M%p").replace(
            tzinfo=ZoneInfo("America/New_York")
        )
        dt_ist = dt_et.astimezone(ZoneInfo("Asia/Kolkata"))
        return dt_ist.strftime("%I:%M %p IST")
    except Exception:
        return f"{time_et} ET"


def get_todays_high_impact_events() -> str:
    today_str = datetime.now(ZoneInfo("America/New_York")).strftime("%m-%d-%Y")
    events = []
    try:
        r = requests.get(FF_CALENDAR_URL, timeout=12, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        root = ET.fromstring(r.content)
        for ev in root.findall(".//event"):
            country = (ev.findtext("country") or "").strip()
            impact = (ev.findtext("impact") or "").strip()
            date_val = (ev.findtext("date") or "").strip()
            if date_val == today_str and impact in ("High", "Medium") and country in ("USD", "EUR", "GBP"):
                title = (ev.findtext("title") or "").strip()
                time_et = (ev.findtext("time") or "").strip()
                time_ist = et_to_ist_label(date_val, time_et)
                forecast = (ev.findtext("forecast") or "N/A").strip()
                previous = (ev.findtext("previous") or "N/A").strip()
                events.append(
                    f"- [{impact}] {country} {title} at {time_ist} (Forecast: {forecast}, Prev: {previous})"
                )
    except Exception as exc:
        print(f"Calendar fetch warning: {exc}")
    return "\n".join(events) or "No major USD/EUR/GBP calendar releases detected today."


def get_headlines(limit: int = 12) -> str:
    items = []
    for url in RSS_FEEDS:
        try:
            r = requests.get(url, timeout=10, headers={"User-Agent": "Mozilla/5.0"})
            r.raise_for_status()
            root = ET.fromstring(r.content)
            for item in root.findall(".//item")[: limit // len(RSS_FEEDS)]:
                title = (item.findtext("title") or "").strip()
                pub = (item.findtext("pubDate") or "").strip()
                if title:
                    items.append(f"- {title} ({pub})")
        except Exception as exc:
            print(f"RSS fetch warning ({url}): {exc}")
            continue
    return "\n".join(items) or "No live headlines fetched."


def build_forex_brief(calendar_text: str, headlines: str) -> str:
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"].strip())
    ist_date = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%d %b %Y, %I:%M %p IST")
    prompt = f"""You are an intraday FX desk analyst preparing a London-open briefing for EURUSD and XAUUSD ({ist_date}).
Based ONLY on the calendar and headlines below, write a concise, structured Telegram brief in plain text (no markdown symbols like ** or #).

CALENDAR (already converted to IST):
{calendar_text}

LATEST HEADLINES:
{headlines}

OUTPUT SECTIONS:
1. HIGH-IMPACT NEWS (IST): List today's key USD/EUR/GBP releases with IST times and expected impact.
2. MARKET HEALTH: Risk-On, Risk-Off, or Mixed — summarize USD, yields, and gold sentiment.
3. EURUSD (BULLS VS BEARS): Directional bias, bullish trigger, bearish trigger, and invalidation.
4. XAUUSD (BULLS VS BEARS): Directional bias, bullish trigger, bearish trigger, and invalidation.
5. INTRADAY EXECUTION RULE: Remind to cap risk at 0.5% per trade and stand aside 15 mins around red-folder releases."""

    preferred = os.environ.get("GEMINI_MODEL", DEFAULT_MODEL).strip()
    candidates = [preferred] + [m for m in FALLBACK_MODELS if m != preferred]

    last_err = None
    for model_name in candidates:
        try:
            print(f"Generating brief with model: {model_name}")
            resp = client.models.generate_content(
                model=model_name,
                contents=prompt,
            )
            if resp.text:
                return resp.text.strip()
        except Exception as exc:
            print(f"Model {model_name} failed: {exc}")
            last_err = exc

    raise RuntimeError(f"All Gemini models failed. Last error: {last_err}")


def send_telegram(brief_text: str) -> None:
    token = os.environ["TELEGRAM_BOT_TOKEN"].strip()
    chat_id = os.environ["TELEGRAM_CHAT_ID"].strip()
    safe_body = html.escape(brief_text)
    header = "<b>LONDON OPEN INTRADAY BRIEF (EURUSD &amp; XAUUSD)</b>\n\n"
    full_msg = (header + safe_body)[:4090]

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": full_msg,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    r = requests.post(url, json=payload, timeout=15)
    if not r.ok:
        raise RuntimeError(f"Telegram API error {r.status_code}: {r.text}")


if __name__ == "__main__":
    validate_secrets()
    if not is_london_open_window():
        print("Outside London 08:00 local window; skipping.")
        sys.exit(0)
    cal = get_todays_high_impact_events()
    news = get_headlines()
    brief = build_forex_brief(cal, news)
    send_telegram(brief)
    print("Brief sent successfully.")
