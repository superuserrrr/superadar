"""Recent, actionable notices from the configured official feeds."""
import re
from urllib.parse import urlsplit


ADVISORY_SOURCES = {"synology", "bitcoin-core"}
ADVISORY_MAX_AGE = 48 * 3600
SYNOLOGY_PRODUCTS = (
    "diskstation manager", "dsm", "ds224+", "synology photos", "synology drive",
    "synology calendar", "container manager", "secure signin service", "central management system",
)


def security_notices(source, entries, now):
    notices = {}
    for article in sorted(entries, key=lambda entry: entry["published"], reverse=True):
        if not 0 <= now - article["published"] <= ADVISORY_MAX_AGE:
            continue
        url = urlsplit(article["url"])
        text = f'{article["title"]} {article["summary"]}'.casefold()
        if source == "synology":
            reference = re.search(r"\bSynology-SA-\d{2}:\d+\b", article["title"], re.IGNORECASE)
            if (url.hostname != "www.synology.com" or "/support/security/" not in url.path
                    or not reference or not any(product in text for product in SYNOLOGY_PRODUCTS)):
                continue
            title = f"Aviso {reference.group()}"
        elif source == "bitcoin-core":
            reference = re.search(r"\bCVE-\d{4}-\d+\b", article["title"], re.IGNORECASE)
            fixed = any(phrase in text for phrase in ("fix was released", "fixed in", "patched in", "security fix"))
            if url.hostname != "bitcoincore.org" or not reference or not fixed:
                continue
            title = f"Corrección de seguridad · {reference.group().upper()}"
        else:
            return []
        notices.setdefault(article["url"], {
            "source": source, "title": title, "url": article["url"], "published": article["published"],
        })
        if len(notices) == 2:
            break
    return list(notices.values())
