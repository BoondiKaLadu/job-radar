"""Free alert channels: Gmail email, Telegram bot, ntfy push, WhatsApp via CallMeBot.

Each alert carries: company, position, deadline (or posted date), pay, and the direct link.
A channel without its secret is skipped quietly, so you can enable any subset.

Result contract (pipeline.send_alerts relies on it): every channel returns a string that is either
'sent N/M' (N delivered of M attempted), 'error: <ExceptionClassName>', or 'skipped ...' / 'held ...'.
Private Hunter contacts are rendered only in the email (private=True), never on phone channels.
"""
from __future__ import annotations

import html
import logging
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from urllib.parse import quote

from . import evidence
from .config import secret
from .http import Http

log = logging.getLogger("radar.notify")


MAX_MISSES = 2  # connection failures in a row before a channel is given up for this run


def _fmt_date(value) -> str:
    if not value:
        return ""
    return str(value)[:10]


def describe(item: dict, private: bool = False) -> dict:
    """Uniform alert fields from a job / funding / event dict.

    private=True (email only) adds the Hunter contacts found for funded startups.
    """
    kind = item.get("_kind")
    if kind == "job":
        comp = item.get("comp") or {}
        pay = ""
        if comp.get("lpa_low"):
            pay = f"₹{comp['lpa_low']:g}–{comp['lpa_high']:g} LPA" + (" (est.)" if comp.get("source") != "posted" else "")
        deadline = (_fmt_date((item.get("extra") or {}).get("deadline")) or _fmt_date(item.get("deadline"))
                    or "not stated (apply early)")
        lines = [f"Deadline: {deadline}", f"Location: {item.get('location') or '-'}", f"Pay: {pay or 'not posted'}",
                 f"Posted: {_fmt_date(item.get('posted_at')) or _fmt_date(item.get('first_seen'))}"]
        if item.get("fresher_why"):
            lines.append(f"Level: {evidence.explain(item)[0]}")
        for e in (item.get("emails") or [])[:1]:
            lines.append(f"Email (from the posting): {e}")
        return {"head": f"💼 {item['company']} — {item['title']}", "lines": lines,
                "url": item.get("official_url") or item.get("url", ""), "label": "Apply"}
    if kind == "funding":
        bits = [b for b in (item.get("round", "").replace("-", " ").title(), item.get("amount_text")) if b]
        lines = [f"Round: {' · '.join(bits) or 'undisclosed'}", f"Region: {item.get('region') or '-'}"]
        if item.get("headcount"):
            lines.append(f"Team: ~{item['headcount']} people")
        car = item.get("careers") or {}
        if car.get("url"):
            lines.append(f"Open roles: {car.get('open_roles', 0)} → {car['url']}")
        if private:
            for c in (item.get("contacts_private") or [])[:3]:
                if c.get("email"):
                    lines.append(f"{c.get('role') or 'Contact'}: {c.get('name') or '-'} <{c['email']}>")
        dl = _fmt_date(item.get("deadline"))
        lines.append(f"Deadline: {dl}" if dl else "Deadline: none — apply / email the founders now")
        return {"head": f"🚀 Funded: {item['company']}", "lines": lines, "url": item.get("url", ""), "label": "Read news"}
    # event
    deadline = _fmt_date(item.get("registration_close") or item.get("end") or item.get("start")) or "see page"
    return {"head": f"🏆 {item.get('name')}", "lines": [f"By: {item.get('organizer') or '-'}", f"Deadline: {deadline}",
                                                     f"Why: {item.get('priority_reason') or item.get('kind')}"],
            "url": item.get("url", ""), "label": "Open"}


def plain_text(items: list[dict], site_url: str = "", private: bool = False) -> str:
    parts = []
    for it in items:
        d = describe(it, private)
        parts.append("\n".join([d["head"], *d["lines"], d["url"]]))
    if site_url:
        parts.append(f"All results: {site_url}")
    return "\n\n".join(parts)


# ------------------------------------------------------------------ email

def send_email(to: str, subject: str, items: list[dict], site_url: str = "") -> str:
    user, pwd = secret("SMTP_USER"), secret("SMTP_APP_PASSWORD")
    if not (user and pwd and to):
        return "skipped (SMTP_USER / SMTP_APP_PASSWORD / email not set)"
    rows = []
    for it in items:
        d = describe(it, private=True)
        rows.append(
            f"<div style='padding:12px 0;border-bottom:1px solid #ddd'><b>{html.escape(d['head'])}</b><br>"
            + "<br>".join(html.escape(l) for l in d["lines"])
            + f"<br><a href='{html.escape(d['url'])}'>{d['label']} →</a></div>")
    body = (f"<div style='font-family:system-ui,sans-serif;max-width:640px'>{''.join(rows)}"
            + (f"<p><a href='{html.escape(site_url)}'>Open Job Radar</a></p>" if site_url else "") + "</div>")
    msg = MIMEMultipart("alternative")
    msg["Subject"], msg["From"], msg["To"] = subject, user, to
    msg.attach(MIMEText(plain_text(items, site_url, private=True), "plain", "utf-8"))
    msg.attach(MIMEText(body, "html", "utf-8"))
    host = secret("SMTP_HOST") or "smtp.gmail.com"
    with smtplib.SMTP_SSL(host, 465, timeout=30) as s:
        s.login(user, pwd)
        refused = s.sendmail(user, [to], msg.as_string())
    return "sent 0/1" if refused else "sent 1/1"


# --------------------------------------------------------------- telegram

def send_telegram(http: Http, items: list[dict], site_url: str = "") -> str:
    token, chat = secret("TELEGRAM_BOT_TOKEN"), secret("TELEGRAM_CHAT_ID")
    if not (token and chat):
        return "skipped (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set)"
    sent = misses = 0
    for it in items:
        d = describe(it)
        text = f"<b>{html.escape(d['head'])}</b>\n" + "\n".join(html.escape(l) for l in d["lines"])
        payload = {"chat_id": chat, "text": text[:4000], "parse_mode": "HTML",
                   "link_preview_options": {"is_disabled": True}}
        if d["url"]:
            payload["reply_markup"] = {"inline_keyboard": [[{"text": d["label"], "url": d["url"]}]]}
        try:
            r = http.post(f"https://api.telegram.org/bot{token}/sendMessage", json=payload)
        except Exception as exc:  # noqa: BLE001
            log.warning("telegram item failed: %s", type(exc).__name__)  # never the message: it can hold the token
            misses += 1
            if misses >= MAX_MISSES:
                break
            continue
        misses = 0
        if r.status_code == 200:
            sent += 1
            it["_sent"] = True  # the caller marks exactly these as delivered; the rest is offered again next run
        else:
            log.warning("telegram HTTP %s: %s", r.status_code, r.text[:200])
    return f"sent {sent}/{len(items)}"


# ------------------------------------------------------------------- ntfy

def send_ntfy(http: Http, items: list[dict]) -> str:
    topic = secret("NTFY_TOPIC")
    if not topic:
        return "skipped (NTFY_TOPIC not set)"
    sent = misses = 0
    for it in items:
        d = describe(it)
        headers = {"Title": d["head"].encode("utf-8").decode("latin-1", "ignore")[:200] or "Job Radar", "Tags": "briefcase"}
        if d["url"]:
            headers["Click"] = quote(d["url"], safe=":/?#[]@!$&'()*+,;=%~")  # headers must be ASCII
        try:
            r = http.post(f"https://ntfy.sh/{quote(topic)}", data="\n".join(d["lines"]).encode("utf-8"), headers=headers)
        except Exception as exc:  # noqa: BLE001
            log.warning("ntfy item failed: %s", type(exc).__name__)  # never the message: it can hold the topic
            misses += 1
            if misses >= MAX_MISSES:
                break  # the service is down: what was not sent stays pending for the next run
            continue
        misses = 0
        if r.status_code == 200:
            sent += 1
            it["_sent"] = True  # the caller marks exactly these as delivered; the rest is offered again next run
        else:
            log.warning("ntfy HTTP %s", r.status_code)
    return f"sent {sent}/{len(items)}"


# --------------------------------------------------------- whatsapp (free)

def send_whatsapp(http: Http, phone: str, items: list[dict], site_url: str = "") -> str:
    key = secret("CALLMEBOT_APIKEY")
    if not (key and phone):
        return "skipped (CALLMEBOT_APIKEY / phone not set)"
    digits = "".join(ch for ch in phone if ch.isdigit())
    # CallMeBot is rate-limited; send one combined message per run
    text = plain_text(items[:8], site_url)[:1500]
    r = http.get(f"https://api.callmebot.com/whatsapp.php?phone=%2B{digits}&text={quote(text)}&apikey={quote(key)}")
    # CallMeBot answers HTTP 200 even for a bad key / unregistered phone; the body says so.
    body = r.text or ""
    ok = r.status_code == 200 and "APIKey" not in body and not any(w in body.lower() for w in ("error", "invalid"))
    if not ok:
        log.warning("whatsapp (CallMeBot) not delivered: HTTP %s", r.status_code)
    return f"sent {int(ok)}/1"


def channels(cfg: dict) -> dict:
    """Which alert channels are set up, for the Status tab: {name: "on" | "off" | "not set up"}. Never any value."""
    a, prof = cfg["alerts"], cfg["profile"]
    ready = {"ntfy": secret("NTFY_TOPIC"), "email": secret("SMTP_USER") and secret("SMTP_APP_PASSWORD") and prof.get("email"),
             "telegram": secret("TELEGRAM_BOT_TOKEN") and secret("TELEGRAM_CHAT_ID"),
             "whatsapp": secret("CALLMEBOT_APIKEY") and prof.get("phone")}
    on = {"whatsapp": a.get("whatsapp_callmebot")}
    return {k: "off" if not on.get(k, a.get(k)) else "on" if v else "not set up" for k, v in ready.items()}


def send_all(cfg: dict, http: Http, subject: str, items: list[dict], site_url: str = "") -> dict:
    if not items:
        return {}
    a, prof = cfg["alerts"], cfg["profile"]
    results = {}
    for name, enabled, fn in (
        ("email", a.get("email"), lambda: send_email(prof.get("email", ""), subject, items, site_url)),
        ("telegram", a.get("telegram"), lambda: send_telegram(http, items, site_url)),
        ("ntfy", a.get("ntfy"), lambda: send_ntfy(http, items)),
        ("whatsapp", a.get("whatsapp_callmebot"), lambda: send_whatsapp(http, prof.get("phone", ""), items, site_url)),
    ):
        if not enabled:
            continue
        try:
            results[name] = fn()
        except Exception as exc:  # noqa: BLE001
            # never put str(exc) in results: it can embed URLs carrying the phone number / API keys
            log.debug("%s alert failed: %r", name, exc)
            results[name] = f"error: {type(exc).__name__}"
    return results
