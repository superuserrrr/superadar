"""Read bounded RSS, Atom and Synology release notes from the publisher list."""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from defusedxml.ElementTree import fromstring

MAX_FEED_BYTES = 3_000_000


def https_url(url):
    try:
        parts = urlsplit(url)
        if (parts.scheme == "https" and parts.hostname and not parts.username
                and not parts.password and parts.port in (None, 443)):
            return parts
    except ValueError:
        pass
    return None


class PublisherRedirects(HTTPRedirectHandler):
    def __init__(self, host):
        self.host = host

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = https_url(newurl)
        if not parts or parts.hostname != self.host:
            raise ValueError("Redirección fuera del dominio configurado")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class ArticleText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "iframe", "template", "noscript"}:
            self.hidden += 1
        if tag in {"p", "br", "li", "div", "h2", "h3", "blockquote"} and not self.hidden:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style", "iframe", "template", "noscript"}:
            self.hidden = max(0, self.hidden - 1)
        if tag in {"p", "div", "li", "blockquote"} and not self.hidden:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def plain_text(markup):
    parser = ArticleText()
    parser.feed(markup)
    parser.close()
    return "\n\n".join(line for line in
                       (" ".join(line.split()) for line in "".join(parser.parts).splitlines()) if line)


def publication_time(value):
    for parse in (datetime.fromisoformat, parsedate_to_datetime):
        try:
            date = parse(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            return int(date.timestamp())
        except (ValueError, TypeError, OverflowError, OSError):
            continue
    return None


def canonical_url(link, feed):
    url = urljoin(feed, link)
    if url.startswith("http://"):
        upgraded = https_url("https://" + url.removeprefix("http://"))
        if upgraded and upgraded.hostname == urlsplit(feed).hostname:
            url = upgraded.geturl()
    parts = https_url(url)
    if not parts:
        return None
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
             if not key.lower().startswith("utm_") and key.lower() not in {"fbclid", "gclid", "mc_cid", "mc_eid"}]
    return urlunsplit(("https", parts.hostname, parts.path or "/", urlencode(sorted(query)), ""))


def read_entries(payload, feed, publisher_host=None):
    root = fromstring(payload, forbid_dtd=False, forbid_entities=True, forbid_external=True)
    tag = lambda node: node.tag.rsplit("}", 1)[-1]
    if tag(root) not in {"rss", "feed", "RDF"}:
        raise ValueError("La fuente no devuelve RSS o Atom")
    articles = []
    for entry in (node for node in root.iter() if tag(node) in {"item", "entry"}):
        if publisher_host:
            publisher = next((https_url(element.get("url", "")) for element in entry
                              if tag(element) == "source"), None)
            if not publisher or publisher.hostname != publisher_host:
                continue
        fields = {}
        links = []
        for element in entry:
            key = tag(element)
            if key == "link" and element.get("rel", "alternate") == "alternate":
                links.append(element.get("href") or element.text)
            if element.tag == "{http://search.yahoo.com/mrss/}group":
                fields.setdefault("media_description", element.findtext("{http://search.yahoo.com/mrss/}description"))
            else:
                fields.setdefault(key, "".join(element.itertext()).strip())
        url = next((candidate for link in links if link
                    if (candidate := canonical_url(link.strip(), feed))), None)
        published = next((date for key in ("pubDate", "published", "date", "updated")
                          if (date := publication_time(fields.get(key, ""))) is not None), None)
        title = plain_text(fields.get("title", ""))
        if publisher_host:
            title = title.removesuffix(f" - {fields['source']}")
            summary, full_text = "", ""
        else:
            summary = plain_text(fields.get("summary") or fields.get("description")
                                 or fields.get("media_description") or "")[:900]
            full_text = plain_text(fields.get("encoded") or fields.get("content") or "")[:16000]
        if url and published is not None and title:
            articles.append(dict(url=url, published=published, title=title[:280],
                                 summary=summary or full_text[:900], body=full_text or summary,
                                 full_text=bool(full_text and len(full_text) > len(summary))))
    return articles


def bounded_response(request):
    with build_opener(PublisherRedirects(urlsplit(request.full_url).hostname)).open(request, timeout=9) as response:
        payload = response.read(MAX_FEED_BYTES + 1)
    if len(payload) > MAX_FEED_BYTES:
        raise ValueError("Respuesta demasiado grande")
    return payload


def read_synology_releases(payload, source):
    package = source["synology_package"]
    data = json.loads(payload)
    if data["identify"] != package or data["type"] != "Package":
        raise ValueError("El catálogo de Synology devolvió otro paquete")
    versions = data["info"]["versions"]["DSM"]["7_x_series"]
    if not isinstance(versions, list):
        raise ValueError("Listado de versiones de Synology inválido")
    releases = []
    for release in versions:
        version = release.get("version")
        markup = release.get("content")
        if not isinstance(version, str) or not isinstance(markup, str):
            continue
        stable = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)-(\d+)", version)
        published = publication_time(release.get("publish_date", ""))
        if not stable or release.get("beta") is True or published is None:
            continue
        content = plain_text(markup)
        if not content or re.search(
            r"\bthis (?:update|version|release) (?:was|has been|is) (?:recalled|withdrawn)\b",
            content, re.IGNORECASE,
        ):
            continue
        body = content[:16000]
        summary = body[:900]
        link = f"https://www.synology.com/es-es/releaseNote/{package}?model=DS224%2B&os=DSM&version=7_x_series"
        article = dict(url=f"{link}#ver_{stable[4]}", title=f"{source['name']} {version}",
                       published=published, summary=summary, body=body, full_text=len(body) > len(summary))
        releases.append((published, tuple(map(int, stable.groups())), article))
    return [max(releases, key=lambda release: release[:2])[2]] if releases else []


def fetch(source):
    url = source["url"]
    try:
        parts = https_url(url)
        if not parts:
            raise ValueError("URL HTTPS inválida")
        accept = "application/json" if source.get("synology_package") else (
            "application/rss+xml, application/atom+xml, application/xml, text/xml"
        )
        request = Request(url, headers={"User-Agent": "SuperRadar/0.1 (lector RSS personal)",
                                        "Accept": accept})
        payload = bounded_response(request)
        entries = (read_synology_releases(payload, source) if source.get("synology_package") else
                   read_entries(payload, url, source.get("publisher_host")))
        return source, entries, None
    except Exception as error:
        return source, [], f"{type(error).__name__}: {error}"[:180]


def fetch_all(sources):
    with ThreadPoolExecutor(max_workers=4) as executor:
        yield from executor.map(fetch, sources)
