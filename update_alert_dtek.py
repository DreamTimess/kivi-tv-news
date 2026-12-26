import html
import json
import re
import time
import urllib.request
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
ALERT_FILE = BASE / "alert.json"
DTEK_FILE = BASE / "dtek.json"

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
DTEK_URL = "https://app.yasno.ua/api/blackout-service/public/shutdowns/regions/25/dsos/902/planned-outages"
DTEK_GROUP = "6.1"

ALERT_MONITOR_CHANNELS = [
    ("kpszsu", "Повітряні Сили"),
    ("kyiv_alert", "Київ Тривога"),
    ("war_monitor", "monitor"),
    ("monitorwarr", "monitoring"),
]
KYIV_ALERT_RE = re.compile(
    r"київ|киев|столиц|бровар|вишгород|ірпін|ирпен|буча|васильк|бориспіль|бориспол|обухів|фастів",
    re.IGNORECASE,
)
THREAT_TAGS = [
    (re.compile(r"міг-?31|миг-?31|кинджал|кінжал", re.IGNORECASE), "Зліт МіГ-31К / загроза Кинджалу"),
    (re.compile(r"балістик|баллистик|іскандер|искандер", re.IGNORECASE), "Загроза застосування балістики"),
    (re.compile(r"крилат|калібр|калибр|ту-?95|ту-?22|х-?101|х-?22|ракет.*київ|ракет.*киев|швидкісна ціль", re.IGNORECASE), "Ракетна небезпека для Києва"),
    (re.compile(r"шахед|shahed|бпла|дрон|геран", re.IGNORECASE), "Загроза ударних БпЛА на Київ"),
    (re.compile(r"ракетна небезпека", re.IGNORECASE), "Ракетна небезпека"),
]


def get_text(url, extra_headers=None, timeout=12):
    headers = {"User-Agent": UA}
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="ignore")


def check_kyiv_alert_level():
    try:
        raw = get_text(
            "https://map.ukrainealarm.com/api/v2/data/mapUpdate",
            {"Referer": "https://map.ukrainealarm.com/"},
            timeout=10,
        )
        root = json.loads(raw)
        has_red = False
        has_yellow = False
        for item in root.get("alerts") or []:
            rid = str(item.get("regionId") or "")
            rname = str(item.get("regionName") or "")
            if rid == "31" or rname.lower() in ("м. київ", "київ"):
                for aa in item.get("activeAlerts") or []:
                    levels = aa.get("activeAlertLevels") or []
                    if levels:
                        for lv in levels:
                            lvl = str(lv.get("alertLevel") or "").strip().upper()
                            if lvl == "RED":
                                has_red = True
                            elif lvl == "YELLOW":
                                has_yellow = True
                    else:
                        has_red = True
        if has_red:
            return "red"
        if has_yellow:
            return "yellow"
        return "none"
    except Exception as e:
        print(f"ukrainealarm check failed: {e}")

    try:
        root = json.loads(get_text("http://ubilling.net.ua/aerialalerts/", timeout=10))
        kyiv = (root.get("states") or {}).get("м. Київ") or {}
        return "red" if kyiv.get("alertnow") else "none"
    except Exception as e:
        print(f"ubilling fallback failed: {e}")
        return "unknown"


def strip_html(raw_html):
    t = re.sub(r"<br\s*/?>", "\n", raw_html, flags=re.IGNORECASE)
    t = re.sub(r"<[^>]+>", "", t)
    return html.unescape(t).strip()


def fetch_alert_reason():
    now = time.time()
    best = None
    best_score = -1.0
    for uname, label in ALERT_MONITOR_CHANNELS:
        try:
            page = get_text(f"https://t.me/s/{uname}", timeout=12)
        except Exception as e:
            print(f"Failed @{uname}: {e}")
            continue
        blocks = page.split('class="tgme_widget_message_wrap')
        for blk in blocks[1:]:
            tm = re.search(r'class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', blk, re.DOTALL)
            if not tm:
                continue
            txt = strip_html(tm.group(1))
            if len(txt) < 12 or re.search(r"відбій|отбой", txt, re.IGNORECASE):
                continue
            dt_m = re.search(r'datetime="([^"]+)"', blk)
            ts = now
            if dt_m:
                try:
                    ts = datetime.fromisoformat(dt_m.group(1).replace("Z", "+00:00")).timestamp()
                except Exception:
                    pass
            age = now - ts
            if age < 0 or age > 45 * 60:
                continue
            is_kyiv = bool(KYIV_ALERT_RE.search(txt))
            matched_tag = None
            for rx, tag_txt in THREAT_TAGS:
                if rx.search(txt):
                    matched_tag = tag_txt
                    break
            if not is_kyiv and not matched_tag:
                continue
            if not is_kyiv and not re.search(r"міг-?31|миг-?31|балістик|баллистик|всій україні|всей украине", txt, re.IGNORECASE):
                continue
            score = (2.0 if is_kyiv else 1.0) + (1.5 if matched_tag else 0.0) + (0.6 if uname == "kpszsu" else 0.0) - (age / 1800.0)
            if score > best_score:
                best_score = score
                summary = matched_tag if matched_tag else re.sub(r"\s+", " ", txt)[:64].strip()
                best = (f"{summary} • {label}", int(ts))
    return best


def load_json_safe(path):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def main():
    # 1. Kyiv Air-Raid Alert Reason (only commits when active/level/text changes!)
    level = check_kyiv_alert_level()
    print(f"Kyiv alert level: {level}")
    prev_alert = load_json_safe(ALERT_FILE)

    if level in ("red", "yellow"):
        best = fetch_alert_reason()
        new_text = best[0] if best else ""
        new_ts = best[1] if best else int(time.time())
        new_alert = {
            "active": True,
            "level": level,
            "text": new_text,
            "ts": new_ts,
        }
        changed = (
            prev_alert.get("active") != True
            or prev_alert.get("level") != level
            or prev_alert.get("text") != new_text
        )
        if changed:
            ALERT_FILE.write_text(json.dumps(new_alert, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"Updated alert.json: {new_alert}")
        else:
            print("alert.json unchanged (still active with same reason)")
    elif level == "none":
        if prev_alert.get("active") is not False or prev_alert.get("text"):
            new_alert = {"active": False, "level": "none", "text": "", "ts": 0}
            ALERT_FILE.write_text(json.dumps(new_alert, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print("Cleared alert.json (Kyiv quiet)")
        else:
            print("alert.json unchanged (Kyiv quiet)")

    # 2. YASNO DTEK 6.1 schedule (only commits when today/tomorrow schedule actually changes!)
    try:
        all_dtek = json.loads(get_text(DTEK_URL, timeout=12))
        grp = all_dtek.get(DTEK_GROUP)
        if grp:
            prev_dtek = load_json_safe(DTEK_FILE)
            # Compare meaningful schedule fields only (ignore fetched_ts)
            if (
                prev_dtek.get("today") != grp.get("today")
                or prev_dtek.get("tomorrow") != grp.get("tomorrow")
                or prev_dtek.get("updatedOn") != grp.get("updatedOn")
            ):
                grp["group"] = DTEK_GROUP
                grp["fetched_ts"] = int(time.time())
                DTEK_FILE.write_text(json.dumps(grp, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                print(f"Updated dtek.json: today={grp.get('today', {}).get('status')}")
            else:
                print("dtek.json unchanged")
    except Exception as e:
        print(f"DTEK check skipped: {e}")


if __name__ == "__main__":
    main()
