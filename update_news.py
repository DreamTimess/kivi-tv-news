import html
import json
import math
import os
import re
import statistics
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import List
from zoneinfo import ZoneInfo

try:
    from google import genai
    from pydantic import BaseModel, Field
except Exception:
    genai = None
    BaseModel = None
    Field = None

KYIV_TZ = ZoneInfo("Europe/Kyiv")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

CHANNELS = [
    {"username": "kievreal1", "label": "Реальний Київ", "weight": 1.15},
    {"username": "KyivCityOfficial", "label": "КМДА", "weight": 1.25},
    {"username": "ukrpravda_news", "label": "УП", "weight": 1.20},
    {"username": "uniannet", "label": "УНІАН", "weight": 1.10},
    {"username": "topor", "label": "ТОПОР", "weight": 0.95},
]
MAX_ITEMS = 4
MAX_AGE_HOURS = 14
OUT_FILE = Path(__file__).resolve().parent / "news.json"
DTEK_OUT_FILE = Path(__file__).resolve().parent / "dtek.json"
DTEK_URL = "https://app.yasno.ua/api/blackout-service/public/shutdowns/regions/25/dsos/902/planned-outages"
DTEK_GROUP = "6.1"

AD_PATTERNS = [
    r"#реклама", r"#промо", r"промокод", r"розіграш", r"розыгрыш",
    r"казино", r"ставк[аи]", r"крипто", r"арбітраж", r"арбитраж",
    r"заробіток", r"заработок", r"знижк[аи]", r"скидк[аи]", r"акці[яї]",
    r"партнерськ", r"партнерск", r"\berid\b", r"переходь за посиланням",
    r"переходи по ссылке", r"купити тут", r"купить тут", r"замовляй",
    r"заказывай", r"вакансі", r"вакансии", r"набираємо в команду",
    r"робота в інтернеті", r"работа в интернете", r"тільки сьогодні",
    r"только сегодня", r"бонус до \d+", r"донат на збір", r"відкриваємо збір",
    r"приєднуйтесь до каналу", r"подписывайся на канал", r"рекомендуємо канал",
]
AD_RE = re.compile("|".join(AD_PATTERNS), re.IGNORECASE)

FOOTER_PATTERNS = [
    r"підписат[иі]ся.*$", r"подписаться.*$", r"надіслати новину.*$",
    r"прислать новость.*$", r"реальний київ.*$", r"труха.*$",
    r"уніан.*$", r"униан.*$", r"українська правда.*$", r"топор.*$",
    r"кмда.*$", r"чат.*бот.*$", r"👉.*$", r"📩.*$", r"🔥\s*підпис.*$",
]
FOOTER_RE = re.compile("|".join(FOOTER_PATTERNS), re.IGNORECASE)

PRIORITY_KEYWORDS = [
    (r"київ|киев|кмда|київщин", 1.35),
    (r"світл|електроенерг|графік.*відключ|дтек|укренерго|блекаут|опален|водопостач", 1.45),
    (r"тривог|ракет|шахед|дрон|ппо|вибух|обстріл|удар|балістик", 1.45),
    (r"терміново|срочно|важливо|офіційно|официально|екстрено|молния", 1.25),
    (r"метро|транспорт|перекрит|закрит|міст|мост", 1.15),
    (r"переговор|мирн|фронт|зсу|всу|нато|сша|єс|санкці|трамп|зеленськ", 1.20),
]
PRIORITY_RE = [(re.compile(p, re.IGNORECASE), w) for p, w in PRIORITY_KEYWORDS]

STOPWORDS = {
    "що", "та", "на", "у", "в", "з", "із", "за", "до", "від", "по", "про", "для",
    "не", "як", "це", "але", "або", "чи", "вже", "ще", "під", "над", "при", "без",
    "через", "після", "перед", "між", "також", "буде", "було", "були", "був", "була",
    "його", "її", "їх", "вони", "він", "вона", "який", "яка", "які", "яке", "щоб",
    "что", "и", "с", "из", "от", "к", "о", "об", "но", "или", "уже", "еще", "ещё",
    "под", "после", "также", "будет", "было", "были", "был", "была", "его", "её",
    "они", "он", "она", "который", "чтобы", "это", "этого", "этом",
    "україни", "україні", "україну", "украина", "украине", "украины", "росії", "россии",
}

EMOJI_RE = re.compile(
    "["
    "\U0001F1E0-\U0001F1FF"
    "\U0001F300-\U0001F9FF"
    "\U0001FA00-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0000FE00-\U0000FE0F"
    "\U0000200D"
    "]+",
    flags=re.UNICODE,
)


def parse_views(v_str):
    if not v_str:
        return 0
    s = v_str.strip().upper().replace(" ", "")
    try:
        if s.endswith("K"):
            return int(float(s[:-1]) * 1000)
        if s.endswith("M"):
            return int(float(s[:-1]) * 1_000_000)
        return int(s)
    except ValueError:
        return 0


def strip_html(raw_html):
    text = re.sub(r"<br\s*/?>", "\n", raw_html, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text).strip()


def fetch_channel_posts(username, label, weight):
    url = f"https://t.me/s/{username}"
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=15) as resp:
        page = resp.read().decode("utf-8", errors="ignore")

    blocks = page.split('class="tgme_widget_message_wrap')
    posts = []
    for blk in blocks[1:]:
        text_m = re.search(r'class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', blk, re.DOTALL)
        if not text_m:
            continue
        raw_text = strip_html(text_m.group(1))
        if len(raw_text) < 25:
            continue

        time_m = re.search(r'datetime="([^"]+)"', blk)
        ts = time.time()
        if time_m:
            try:
                ts = datetime.fromisoformat(time_m.group(1).replace("Z", "+00:00")).timestamp()
            except Exception:
                pass

        views_m = re.search(r'class="tgme_widget_message_views"[^>]*>([^<]+)<', blk)
        views = parse_views(views_m.group(1)) if views_m else 0

        posts.append({
            "channel": username,
            "label": label,
            "weight": weight,
            "raw_text": raw_text,
            "ts": ts,
            "views": views,
        })
    return posts


def clean_headline(raw_text, max_len=92):
    t = re.sub(r"https?://\S+|t\.me/\S+", "", raw_text)
    t = re.sub(r"[@#][A-Za-z0-9_А-Яа-яЁёІіЇїЄєҐґ]+", "", t)
    cleaned_lines = []
    for ln in (x.strip() for x in t.splitlines() if x.strip()):
        ln = EMOJI_RE.sub(" ", ln).strip()
        ln = re.sub(r"^[\s•·▪▫—–\-|►▶⚡❗‼️🔴🟡🟢⚠️🚨📢📌🔥]+", "", ln).strip()
        if not ln:
            continue
        if FOOTER_RE.search(ln) and len(ln) < 70:
            continue
        cleaned_lines.append(ln)
    if not cleaned_lines:
        return ""
    headline = cleaned_lines[0]
    if len(headline) < 40 and len(cleaned_lines) > 1:
        sep = ": " if not headline.endswith((".", "!", "?", ":")) else " "
        headline = headline + sep + cleaned_lines[1]
    headline = re.sub(r"\s+", " ", headline).strip()
    headline = re.sub(r"\s+([,.:;!?])", r"\1", headline)
    if len(headline) > max_len:
        cut = headline[:max_len]
        for end_ch in (". ", "! ", "? "):
            idx = cut.rfind(end_ch)
            if idx >= max_len * 0.55:
                return cut[: idx + 1].strip()
        sp = cut.rfind(" ")
        if sp > 36:
            cut = cut[:sp]
        headline = cut.rstrip(" ,;:-—–") + "…"
    return headline


def extract_tokens(text):
    words = re.findall(r"[A-Za-zА-Яа-яЁёІіЇїЄєҐґ]{4,}", text.lower())
    return {w[:6] for w in words if w not in STOPWORDS}


def jaccard(a, b):
    if not a or not b:
        return 0.0
    inter = len(a & b)
    return 0.0 if inter < 2 else inter / float(len(a | b))


def is_ad_or_junk(raw_text):
    if AD_RE.search(raw_text):
        return True
    if len(re.findall(r"https?://|t\.me/", raw_text)) >= 3:
        return True
    return len(re.findall(r"[A-Za-zА-Яа-яЁёІіЇїЄєҐґ]", raw_text)) < 25


def fmt_kyiv_time(ts):
    return datetime.fromtimestamp(ts, tz=KYIV_TZ).strftime("%H:%M")


def select_with_gemini(candidates):
    api_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if not api_key or genai is None or BaseModel is None:
        return None

    class NewsHeadlineItem(BaseModel):
        idx: int = Field(description="Index [N] of the selected Telegram post")
        title: str = Field(description="Complete, clear Ukrainian headline for TV (45-78 chars), no emojis, no ellipsis")

    class NewsDigest(BaseModel):
        items: List[NewsHeadlineItem]

    lines = []
    for idx, c in enumerate(candidates[:24]):
        snippet = re.sub(r"\s+", " ", c["raw_text"])[:320]
        lines.append(f"[{idx}] ({c['label']}, {fmt_kyiv_time(c['ts'])}) {snippet}")

    prompt = (
        f"Ти редактор головних новин для домашнього ТВ у Києві. Зі списку постів Telegram обери рівно {MAX_ITEMS} "
        f"найважливіших і РІЗНИХ за темою новин.\n"
        f"Правила:\n"
        f"1. Жодної реклами, зборів, дублів однієї події з різних каналів.\n"
        f"2. Пріоритет: Київ (уламки, пожежі, світло/графіки, метро, рішення КМДА), безпека України, головні світові події.\n"
        f"3. Для кожної новини перепиши суть в ОДНЕ коротке, ЗАВЕРШЕНЕ речення українською мовою (до 76 символів), "
        f"щоб текст гарно поміщався у 2 рядки на екрані без обривів і без трикрапки, без емодзі та без назви каналу.\n\n"
        + "\n".join(lines)
    )

    client = genai.Client(api_key=api_key)
    for model_name in ("gemini-helium", "gemini-3.5-flash-lite"):
        try:
            interaction = client.interactions.create(
                model=model_name,
                input=prompt,
                store=False,
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": NewsDigest.model_json_schema(),
                },
            )
            digest = NewsDigest.model_validate_json((interaction.output_text or "").strip())
            result = []
            used = set()
            for item in digest.items:
                i = int(item.idx)
                if i < 0 or i >= len(candidates) or i in used:
                    continue
                used.add(i)
                c = candidates[i]
                title = re.sub(r"\s+", " ", EMOJI_RE.sub("", str(item.title))).strip()
                if title:
                    result.append({
                        "source": c["label"],
                        "time": fmt_kyiv_time(c["ts"]),
                        "title": title[:95],
                        "ts": int(c["ts"]),
                    })
                if len(result) >= MAX_ITEMS:
                    break
            if result:
                result.sort(key=lambda x: x["ts"], reverse=True)
                print(f"Selected {len(result)} items via Gemini ({model_name})")
                return result
        except Exception as e:
            print(f"Gemini ({model_name}) failed: {e}")
    return None


def main():
    now = time.time()
    # Skip if already refreshed < 50 min ago (unless forced via FORCE_UPDATE=1)
    if os.environ.get("FORCE_UPDATE") != "1" and OUT_FILE.exists():
        try:
            prev = json.loads(OUT_FILE.read_text(encoding="utf-8"))
            age_s = now - float(prev.get("updated_ts") or 0)
            if prev.get("items") and 0 <= age_s < 50 * 60:
                print(f"news.json is still fresh ({int(age_s // 60)}m old), skipping update")
                return
        except Exception:
            pass
    max_age_s = MAX_AGE_HOURS * 3600.0
    all_posts = []
    medians = {}

    for ch in CHANNELS:
        try:
            posts = fetch_channel_posts(ch["username"], ch["label"], ch["weight"])
            vl = [p["views"] for p in posts if p["views"] > 0]
            medians[ch["username"]] = statistics.median(vl) if vl else 1000.0
            all_posts.extend(posts)
            print(f"Fetched {len(posts)} posts from @{ch['username']}")
        except Exception as e:
            print(f"Failed @{ch['username']}: {e}")

    filtered = []
    for p in all_posts:
        if max(0.0, now - p["ts"]) > max_age_s or is_ad_or_junk(p["raw_text"]):
            continue
        hl = clean_headline(p["raw_text"])
        if len(hl) < 22:
            continue
        p["headline"] = hl
        p["tokens"] = extract_tokens(hl + " " + p["raw_text"][:220])
        filtered.append(p)

    for i, a in enumerate(filtered):
        matched = {a["channel"]}
        for j, b in enumerate(filtered):
            if i != j and b["channel"] != a["channel"] and jaccard(a["tokens"], b["tokens"]) >= 0.24:
                matched.add(b["channel"])
        a["consensus"] = len(matched)

    for p in filtered:
        age_h = max(0.0, (now - p["ts"]) / 3600.0)
        recency = math.exp(-age_h / 4.5)
        med = medians.get(p["channel"], 1000.0)
        rel = min(2.5, (p["views"] / med) if med > 0 and p["views"] > 0 else 1.0)
        kw = 1.0
        for rx, mult in PRIORITY_RE:
            if rx.search(p["raw_text"][:300]):
                kw = max(kw, mult)
        p["score"] = p["weight"] * (0.45 + 0.55 * recency) * (0.75 + 0.35 * rel) * kw * (1.0 + 0.65 * (p["consensus"] - 1))

    filtered.sort(key=lambda x: x["score"], reverse=True)

    items = select_with_gemini(filtered)
    mode = "gemini"
    if not items:
        mode = "smart"
        items = []
        sel_toks = []
        per_ch = {}
        for p in filtered:
            if any(jaccard(p["tokens"], st) >= 0.22 for st in sel_toks):
                continue
            if per_ch.get(p["channel"], 0) >= 2:
                continue
            items.append({
                "source": p["label"],
                "time": fmt_kyiv_time(p["ts"]),
                "title": p["headline"],
                "ts": int(p["ts"]),
            })
            sel_toks.append(p["tokens"])
            per_ch[p["channel"]] = per_ch.get(p["channel"], 0) + 1
            if len(items) >= MAX_ITEMS:
                break
        items.sort(key=lambda x: x["ts"], reverse=True)

    if not items:
        print("No news items fetched; keeping existing news.json")
        return

    now_kyiv = datetime.now(tz=KYIV_TZ)
    payload = {
        "updated_at": now_kyiv.strftime("%H:%M"),
        "updated_ts": int(now_kyiv.timestamp()),
        "mode": mode,
        "items": items,
    }
    OUT_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {OUT_FILE} ({mode}, {len(items)} items, updated_at={payload['updated_at']})")

    # Also refresh YASNO DTEK group 6.1 schedule for PC-offline TV fallback
    try:
        req = urllib.request.Request(DTEK_URL, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=12) as resp:
            dtek_all = json.loads(resp.read().decode("utf-8"))
        grp = dtek_all.get(DTEK_GROUP)
        if grp:
            grp["group"] = DTEK_GROUP
            grp["fetched_ts"] = int(time.time())
            DTEK_OUT_FILE.write_text(json.dumps(grp, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"Wrote {DTEK_OUT_FILE} (group={DTEK_GROUP}, today={grp.get('today', {}).get('status')})")
    except Exception as e:
        print(f"DTEK fetch skipped: {e}")


if __name__ == "__main__":
    main()
