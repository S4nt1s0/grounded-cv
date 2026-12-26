"""One public web page -> raw/web_<host>_<path>-<hash6>.md.

URLs are untrusted: only public http/https hosts are contacted. Each hop is resolved once,
every resolved address is checked, and the connection goes to that checked address, so DNS
cannot change between the check and the request.
"""
from __future__ import annotations

import ipaddress
import re
import socket
import threading
import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from urllib.parse import SplitResult, urljoin, urlsplit, urlunsplit

import certifi
import idna
import tinycss2
import urllib3
from bs4 import BeautifulSoup
from bs4.element import NavigableString, Tag
from requests.utils import requote_uri
from soupsieve import SelectorSyntaxError

from scripts.lib.io import (
    MD_HINT,
    IngestError,
    RawDocument,
    Section,
    or_missing,
    short_hash,
    slugify,
    truncate,
)

ALLOWED_PORTS = {"http": 80, "https": 443}
CONNECT_TIMEOUT = 10
READ_TIMEOUT = 10
TOTAL_TIMEOUT = 30
MAX_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 5
MAX_TEXT_CHARS = 200_000
MAX_LINKS = 200
LOW_TEXT_CHARS = 200

HTML_TYPES = {"text/html", "application/xhtml+xml"}
_REDIRECT_CODES = {301, 302, 303, 307, 308}
_DROPPED_TAGS = ["script", "style", "noscript", "template", "svg", "iframe", "object"]
_BLOCK_TAGS = [
    "address", "article", "aside", "blockquote", "dd", "div", "dl", "dt", "figcaption",
    "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "li", "main",
    "nav", "ol", "p", "pre", "section", "table", "tr", "ul",
]  # fmt: skip
_HIDDEN_STYLE_RE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|(?:opacity|font-size)\s*:\s*0(?:\.0+)?(?![.\d])"
    r"|(?<![\w-])(?:left|top|text-indent)\s*:\s*-\d{3,}",
    re.IGNORECASE,
)
_SHOWN_STYLE_RE = re.compile(r"display\s*:\s*(?!none)\w|visibility\s*:\s*visible", re.IGNORECASE)
MAX_CSS_RULES = 2000
_BLOCKED_V6 = [ipaddress.ip_network("2002::/16"), ipaddress.ip_network("64:ff9b::/96")]


@dataclass
class Page:
    url: str
    body: bytes
    content_type: str
    charset: str | None
    last_modified: str | None
    warnings: list[str]


# ── URL and address checks ───────────────────────────────────────────────────


def display_url(url: str) -> str:
    """URL for messages, without credentials, query or fragment (they may hold secrets)."""
    try:
        parts = urlsplit(url)
        return urlunsplit((parts.scheme, parts.netloc.rpartition("@")[2], parts.path, "", ""))
    except ValueError:
        return "<invalid URL>"


def parse_url(url: str) -> SplitResult:
    """Validate a URL and return it normalized (ASCII host, quoted path, no fragment)."""
    if re.search(r"[\x00-\x20\x7f\\]", url):
        raise IngestError("invalid URL: it contains spaces, backslashes or control characters")
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise IngestError("invalid URL") from None
    if parts.scheme not in ALLOWED_PORTS:
        raise IngestError("only http:// and https:// URLs are accepted")
    if not host:
        raise IngestError("invalid URL: missing host")
    if parts.username is not None or parts.password is not None:
        raise IngestError("URLs with embedded credentials are not accepted")
    if port not in (None, 80, 443):
        raise IngestError(f"port {port} is not allowed; only 80 and 443 are")
    if not host.isascii():
        try:
            host = idna.encode(host, uts46=True).decode()
        except idna.IDNAError:
            raise IngestError("invalid URL: bad internationalized host") from None
    netloc = f"[{host}]" if ":" in host else host
    if port not in (None, ALLOWED_PORTS[parts.scheme]):
        netloc += f":{port}"
    quoted = urlsplit(requote_uri(urlunsplit(("", "", parts.path or "/", parts.query, ""))))
    return SplitResult(parts.scheme, netloc, quoted.path, quoted.query, "")


def is_public_address(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return False
    if ip.version == 6:
        # Transition ranges embed an IPv4 address that could be private.
        return not (ip.is_site_local or ip.ipv4_mapped or any(ip in n for n in _BLOCKED_V6))
    return True


def resolve_public(host: str, port: int) -> list[str]:
    """Resolve a host and return its addresses, rejecting it if any is not public."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise IngestError(f"could not resolve host {host!r}") from None
    addresses = list(dict.fromkeys(str(info[4][0]) for info in infos))
    if not addresses:
        raise IngestError(f"could not resolve host {host!r}")
    if not all(is_public_address(a) for a in addresses):
        raise IngestError(f"blocked: {host!r} resolves to a private or non-public address")
    return addresses


# ── Fetching ─────────────────────────────────────────────────────────────────


def _open(address: str, port: int, parts: SplitResult):
    """Send the request to an already checked address; TLS still verifies the host name."""
    timeout = urllib3.Timeout(connect=CONNECT_TIMEOUT, read=READ_TIMEOUT)
    if parts.scheme == "https":
        pool = urllib3.HTTPSConnectionPool(
            address,
            port,
            timeout=timeout,
            cert_reqs="CERT_REQUIRED",
            ca_certs=certifi.where(),
            server_hostname=parts.hostname,
            assert_hostname=parts.hostname,
        )
    else:
        pool = urllib3.HTTPConnectionPool(address, port, timeout=timeout)
    return pool.urlopen(
        "GET",
        urlunsplit(("", "", parts.path, parts.query, "")),
        headers={
            "Host": parts.netloc,
            "User-Agent": "cv-claude-optimizer",
            "Accept": "text/html,application/xhtml+xml,text/plain;q=0.8",
            "Accept-Encoding": "gzip",
        },
        redirect=False,
        retries=False,
        preload_content=False,
    )


def _request(parts: SplitResult):
    port = parts.port or ALLOWED_PORTS[parts.scheme]
    error: Exception | None = None
    for address in resolve_public(parts.hostname, port):
        try:
            return _open(address, port, parts)
        except urllib3.exceptions.SSLError:
            raise IngestError("TLS certificate verification or handshake failed") from None
        except (urllib3.exceptions.HTTPError, OSError) as exc:
            error = exc  # try the next address, e.g. when IPv6 is not available
    if isinstance(error, urllib3.exceptions.TimeoutError):
        raise IngestError("timed out while contacting the site")
    raise IngestError(f"could not connect to {parts.hostname!r} ({type(error).__name__})")


def _read_body(response, deadline: float) -> bytes:
    encoding = response.headers.get("Content-Encoding", "identity").strip().lower()
    if encoding not in ("", "identity", "gzip", "deflate"):
        raise IngestError("unsupported content encoding")
    body = bytearray()
    try:
        for chunk in response.stream(8192, decode_content=True):
            body += chunk
            if len(body) > MAX_BYTES:
                raise IngestError(f"page is larger than {MAX_BYTES // 1024 // 1024} MB")
            if time.monotonic() > deadline:
                raise IngestError(f"page took longer than {TOTAL_TIMEOUT} seconds")
    except urllib3.exceptions.TimeoutError:
        raise IngestError("timed out while reading the page") from None
    except (urllib3.exceptions.HTTPError, OSError) as exc:
        raise IngestError(f"connection failed while reading ({type(exc).__name__})") from None
    return bytes(body)


def _fetch(url: str, deadline: float) -> Page:
    parts = parse_url(url)
    warnings: list[str] = []
    for _ in range(MAX_REDIRECTS + 1):
        response = _request(parts)
        try:
            status = response.status
            location = response.headers.get("Location")
            if status in _REDIRECT_CODES and location:
                target = parse_url(urljoin(parts.geturl(), location))
                if parts.scheme == "https" and target.scheme == "http":
                    warnings.append("redirected from https to unencrypted http")
                parts = target
                continue
            if status != 200:
                raise IngestError(f"the site returned HTTP {status}")
            header = response.headers.get("Content-Type", "")
            content_type = header.partition(";")[0].strip().lower()
            if content_type not in HTML_TYPES | {"text/plain"}:
                raise IngestError(
                    f"unsupported content type {content_type or 'unknown'!r}; "
                    "download documents and pass them with --docs"
                )
            charset = re.search(r"charset\s*=\s*[\"']?([\w.:-]+)", header, re.IGNORECASE)
            return Page(
                url=parts.geturl(),
                body=_read_body(response, deadline),
                content_type=content_type,
                charset=charset.group(1) if charset else None,
                last_modified=response.headers.get("Last-Modified"),
                warnings=warnings,
            )
        finally:
            response.close()
    raise IngestError(f"more than {MAX_REDIRECTS} redirects")


def fetch(url: str) -> Page:
    """Fetch a page under a hard total time limit.

    Socket timeouts only bound each read, and DNS has none, so a server that drips bytes
    could stall for hours. The work runs in a daemon thread that is abandoned on expiry.
    """
    outcome: list[Page | BaseException] = []

    def work() -> None:
        try:
            outcome.append(_fetch(url, time.monotonic() + TOTAL_TIMEOUT))
        except BaseException as exc:  # re-raised in the calling thread
            outcome.append(exc)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(TOTAL_TIMEOUT)
    if not outcome:
        raise IngestError(f"page took longer than {TOTAL_TIMEOUT} seconds")
    if isinstance(outcome[0], BaseException):
        raise outcome[0]
    return outcome[0]


# ── Extraction ───────────────────────────────────────────────────────────────


def _tidy(text: str) -> str:
    lines = (" ".join(line.split()) for line in text.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _hidden_by_css(soup: BeautifulSoup) -> list[Tag]:
    """Elements hidden by the <style> of the page. An element that another rule shows is kept.

    It does not evaluate the cascade, conditions such as @media, or external style sheets.
    """
    css = "\n".join(tag.get_text() for tag in soup("style"))
    hidden: dict[int, Tag] = {}
    shown: set[int] = set()
    rules = [r for r in tinycss2.parse_stylesheet(css, True, True) if r.type == "qualified-rule"]
    for rule in rules[:MAX_CSS_RULES]:
        style = tinycss2.serialize(rule.content)
        hides, shows = _HIDDEN_STYLE_RE.search(style), _SHOWN_STYLE_RE.search(style)
        if not (hides or shows):
            continue
        try:
            found = soup.select(tinycss2.serialize(rule.prelude))
        except (SelectorSyntaxError, NotImplementedError, ValueError):
            continue  # e.g. ::before
        if hides:
            hidden.update((id(tag), tag) for tag in found)
        else:
            shown.update(map(id, found))
    return [tag for key, tag in hidden.items() if key not in shown and tag.name not in ("html", "body")]


def extract_html(page: Page) -> tuple[list[Section], int, list[str]]:
    """Return (sections, number of visible characters, warnings)."""
    warnings: list[str] = []
    soup = BeautifulSoup(page.body, "html.parser", from_encoding=page.charset)
    title = soup.title.get_text() if soup.title else None
    meta = soup.find("meta", attrs={"name": re.compile(r"^description$", re.IGNORECASE)})
    description = meta.get("content") if meta else None
    language = soup.html.get("lang") if soup.html else None

    styled = _hidden_by_css(soup)
    for tag in soup(_DROPPED_TAGS):
        tag.decompose()
    hidden = soup.find_all(
        lambda t: t.has_attr("hidden") or _HIDDEN_STYLE_RE.search(str(t.get("style", "")))
    )
    known = {id(tag) for tag in hidden}
    hidden += [tag for tag in styled if not tag.decomposed and id(tag) not in known]
    if hidden:
        warnings.append(f"skipped {len(hidden)} hidden page elements")
    for tag in hidden:
        tag.decompose()

    root = soup.body or soup
    if root is soup and soup.head:
        soup.head.decompose()

    links: dict[str, str] = {}
    for anchor in root.find_all("a", href=True):
        try:
            target = urljoin(page.url, str(anchor["href"]).strip())
            scheme = urlsplit(target).scheme
        except ValueError:
            continue
        if scheme in ("http", "https", "mailto", "tel"):
            links.setdefault(target, " ".join(anchor.get_text(" ").split()))

    # Source line breaks are not visual ones: collapse them, then mark the block tags.
    for string in list(root.find_all(string=True)):
        if type(string) is NavigableString:
            string.replace_with(re.sub(r"\s+", " ", string))
    for tag in root.find_all("br"):
        tag.replace_with("\n")
    for tag in root.find_all(["td", "th"]):
        tag.append(" ")
    for tag in root.find_all(_BLOCK_TAGS):
        tag.insert(0, "\n- " if tag.name == "li" else "\n")
        tag.append("\n")
    text = _tidy(root.get_text())

    shown = [f"- {label or or_missing(None)}: {url}" for url, label in links.items()]
    if len(shown) > MAX_LINKS:
        warnings.append("link list truncated")
        shown = shown[:MAX_LINKS] + [f"[truncated: {MAX_LINKS} of {len(links)} links]"]
    info = (
        f"- Title: {or_missing(title)}\n- Description: {or_missing(description)}\n"
        f"- Declared language: {or_missing(language)}"
    )
    sections = [
        Section("page-info", "Page information", info),
        Section("content", "Visible text", text),
        Section("links", "Links", "\n".join(shown)),
    ]
    return sections, len(text), warnings


def raw_name(url: str) -> str:
    """File name from the requested URL, so that ingesting it again updates the same file."""
    parts = parse_url(url)
    host = slugify(parts.hostname.replace(".", "-")) or "host"
    path = slugify(parts.path, 40) or "index"
    return f"web_{host}_{path}-{short_hash(parts.geturl())}.md"


def ingest_web(url: str) -> RawDocument:
    name = raw_name(url)
    page = fetch(url)
    if page.content_type == "text/plain":
        try:
            text = page.body.decode(page.charset or "utf-8", errors="replace")
        except LookupError:
            text = page.body.decode("utf-8", errors="replace")
        sections, size, warnings = [Section("content", "Plain text", text)], len(text.strip()), []
    else:
        try:
            sections, size, warnings = extract_html(page)
        except RecursionError:
            raise IngestError("the page is nested too deeply to be parsed") from None
    if not size:
        raise IngestError("no visible text, the page probably needs JavaScript")

    warnings = page.warnings + warnings
    partial = False
    if size < LOW_TEXT_CHARS:
        partial = True
        warnings.append(
            f"only {size} characters of text, the page may need JavaScript; "
            f"if something is missing, {MD_HINT}"
        )
    for section in sections:
        section.text, cut = truncate(section.text, MAX_TEXT_CHARS)
        if cut:
            partial = True
            warnings.append(f"section {section.id} truncated")

    requested = parse_url(url).geturl()
    if requested != page.url:
        warnings.append(f"redirected from {requested}")
    try:
        date = parsedate_to_datetime(page.last_modified).isoformat()
    except (TypeError, ValueError):
        date = None
    return RawDocument(
        name=name,
        source_type="web",
        origin=page.url,
        sections=sections,
        source_date=date,
        source_date_kind="http_last_modified" if date else None,
        partial=partial,
        warnings=warnings,
    )
