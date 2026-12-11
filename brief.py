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

def is_london_open_window() -> bool:
    # Allows manual runs via GitHub Actions "Run workflow" button
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        return True
    london_now = datetime.now(ZoneInfo("Europe/London"))
    return london_now.hour == 8 and london_now.minute < 30

def get_todays_high_impact_events() -> str:
    today_str = datetime.now(ZoneInfo("America/New_York")).strftime("%m-%d-%Y")
    events = []
    try:
        r = requests.get(FF_CALENDAR_URL, timeout=12, headers={"User-Agent": "Mozilla/5.0"})
        root = ET.fromstring(r.content)
        for ev in root.findall(".//event"):
            country = (ev.findtext("country") or "").strip()
            impact = (ev.findtext("impact") or "").strip()
            date_val = (ev.findtext("date") or "").strip()
            if date_val == today_str and impact in ("High", "Medium") and country in ("USD", "EUR", "GBP"):
                title = (ev.findtext("title") or "").strip()
                time_et = (ev.findtext("time") or "").strip()
                forecast = (ev.findtext("forecast") or "N/A").strip()
                previous = (ev.findtext("previous") or "N/A").strip()
                events.append(f"- [{impact}] {country} {title} at {time_et} ET (Forecast: {forecast}, Prev: {previous})")
    except Exception:
        pass
    return "\n".join(events) or "No major USD/EUR/GBP calendar releases detected today."

def get_headlines(limit: int = 12) -> str:
    items = []
    for url in RSS_FEEDS:
        try:
            r = requests.get(url, timeout=10, headers={"User-Agent": "Mozilla/5.0"})
            root = ET.fromstring(r.content)
            for item in root.findall(".//item")[: limit // len(RSS_FEEDS)]:
                title = (item.findtext("title") or "").strip()
                pub = (item.findtext("pubDate") or "").strip()
                if title:
                    items.append(f"- {title} ({pub})")
        except Exception:
            continue
    return "\n".join(items) or "No live headlines fetched."

def build_forex_brief(calendar_text: str, headlines: str) -> str:
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    ist_date = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%d %b %Y, %I:%M %p IST")
    prompt = f"""You are an intraday FX desk analyst preparing a London-open briefing for EURUSD and XAUUSD ({ist_date}).
Based ONLY on the calendar and headlines below, write a concise, structured Telegram brief in plain text (no markdown symbols like ** or #).

CALENDAR (convert ET times to IST in your output):
{calendar_text}

LATEST HEADLINES:
{headlines}

OUTPUT SECTIONS:
1. HIGH-IMPACT NEWS (IST): List today's key USD/EUR/GBP releases with IST times and expected impact.
2. MARKET HEALTH: Risk-On, Risk-Off, or Mixed — summarize USD, yields, and gold sentiment.
3. EURUSD (BULLS VS BEARS): Directional bias, bullish trigger, bearish trigger, and invalidation.
4. XAUUSD (BULLS VS BEARS): Directional bias, bullish trigger, bearish trigger, and invalidation.
5. INTRADAY EXECUTION RULE: Remind to cap risk at 0.5% per trade and stand aside 15 mins around red-folder releases."""

    resp = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=prompt,
    )
    return resp.text.strip()

def send_telegram(brief_text: str) -> None:
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat_id = os.environ["TELEGRAM_CHAT_ID"]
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
    r.raise_for_status()

if __name__ == "__main__":
    if not is_london_open_window():
        print("Outside London 08:00 local window; skipping.")
        sys.exit(0)
    cal = get_todays_high_impact_events()
    news = get_headlines()
    brief = build_forex_brief(cal, news)
    send_telegram(brief)
    print("Brief sent successfully.")
