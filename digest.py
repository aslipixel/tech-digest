"""
Ежедневная IT-сводка в Telegram.
Источники: GitHub Trending, Hacker News (топ + Show HN), Product Hunt.
Только стандартная библиотека Python — ничего устанавливать не нужно.
"""

import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

# ===================== НАСТРОЙКИ =====================
GITHUB_COUNT = 10        # сколько трендовых репозиториев
GITHUB_LANGUAGE = ""     # "" = все языки; или "python", "javascript", "rust" ...
HN_TOP_COUNT = 7         # топ Hacker News за сутки
HN_SHOW_COUNT = 7        # Show HN — люди показывают свои проекты
HN_MIN_POINTS = 100      # минимальный рейтинг для топа HN
PH_COUNT = 8             # новинки Product Hunt
TRANSLATE_TO = "ru"      # перевод описаний и заголовков; "" = без перевода
# =====================================================

UA = {"User-Agent": "Mozilla/5.0 (tech-digest-bot)"}


def fetch(url, accept=None):
    headers = dict(UA)
    if accept:
        headers["Accept"] = accept
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", errors="replace")


def esc(s):
    return html.escape(s or "", quote=False)


def short(s, n=140):
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


# ---------------- GitHub Trending ----------------
def parse_github_trending(page):
    items = []
    for block in re.findall(r'<article class="Box-row">(.*?)</article>', page, re.S):
        m = re.search(r'<h2[^>]*>\s*<a[^>]*href="/([^"]+)"', block, re.S)
        if not m:
            continue
        repo = m.group(1).strip()
        desc_m = re.search(r'<p class="[^"]*col-9[^"]*"[^>]*>(.*?)</p>', block, re.S)
        desc = html.unescape(re.sub(r"<[^>]+>", "", desc_m.group(1))) if desc_m else ""
        lang_m = re.search(r'itemprop="programmingLanguage">([^<]+)<', block)
        today_m = re.search(r"([\d,]+)\s+stars?\s+today", block)
        items.append({
            "name": repo,
            "url": f"https://github.com/{repo}",
            "desc": short(desc),
            "lang": lang_m.group(1).strip() if lang_m else "",
            "today": today_m.group(1) if today_m else "",
        })
    return items


def github_trending():
    url = "https://github.com/trending"
    if GITHUB_LANGUAGE:
        url += "/" + urllib.parse.quote(GITHUB_LANGUAGE)
    url += "?since=daily"
    try:
        items = parse_github_trending(fetch(url))
        if items:
            return items[:GITHUB_COUNT]
    except Exception as e:
        print("GitHub Trending page failed:", e, file=sys.stderr)

    # Запасной вариант: новые репозитории недели с наибольшим числом звёзд
    since = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    q = f"created:>{since}"
    if GITHUB_LANGUAGE:
        q += f" language:{GITHUB_LANGUAGE}"
    api = "https://api.github.com/search/repositories?" + urllib.parse.urlencode(
        {"q": q, "sort": "stars", "order": "desc", "per_page": GITHUB_COUNT})
    data = json.loads(fetch(api, "application/vnd.github+json"))
    return [{
        "name": r["full_name"],
        "url": r["html_url"],
        "desc": short(r.get("description") or ""),
        "lang": r.get("language") or "",
        "today": "",
        "stars": r.get("stargazers_count"),
    } for r in data.get("items", [])]


# ---------------- Hacker News ----------------
def hn_search(tags, count, min_points=0):
    since = int(time.time()) - 24 * 3600
    filters = f"created_at_i>{since}"
    if min_points:
        filters += f",points>{min_points}"
    url = "https://hn.algolia.com/api/v1/search?" + urllib.parse.urlencode(
        {"tags": tags, "numericFilters": filters, "hitsPerPage": 50})
    hits = json.loads(fetch(url)).get("hits", [])
    hits.sort(key=lambda h: h.get("points") or 0, reverse=True)
    out = []
    for h in hits[:count]:
        oid = h["objectID"]
        out.append({
            "title": h.get("title") or "",
            "url": h.get("url") or f"https://news.ycombinator.com/item?id={oid}",
            "discuss": f"https://news.ycombinator.com/item?id={oid}",
            "points": h.get("points") or 0,
            "comments": h.get("num_comments") or 0,
        })
    return out


# ---------------- Product Hunt ----------------
def parse_feed(xml_text):
    root = ET.fromstring(xml_text)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    items = []
    entries = root.findall("a:entry", ns)
    if entries:  # Atom
        for e in entries:
            link = e.find("a:link", ns)
            content = e.findtext("a:content", "", ns) or e.findtext("a:summary", "", ns)
            items.append({
                "title": e.findtext("a:title", "", ns),
                "url": link.get("href") if link is not None else "",
                "desc": content,
            })
    else:  # RSS
        for it in root.iter("item"):
            items.append({
                "title": it.findtext("title", ""),
                "url": it.findtext("link", ""),
                "desc": it.findtext("description", ""),
            })
    for it in items:
        text = html.unescape(re.sub(r"<[^>]+>", " ", it["desc"] or ""))
        text = re.sub(r"\s*(Discussion|Link)\s*(\|\s*)?", " ", text)
        it["desc"] = short(text, 120)
        it["title"] = it["title"].strip()
    return items


def product_hunt():
    return parse_feed(fetch("https://www.producthunt.com/feed"))[:PH_COUNT]


# ---------------- Перевод (бесплатно, без ключа) ----------------
_tr_cache = {}


def tr(text):
    text = (text or "").strip()
    if not TRANSLATE_TO or not text:
        return text
    if text in _tr_cache:
        return _tr_cache[text]
    try:
        url = "https://translate.googleapis.com/translate_a/single?" + urllib.parse.urlencode(
            {"client": "gtx", "sl": "auto", "tl": TRANSLATE_TO, "dt": "t", "q": text})
        data = json.loads(fetch(url))
        out = "".join(seg[0] for seg in data[0] if seg and seg[0]).strip() or text
    except Exception as e:
        print("translate failed:", e, file=sys.stderr)
        out = text
    _tr_cache[text] = out
    return out


# ---------------- Сборка сообщения ----------------
def build_sections():
    sections = []
    today = datetime.now(timezone.utc).strftime("%d.%m.%Y")
    sections.append(f"🗞 <b>IT-сводка за {today}</b>")

    try:
        repos = github_trending()
        lines = ["⭐ <b>GitHub Trending</b>"]
        for i, r in enumerate(repos, 1):
            meta = []
            if r.get("lang"):
                meta.append(r["lang"])
            if r.get("today"):
                meta.append(f"+{r['today']}★ сегодня")
            elif r.get("stars"):
                meta.append(f"{r['stars']}★")
            line = f'{i}. <a href="{esc(r["url"])}">{esc(r["name"])}</a>'
            if meta:
                line += f" · <i>{esc(' · '.join(meta))}</i>"
            if r.get("desc"):
                line += f"\n    {esc(tr(r['desc']))}"
            lines.append(line)
        sections.append("\n".join(lines))
    except Exception as e:
        sections.append(f"⭐ GitHub: не удалось загрузить ({esc(str(e))})")

    try:
        shows = hn_search("show_hn", HN_SHOW_COUNT)
        lines = ["🛠 <b>Show HN — новые проекты</b>"]
        for s in shows:
            lines.append(f'• <a href="{esc(s["url"])}">{esc(tr(s["title"]))}</a> '
                         f'<a href="{esc(s["discuss"])}">({s["points"]}▲ {s["comments"]}💬)</a>')
        if len(lines) > 1:
            sections.append("\n".join(lines))
    except Exception as e:
        sections.append(f"🛠 Show HN: не удалось загрузить ({esc(str(e))})")

    try:
        top = hn_search("story", HN_TOP_COUNT, HN_MIN_POINTS)
        lines = ["🔥 <b>Hacker News — главное за сутки</b>"]
        for s in top:
            lines.append(f'• <a href="{esc(s["url"])}">{esc(tr(s["title"]))}</a> '
                         f'<a href="{esc(s["discuss"])}">({s["points"]}▲ {s["comments"]}💬)</a>')
        if len(lines) > 1:
            sections.append("\n".join(lines))
    except Exception as e:
        sections.append(f"🔥 Hacker News: не удалось загрузить ({esc(str(e))})")

    try:
        prods = product_hunt()
        lines = ["🚀 <b>Product Hunt — новинки</b>"]
        for p in prods:
            line = f'• <a href="{esc(p["url"])}">{esc(p["title"])}</a>'
            if p["desc"]:
                line += f" — {esc(tr(p['desc']))}"
            lines.append(line)
        if len(lines) > 1:
            sections.append("\n".join(lines))
    except Exception as e:
        sections.append(f"🚀 Product Hunt: не удалось загрузить ({esc(str(e))})")

    return sections


def split_messages(sections, limit=4000):
    """Telegram ограничивает сообщение 4096 символами — режем по разделам/строкам."""
    msgs, cur = [], ""
    for sec in sections:
        for chunk in ([sec] if len(sec) <= limit else sec.split("\n")):
            add = ("\n\n" if cur else "") + chunk
            if len(cur) + len(add) > limit:
                msgs.append(cur)
                cur = chunk
            else:
                cur += add
    if cur:
        msgs.append(cur)
    return msgs


def send_telegram(text, token, chat_id):
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": "true",
    }).encode()
    with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=30) as r:
        resp = json.loads(r.read())
        if not resp.get("ok"):
            raise RuntimeError(resp)


CHAT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "chat_id.txt")


def resolve_chat_id(token):
    """chat_id из секрета → из файла → автоматически из последнего сообщения боту."""
    cid = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
    if cid:
        return cid
    if os.path.exists(CHAT_FILE):
        cid = open(CHAT_FILE).read().strip()
        if cid:
            return cid
    if not token:
        return ""
    url = f"https://api.telegram.org/bot{token}/getUpdates"
    updates = json.loads(urllib.request.urlopen(url, timeout=30).read()).get("result", [])
    for u in reversed(updates):
        msg = u.get("message") or u.get("edited_message") or {}
        if msg.get("chat", {}).get("id"):
            cid = str(msg["chat"]["id"])
            with open(CHAT_FILE, "w") as f:
                f.write(cid + "\n")
            print("chat_id найден автоматически и сохранён")
            return cid
    raise SystemExit("Не нашёл chat_id: напишите боту любое сообщение и запустите ещё раз.")


def clean_token(raw):
    t = (raw or "").strip().strip('"').strip("'").strip()
    if t.lower().startswith("bot") and ":" in t:
        t = t[3:]
    m = re.search(r"\d{6,}:[A-Za-z0-9_-]{30,}", t)
    return m.group(0) if m else t


def check_token(token):
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{token}/getMe", timeout=30)
    except urllib.error.HTTPError as e:
        raise SystemExit(
            f"Telegram не принял токен (HTTP {e.code}). Длина токена: {len(token)} символов. "
            "Скопируйте токен из @BotFather заново и обновите секрет TELEGRAM_BOT_TOKEN.")


def main():
    token = clean_token(os.environ.get("TELEGRAM_BOT_TOKEN"))
    if token:
        check_token(token)
    chat_id = resolve_chat_id(token)
    messages = split_messages(build_sections())
    if not token or not chat_id:
        print("Нет TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID — печатаю сводку:\n")
        print("\n\n-----\n\n".join(messages))
        return
    for m in messages:
        send_telegram(m, token, chat_id)
        time.sleep(1)
    print(f"Отправлено сообщений: {len(messages)}")


if __name__ == "__main__":
    main()
# run 2026-11-27T18:45:40
