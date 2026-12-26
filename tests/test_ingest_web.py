import gzip
import socket
import threading
import time

import pytest
import urllib3

from scripts import ingest_web as web
from scripts.lib.io import IngestError

PUBLIC = "93.184.215.14"
HTML = "<html lang=en><head><title>Jane</title></head><body>{}</body></html>"
FILLER = "<p>" + "Lorem ipsum dolor. " * 20 + "</p>"


def reply(body=HTML.format(FILLER), status=200, **headers):
    data = body.encode() if isinstance(body, str) else body
    fields = {"Content-Type": "text/html; charset=utf-8"}
    fields.update({k.replace("_", "-"): v for k, v in headers.items()})
    return urllib3.HTTPResponse(
        body=__import__("io").BytesIO(data), status=status, headers=fields, preload_content=False
    )


@pytest.fixture
def site(monkeypatch):
    """Fake DNS and transport. Unknown hosts resolve to a public address."""
    dns, pages, opened = {}, {}, []

    def getaddrinfo(host, port, *args, **kwargs):
        addresses = dns.get(host, [PUBLIC])
        if isinstance(addresses, Exception):
            raise addresses
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in addresses]

    def fake_open(address, port, parts):
        opened.append((address, port, parts.hostname))
        outcome = pages[parts.geturl()]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(web, "_open", fake_open)
    return dns, pages, opened


# ── URL and address policy ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd", "ftp://a.example/", "javascript:alert(1)", "a.example", "http://",
        "http://user:pw@a.example/", "http://a.example:8080/", "http://a.example:x/",
        "http://a.example/a b", "http://a.example\\@b.example/", "http://a.example/\r\nX: y",
    ],
)  # fmt: skip
def test_rejected_urls(site, url):
    with pytest.raises(IngestError):
        web.ingest_web(url)
    assert site[2] == []


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1",
        "0.0.0.0", "224.0.0.1", "255.255.255.255", "::1", "::", "fe80::1", "fe80::1%eth0",
        "fc00::1", "fec0::1", "ff02::1", "::ffff:10.0.0.1", "::ffff:8.8.8.8", "::127.0.0.1",
        "2002:7f00:1::", "64:ff9b::7f00:1", "2001:0:1::1",
    ],
)  # fmt: skip
def test_non_public_addresses(site, address):
    assert not web.is_public_address(address)
    site[0]["a.example"] = [PUBLIC, address]  # one bad address is enough
    with pytest.raises(IngestError, match="blocked"):
        web.ingest_web("https://a.example/")
    assert site[2] == []


def test_public_addresses():
    assert web.is_public_address(PUBLIC)
    assert web.is_public_address("2606:4700:4700::1111")


def test_redirect_to_private_address_is_blocked(site):
    dns, pages, opened = site
    dns["internal.example"] = ["192.168.1.1"]
    pages["https://a.example/"] = reply("", 302, Location="http://internal.example/admin")
    with pytest.raises(IngestError, match="blocked"):
        web.ingest_web("https://a.example/")
    assert [o[2] for o in opened] == ["a.example"]


def test_redirect_to_other_scheme_is_blocked(site):
    site[1]["https://a.example/"] = reply("", 302, Location="file:///etc/passwd")
    with pytest.raises(IngestError, match="only http"):
        web.ingest_web("https://a.example/")


def test_connection_uses_the_checked_address_despite_dns_rebinding(site, monkeypatch):
    answers = iter([[PUBLIC], ["127.0.0.1"]])
    calls = []

    def getaddrinfo(host, port, *args, **kwargs):
        calls.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in next(answers)]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    site[1]["https://a.example/"] = reply()
    web.ingest_web("https://a.example/")
    assert calls == ["a.example"]
    assert site[2] == [(PUBLIC, 443, "a.example")]


def test_redirects_are_followed_up_to_a_limit(site):
    pages = site[1]
    pages["https://a.example/"] = reply("", 301, Location="/b")
    pages["https://a.example/b"] = reply("", 302, Location="http://b.example/")
    pages["http://b.example/"] = reply()
    doc = web.ingest_web("https://a.example/")
    assert doc.origin == "http://b.example/"
    assert doc.name == web.raw_name("https://a.example/")
    assert "redirected from https to unencrypted http" in doc.warnings
    assert "redirected from https://a.example/" in doc.warnings

    pages["https://loop.example/"] = reply("", 302, Location="/")
    with pytest.raises(IngestError, match="more than 5 redirects"):
        web.ingest_web("https://loop.example/")


# ── Real transport, against a loopback server ────────────────────────────────


@pytest.fixture
def server():
    """Serve one raw response; yields (start, received)."""
    listener = socket.create_server(("127.0.0.1", 0))
    received = []

    def start(chunks, delay=0.0):
        def run():
            connection, _ = listener.accept()
            with connection:
                received.append(connection.recv(65536).decode())
                try:
                    for chunk in chunks:
                        connection.sendall(chunk)
                        time.sleep(delay)
                except OSError:
                    pass

        threading.Thread(target=run, daemon=True).start()
        return listener.getsockname()[1]

    yield start, received
    listener.close()


HEAD = b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n"


def use_server(monkeypatch, port):
    real_open = web._open
    monkeypatch.setattr(web, "resolve_public", lambda host, _port: ["127.0.0.1"])
    monkeypatch.setattr(web, "_open", lambda address, _port, parts: real_open(address, port, parts))


def test_request_goes_to_the_address_with_the_original_host(server, monkeypatch):
    start, received = server
    use_server(monkeypatch, start([HEAD + b"\r\n" + HTML.format(FILLER).encode()]))
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    web.ingest_web("http://a.example/x?q=1")
    assert received[0].startswith("GET /x?q=1 HTTP/1.1\r\n")
    assert "Host: a.example\r\n" in received[0]


def test_size_limit_applies_after_decompression(server, monkeypatch):
    bomb = gzip.compress(b"a" * (web.MAX_BYTES + 1))
    assert len(bomb) < 100_000
    use_server(monkeypatch, server[0]([HEAD + b"Content-Encoding: gzip\r\n\r\n" + bomb]))
    with pytest.raises(IngestError, match="larger than 5 MB"):
        web.ingest_web("http://a.example/")


def test_total_time_limit_stops_a_slow_drip(server, monkeypatch):
    monkeypatch.setattr(web, "TOTAL_TIMEOUT", 0.5)
    use_server(monkeypatch, server[0]([HEAD + b"\r\n"] + [b"a"] * 100, delay=0.05))
    started = time.monotonic()
    with pytest.raises(IngestError, match="longer than"):
        web.ingest_web("http://a.example/")
    assert time.monotonic() - started < 2


# ── Errors and extraction ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("outcome", "message"),
    [
        (lambda: reply(status=404), "HTTP 404"),
        (lambda: reply(Content_Type="application/pdf"), "unsupported content type.*--docs"),
        (lambda: reply(Content_Encoding="br"), "unsupported content encoding"),
        (lambda: reply(HTML.format("<script>x</script>")), "no visible text"),
        (lambda: urllib3.exceptions.SSLError("x"), "TLS"),
        (lambda: urllib3.exceptions.ConnectTimeoutError("x"), "timed out"),
        (lambda: urllib3.exceptions.ProtocolError("x"), "could not connect"),
    ],
)
def test_clear_errors(site, outcome, message):
    site[1]["https://a.example/"] = outcome()
    with pytest.raises(IngestError, match=message):
        web.ingest_web("https://a.example/")


def test_unresolvable_host(site):
    site[0]["a.example"] = socket.gaierror("x")
    with pytest.raises(IngestError, match="could not resolve"):
        web.ingest_web("https://a.example/")


def test_extraction(site):
    body = HTML.format(
        "<h1>Jane\n  Doe</h1><!-- secret comment --><div>Built <b>tools</b></div><div>Next</div>"
        "<p style='display: none'>hidden words</p><p hidden>also hidden</p><script>code()</script>"
        "<ul><li>Python</li><li>Go</li></ul><a href='/cv'>My CV</a><a href='javascript:x'>no</a>"
        + FILLER
    )
    site[1]["https://a.example/"] = reply(body, Last_Modified="Wed, 01 Jan 2025 00:00:00 GMT")
    doc = web.ingest_web("https://a.example/#top")
    info, content, links = (s.text for s in doc.sections)
    assert "Title: Jane" in info and "Description: [not provided]" in info
    assert "Jane Doe\n" in content and "Built tools\n" in content
    assert "- Python\n" in content
    for absent in ("secret", "hidden words", "also hidden", "code()"):
        assert absent not in content
    assert links == "- My CV: https://a.example/cv"
    assert "skipped 2 hidden page elements" in doc.warnings
    assert doc.source_date == "2025-01-01T00:00:00+00:00"
    assert not doc.partial


@pytest.mark.parametrize(
    ("style", "kept"),
    [("opacity:0", False), ("font-size: 0px", False), ("opacity: 0.0;", False), ("opacity:0.8", True),
     ("font-size:0.9em", True)],
)
def test_invisible_styles(site, style, kept):
    site[1]["https://a.example/"] = reply(HTML.format(f"<p style='{style}'>marker</p>{FILLER}"))
    assert ("marker" in web.ingest_web("https://a.example/").sections[1].text) is kept


@pytest.mark.parametrize(
    ("css", "kept"),
    [
        (".x { display: none }", False),
        ("div > .x, .y { font-size:0 }", False),
        (".x { position:absolute; left:-9999px }", False),
        (".x { margin-left:-100px }", True),
        (".x { display:none } .x.on { display:block }", True),
        ("@media print { .x { display:none } }", True),
        (".x::before { display:none } }} .z {", True),
    ],
)
def test_hidden_by_style_sheet(site, css, kept):
    body = f"<style>{css}</style><div><p class='x on'>marker</p></div>{FILLER}"
    site[1]["https://a.example/"] = reply(HTML.format(body))
    doc = web.ingest_web("https://a.example/")
    assert ("marker" in doc.sections[1].text) is kept
    assert ("skipped 1 hidden page elements" in doc.warnings) is not kept


def test_little_text_is_marked_partial(site):
    site[1]["https://a.example/"] = reply(HTML.format("Loading"))
    doc = web.ingest_web("https://a.example/")
    assert doc.partial and "JavaScript" in doc.warnings[0]


def test_raw_names():
    names = {web.raw_name(u) for u in (
        "https://a.example/", "https://a.example/about", "https://a.example/?p=1",
        "https://a.example/?p=2",
    )}  # fmt: skip
    assert len(names) == 4
    assert web.raw_name("https://A.example#x") == web.raw_name("https://a.example/")
    assert web.raw_name("https://a.example/about").startswith("web_a-example_about-")


def test_display_url_hides_secrets():
    assert web.display_url("https://u:p@a.example/x?token=1#f") == "https://a.example/x"
