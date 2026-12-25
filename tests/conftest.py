"""Shared fixtures. All data is fictitious and only loopback connections are possible."""
from __future__ import annotations

import socket

import pytest

import cv


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    real_connect = socket.socket.connect

    def connect(self, address):
        if address[0] != "127.0.0.1":
            raise AssertionError(f"test tried to reach the network: {address}")
        return real_connect(self, address)

    def getaddrinfo(host, port, *args, **kwargs):
        if host != "127.0.0.1":
            raise AssertionError(f"test tried to resolve a host: {host}")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (host, port))]

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)


@pytest.fixture
def root(tmp_path, monkeypatch):
    """An empty project root, so that tests never touch the real candidates/."""
    monkeypatch.setattr(cv, "ROOT", tmp_path)
    return tmp_path


def make_pdf(pages: list[list[tuple[int, int, str]]], trailer: str = "", info: str = "") -> bytes:
    """Build a minimal PDF from pages of (x, y, text) items."""
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages)))
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, items in enumerate(pages):
        stream = "\n".join(f"BT /F1 10 Tf {x} {y} Td ({t}) Tj ET" for x, y, t in items)
        objects.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>"
        )
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    if info:
        objects.append(info)
        trailer += f" /Info {len(objects)} 0 R"
    out, offsets = "%PDF-1.4\n", []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{obj}\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n"
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R{trailer} >>\n"
    return (out + f"startxref\n{xref}\n%%EOF\n").encode("latin-1")
