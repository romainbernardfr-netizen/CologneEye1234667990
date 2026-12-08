import hashlib
import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from playwright.sync_api import sync_playwright

TARGET_URL = "https://www.koeln-triathlon.com/startplatzboerse/"
HASH_FILE = "last_page_hash.txt"
HEARTBEAT_FILE = "last_heartbeat.txt"

TARGET_DISTANCES = ("mittel", "olymp", "sprint")
IGNORE_PHRASES = (
    "keine startplätze",
    "aktuell sind keine",
    "derzeit keine",
    "no starting slots",
    "currently no",
)


def send_telegram(message: str) -> bool:
    token = os.environ.get("TELEGRAM_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("TELEGRAM_TOKEN or TELEGRAM_CHAT_ID not set; skipping notification.")
        return False

    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": message,
                "disable_web_page_preview": True,
            },
            timeout=15,
        )
        resp.raise_for_status()
        return True
    except Exception as exc:
        print(f"Failed to send Telegram message: {exc}")
        return False


def fetch_relevant_listings() -> list[str]:
    listings: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            )
        )
        page = context.new_page()
        page.goto(TARGET_URL, wait_until="networkidle", timeout=45000)
        page.wait_for_timeout(2000)

        # Parse table rows or listing cards/items on the Startplatzbörse page
        rows = page.locator("table tbody tr, .startplatz-item, .entry-content tr").all()
        for row in rows:
            raw_text = " ".join(row.inner_text().split())
            lower = raw_text.lower()

            if not raw_text or len(raw_text) < 8:
                continue
            if any(phrase in lower for phrase in IGNORE_PHRASES):
                continue
            # Skip table header rows
            if "distanz" in lower and ("preis" in lower or "name" in lower or "kontakt" in lower):
                continue
            if any(dist in lower for dist in TARGET_DISTANCES):
                listings.append(raw_text)

        # Fallback: check main content blocks if no structured table rows matched
        if not listings:
            body_text = page.locator("main, .entry-content, body").first.inner_text()
            for line in body_text.splitlines():
                clean = " ".join(line.split())
                lower = clean.lower()
                if not clean or len(clean) < 12:
                    continue
                if any(phrase in lower for phrase in IGNORE_PHRASES):
                    continue
                if any(dist in lower for dist in TARGET_DISTANCES) and (
                    "€" in clean or "eur" in lower or re.search(r"\b202[67]\b", clean) or "@" in clean
                ):
                    listings.append(clean)

        browser.close()

    # Deduplicate while preserving order
    seen = set()
    unique_listings = []
    for item in listings:
        if item not in seen:
            seen.add(item)
            unique_listings.append(item)

    return unique_listings


def maybe_send_heartbeat(slot_count: int) -> None:
    now_berlin = datetime.now(ZoneInfo("Europe/Berlin"))
    current_hour = now_berlin.hour

    # Trigger once during the 12:00 PM (12) and 8:00 PM (20) windows
    if current_hour not in (12, 20):
        return

    slot_key = f"{now_berlin.strftime('%Y-%m-%d')}-{current_hour}"
    if os.path.exists(HEARTBEAT_FILE):
        with open(HEARTBEAT_FILE, "r", encoding="utf-8") as f:
            if f.read().strip() == slot_key:
                return

    status_line = (
        f"Active matching slots found: {slot_count}"
        if slot_count > 0
        else "No matching slots currently listed."
    )
    msg = (
        f"✅ Köln Triathlon Watcher Heartbeat ({now_berlin.strftime('%d.%m.%Y %H:%M %Z')})\n"
        f"System is running normally.\n"
        f"{status_line}"
    )
    if send_telegram(msg):
        with open(HEARTBEAT_FILE, "w", encoding="utf-8") as f:
            f.write(slot_key)


def main() -> None:
    listings = fetch_relevant_listings()
    normalized_payload = "\n".join(listings)
    current_hash = hashlib.sha256(normalized_payload.encode("utf-8")).hexdigest()

    previous_hash = ""
    if os.path.exists(HASH_FILE):
        with open(HASH_FILE, "r", encoding="utf-8") as f:
            previous_hash = f.read().strip()

    if listings and current_hash != previous_hash:
        formatted_items = "\n• ".join(listings[:15])
        alert_msg = (
            f"🚨 KÖLN TRIATHLON STARTPLATZ GEFUNDEN! 🚨\n\n"
            f"• {formatted_items}\n\n"
            f"👉 Direkt zur Börse: {TARGET_URL}"
        )
        send_telegram(alert_msg)

    # Always write current hash (resets cleanly if listings disappear)
    with open(HASH_FILE, "w", encoding="utf-8") as f:
        f.write(current_hash)

    # Send 12:00 / 20:00 confirmation heartbeat if due
    maybe_send_heartbeat(len(listings))


if __name__ == "__main__":
    main()
