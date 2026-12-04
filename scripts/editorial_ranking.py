"""Explainable newsworthiness estimates; no paid calls or reader tracking.

Headline signals rank candidates, never establish facts or approve publication.
The source/evidence checks in auto_editorial remain mandatory.
"""
import re
from collections import Counter
from datetime import timedelta
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
from collect import canonical_url
from collect_popularity import LISTS

SAST = ZoneInfo("Africa/Johannesburg")
VERSION = "interest-popularity-v2"
STOP = set("the a an and or for of to in on as at by with from after over across "
           "africa african south north east west new says said announces announced "
           "report reports company companies its this that into million billion".split())
IMPACT = (
    (24, "Household or economy-wide impact", r"\b(interest rates?|repo rate|policy rate|inflation|cost of living|income tax|vat|fuel prices?|electricity tariffs?|minimum wage|gdp|sovereign debt|debt restructuring)\b"),
    (20, "Rules affecting businesses or customers", r"\b(regulat\w*|competition commission|antitrust|central bank|reserve bank|tax reform|tariffs?|gazetted|data protection)\b"),
    (18, "Investment, funding or ownership change", r"\b(funding|financing|investment|invests?|acquir\w*|acquisition|merger|takeover|ipo|stock exchange listing|lend|loan)\b"),
    (18, "Essential services or productive capacity", r"\b(power grid|electricity|solar|railway|rail|ports?|broadband|fibre|fiber|connectivity|data cent(?:re|er)|factory|manufacturing|refinery|mobile money|remittances?)\b"),
    (20, "Jobs, losses or service disruption", r"\b(layoffs?|retrench\w*|job cuts?|jobs|insolvency|bankrupt\w*|liquidat\w*|cyberattack|data breach|outage|shutdown|recall|mining fatalities|mine deaths|industrial accident)\b"),
    (12, "Company performance or market movement", r"\b(earnings|profits?|revenue|dividend|bond yields?|exchange rate|currency|share price|stock market)\b"),
)
CONFIRMED = re.compile(r"\b(approves?|approved|signs?|signed|secures?|secured|raises?|raised|acquires?|acquired|completes?|completed|launches|launched|opens|opened|cuts|cut|increases?|increased|gazetted|suspends?|suspended|announces?|announced)\b", re.I)
TENTATIVE = re.compile(r"\b(may|might|could|plans?|planned|propos\w*|aims?|eyes|seeks?|rumou?rs?|predict\w*|forecast\w*|expected|heading|urges?|denies?|not yet)\b", re.I)
COMMENTARY = re.compile(r"\b(opinion|commentary|editorial|interview|podcast|webinar|awards?|anniversary|sponsored|advertorial|celebrates?|birthday|football|celebrity)\b", re.I)
HYPE = re.compile(r"\b(shocking|you won't believe|must.buy|stocks? to buy|get rich|best stocks?|price prediction|top \d+ picks)\b", re.I)
AMOUNT = re.compile(r"(?:US\$|USD|ZAR|NGN|KES|EUR|GBP|R(?=\d)|[\$€£₦])\s*\d[\d,.]*\s*(?:trillion|billion|million|bn|mn|m)\b", re.I)
AFRICA = re.compile(r"\b(africa\w*|south africa\w*|nigeri\w*|keny\w*|egypt\w*|ghana\w*|ethiopi\w*|morocc\w*|tanzani\w*|ugand\w*|rwand\w*|zambi\w*|zimbabw\w*|botswan\w*|namibi\w*|angol\w*|congo\w*|mozambiqu\w*|senegal\w*|tunisi\w*|algeri\w*|cameroon\w*|mauriti\w*|sadc|ecowas|afcfta)\b", re.I)


def stamp(row):
    from datetime import datetime
    value = row.get("publishedAt") or row.get("collectedAt")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else None
    except (AttributeError, ValueError, TypeError):
        return None


def publisher(row):
    try:
        return (urlsplit(row["sources"][0]["url"]).hostname or "").lower().removeprefix("www.")
    except (KeyError, IndexError, TypeError, ValueError):
        return ""


def tokens(headline):
    return {t for t in re.findall(r"[a-z0-9]+", headline.lower()) if len(t) > 2 and t not in STOP}


def same_event(a, b):
    """Conservative coverage signal; matching publishers are deduplicated later.

    Avoid grouping a proposed deal with a signed deal, or conflicting figures.
    This is not corroboration: publications can share the same original source.
    """
    ah, bh = a.get("headline", ""), b.get("headline", "")
    if not ah or not bh or bool(TENTATIVE.search(ah)) != bool(TENTATIVE.search(bh)):
        return False
    if ah.casefold() == bh.casefold():
        return True
    def names(title):
        return {name.lower() for name in re.findall(r"\b[A-Z][A-Za-z0-9]{2,}\b", title)
                if name.lower() not in STOP and not AFRICA.fullmatch(name)}
    a_names, b_names = names(ah), names(bh)
    if a_names and b_names and not a_names.intersection(b_names):
        return False
    an, bn = set(re.findall(r"\d+(?:[.,]\d+)*", ah)), set(re.findall(r"\d+(?:[.,]\d+)*", bh))
    if an and bn and an != bn:
        return False
    x, y = tokens(ah), tokens(bh)
    shared = x & y
    return len(shared) >= 5 and len(shared) / max(1, len(x | y)) >= .65


def popularity_signal(row, popularity, now):
    if not isinstance(popularity, dict) or popularity.get("version") != 1:
        return None
    entries = popularity.get("articles", {})
    if not isinstance(entries, dict):
        return None
    spec = LISTS.get(row.get("sourceId"))
    if not spec:
        return None
    for source in row.get("sources", []):
        signal = entries.get(canonical_url(source.get("url", "")))
        if (not isinstance(signal, dict) or signal.get("sourceId") != row.get("sourceId")
                or signal.get("listUrl") != spec["url"] or signal.get("label") != spec["label"]):
            continue
        observed = stamp({"publishedAt": signal.get("observedAt")})
        if observed and timedelta(0) <= now - observed <= timedelta(hours=12):
            return signal
    return None


def rank_candidates(candidates, rows, attempts, now, popularity=None):
    """Return rows and auditable score breakdowns in estimated-interest order."""
    today = now.astimezone(SAST).date()
    used = [a for a in attempts.values() if stamp({"publishedAt": a.get("started_at")})
            and stamp({"publishedAt": a.get("started_at")}).astimezone(SAST).date() == today]
    sources = Counter(a.get("source_id") for a in used)
    topics = Counter(a.get("category") for a in used)
    countries = Counter(a.get("country") for a in used)
    recent = [r for r in rows if r.get("kind") == "syndicated" and r.get("status") == "published"
              and stamp(r) and timedelta(0) <= now - stamp(r) <= timedelta(hours=48)]
    scores = {}
    for row in candidates:
        headline = row.get("headline", "")
        signals = {}
        def add(label, value):
            if value:
                signals[label] = value
        matches = [(points, label) for points, label, pattern in IMPACT if re.search(pattern, headline, re.I)]
        # Cap topic signals so keyword-packed headlines cannot stack every weight.
        remaining = 36
        for points, label in sorted(matches, reverse=True):
            value = min(points, remaining)
            add(label, value)
            remaining -= value
        if matches:
            add("Explicit African relevance", 18 if AFRICA.search(headline) else 0)
            add("Reported concrete development", 10 if CONFIRMED.search(headline) and not TENTATIVE.search(headline) else 0)
            # No currency conversion or bigger nominal-currency preference.
            add("Quantified financial development", 5 if AMOUNT.search(headline) else 0)
            add("Cross-border reach", 6 if re.search(r"\b(cross.border|pan.african|afcfta|continent.wide|across africa)\b", headline, re.I) else 0)
        else:
            add("No clear business-impact signal", -15)
        age = (now - stamp(row)).total_seconds() / 3600
        add("Freshness", round(max(0, 12 * (1 - age / 48)), 2))
        hosts = {publisher(r) for r in recent if same_event(row, r)} - {""}
        add("Coverage by multiple publishers", min(12, max(0, len(hosts) - 1) * 6))
        popular = popularity_signal(row, popularity, now)
        add("Listed as popular by the publisher", 18 if popular else 0)
        add("Tentative development or forecast", -8 if TENTATIVE.search(headline) else 0)
        add("Commentary, promotion or general-interest format", -30 if COMMENTARY.search(headline) else 0)
        add("Clickbait or investment-pick wording", -35 if HYPE.search(headline) else 0)
        add("Publisher already attempted today", -min(12, sources[row.get("sourceId")] * 4))
        add("Topic already attempted today", -min(6, topics[row.get("category")] * 2))
        if row.get("country") not in (None, "", "Pan-African", "Africa"):
            add("Country already attempted today", -min(4, countries[row["country"]] * 2))
        scores[row["id"]] = {"version": VERSION, "score": round(sum(signals.values()), 2), "signals": signals}
        if popular:
            scores[row["id"]]["popularity"] = popular
    ordered = sorted(candidates, key=lambda r: (-scores[r["id"]]["score"], -stamp(r).timestamp(), r["id"]))
    return ordered, scores
