"""GitHub profile and repositories -> raw/github.md.

Private repositories are included only when the token belongs to the requested user and has
access to them.

The token is optional. It is read only from GITHUB_TOKEN, sent only to api.github.com, and
never written to files or messages.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit

import requests
from requests.auth import AuthBase

from scripts.lib.io import (
    MD_HINT,
    IngestError,
    RawDocument,
    Section,
    or_missing,
    slugify,
    truncate,
)

API_HOST = "api.github.com"
API = f"https://{API_HOST}"
TIMEOUT = (10, 20)  # connect, read (seconds)
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_README_CHARS = 20_000
MAX_REDIRECTS = 3
PER_PAGE = 100
JSON_TYPE = "application/vnd.github+json"
RAW_TYPE = "application/vnd.github.raw+json"

_USERNAME_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_-]{0,38})")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_.-]+")


class RateLimitError(IngestError):
    pass


class NotFoundError(IngestError):
    pass


class _TokenAuth(AuthBase):
    """Also set without a token: an explicit auth stops requests from reading ~/.netrc."""

    def __init__(self, token: str | None):
        self._token = token

    def __call__(self, request):
        if self._token and urlsplit(request.url).hostname == API_HOST:
            request.headers["Authorization"] = f"Bearer {self._token}"
        return request


def _read_token() -> str | None:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        return None
    if not _TOKEN_RE.fullmatch(token):
        raise IngestError("GITHUB_TOKEN contains unexpected characters; check its value")
    return token


class GitHubClient:
    def __init__(self, token: str | None = None):
        self._has_token = bool(token)
        self._session = requests.Session()
        self._session.auth = _TokenAuth(token)
        self._session.headers.update(
            {"User-Agent": "cv-claude-optimizer", "X-GitHub-Api-Version": "2022-11-28"}
        )

    def get_json(self, path: str, expected: type):
        body = self._get(path, JSON_TYPE)
        try:
            data = json.loads(body)
        except ValueError:
            raise IngestError("GitHub returned an invalid JSON response") from None
        if not isinstance(data, expected):
            raise IngestError("GitHub returned an unexpected response")
        return data

    def get_text(self, path: str) -> str:
        return self._get(path, RAW_TYPE).decode("utf-8", errors="replace")

    def _get(self, path: str, accept: str) -> bytes:
        url = API + path
        for _ in range(MAX_REDIRECTS + 1):
            try:
                with self._session.get(
                    url,
                    headers={"Accept": accept},
                    timeout=TIMEOUT,
                    allow_redirects=False,
                    stream=True,
                ) as response:
                    if response.status_code in (301, 302, 307, 308):
                        # Renamed users and repositories redirect within the API.
                        url = urljoin(url, response.headers.get("Location", ""))
                        parts = urlsplit(url)
                        if parts.scheme != "https" or parts.netloc != API_HOST:
                            raise IngestError("GitHub redirected outside its API; aborted")
                        continue
                    self._check_status(response)
                    return self._read(response)
            except requests.Timeout:
                raise IngestError("timed out while contacting GitHub") from None
            except requests.RequestException as exc:
                raise IngestError(
                    f"could not reach GitHub ({type(exc).__name__}); check your connection"
                ) from None
        raise IngestError("too many redirects from GitHub")

    @staticmethod
    def _read(response: requests.Response) -> bytes:
        body = bytearray()
        for chunk in response.iter_content(65536):
            body += chunk
            if len(body) > MAX_RESPONSE_BYTES:
                raise IngestError("GitHub response is too large")
        return bytes(body)

    def _check_status(self, response: requests.Response) -> None:
        status, headers = response.status_code, response.headers
        if status == 200:
            return
        if status == 401:
            raise IngestError("GitHub rejected GITHUB_TOKEN; renew it or unset it")
        if status == 404:
            raise NotFoundError("not found on GitHub")
        if status in (403, 429) and (
            status == 429
            or headers.get("X-RateLimit-Remaining") == "0"
            or "Retry-After" in headers
        ):
            message = "GitHub rate limit reached"
            if headers.get("Retry-After", "").isdigit():
                message += f"; retry in {headers['Retry-After']} seconds"
            elif headers.get("X-RateLimit-Reset", "").isdigit():
                reset = datetime.fromtimestamp(int(headers["X-RateLimit-Reset"]), timezone.utc)
                message += f"; retry after {reset:%Y-%m-%d %H:%M:%S} UTC"
            if not self._has_token:
                message += " (setting GITHUB_TOKEN raises the limit)"
            raise RateLimitError(message)
        raise IngestError(f"GitHub returned HTTP {status}")


def _fields(pairs: list[tuple[str, object]]) -> str:
    return "\n".join(f"- {label}: {or_missing(value)}" for label, value in pairs)


def _yes_no(value: object) -> str | None:
    return None if value is None else ("yes" if value else "no")


def _profile_section(user: dict) -> Section:
    return Section(
        "profile",
        "GitHub profile",
        _fields(
            [
                ("Login", user.get("login")),
                ("Name", user.get("name")),
                ("Bio", user.get("bio")),
                ("Company", user.get("company")),
                ("Location", user.get("location")),
                ("Public email", user.get("email")),
                ("Website", user.get("blog")),
                ("URL", user.get("html_url")),
                ("Account created", user.get("created_at")),
                ("Public repositories", user.get("public_repos")),
            ]
        ),
    )


def _owns_token(client: GitHubClient, login: str) -> bool:
    try:
        return str(client.get_json("/user", dict).get("login")).lower() == login.lower()
    except RateLimitError:
        raise
    except IngestError:
        return False  # e.g. app tokens, which do not represent a user


def _list_repos(client: GitHubClient, login: str, own: bool) -> list[dict]:
    """List owned repositories. With the user's own token (`own`), private ones too."""
    base = "/user/repos?affiliation=owner" if own else f"/users/{login}/repos?type=owner"
    repos: list[dict] = []
    page = 1
    while True:
        batch = client.get_json(
            f"{base}&sort=pushed&per_page={PER_PAGE}&page={page}", list
        )
        repos += [r for r in batch if isinstance(r, dict) and (own or not r.get("private"))]
        if len(batch) < PER_PAGE:
            return repos
        page += 1


def _repo_basics(repo: dict) -> str:
    license_info = repo.get("license") or {}
    return _fields(
        [
            ("URL", repo.get("html_url")),
            ("Visibility", "private" if repo.get("private") else "public"),
            ("Description", repo.get("description")),
            ("Homepage", repo.get("homepage")),
            ("Main language (GitHub estimate)", repo.get("language")),
            ("Topics", ", ".join(repo.get("topics") or [])),
            ("License", license_info.get("name")),
            ("Created", repo.get("created_at")),
            ("Last push", repo.get("pushed_at")),
            ("Stars", repo.get("stargazers_count")),
            ("Fork", _yes_no(repo.get("fork"))),
            ("Archived", _yes_no(repo.get("archived"))),
        ]
    )


def ingest_github(username: str, top_repos: int = 10, include_forks: bool = False) -> RawDocument:
    if not _USERNAME_RE.fullmatch(username):
        raise IngestError(f"invalid GitHub username: {username!r}")
    token = _read_token()
    client = GitHubClient(token)
    try:
        user = client.get_json(f"/users/{username}", dict)
    except NotFoundError:
        raise IngestError(f"GitHub user {username!r} does not exist") from None
    login = str(user.get("login") or username)
    if not _USERNAME_RE.fullmatch(login):
        raise IngestError("GitHub returned an unexpected response")

    own = token is not None and _owns_token(client, login)
    repos = _list_repos(client, login, own)
    private = sum(bool(r.get("private")) for r in repos)
    warnings = []
    # Always shown, so that nobody assumes that everything on GitHub was read.
    if private:
        reason = f"{private} private repositories included; those your token cannot access are not"
    elif own:
        reason = "no private repositories included: GITHUB_TOKEN gave access to none"
    elif token:
        reason = f"private repositories not included: GITHUB_TOKEN does not belong to {login}"
    else:
        reason = "private repositories not included: they need your own GITHUB_TOKEN (see README)"
    warnings.append(f"{reason}. For anything missing, organization repositories too, {MD_HINT}")
    if not include_forks:
        forks = sum(bool(r.get("fork")) for r in repos)
        repos = [r for r in repos if not r.get("fork")]
        if forks:
            warnings.append(f"{forks} forks excluded (github.include_forks is false)")
    repos.sort(key=lambda r: str(r.get("pushed_at") or ""), reverse=True)

    sections = [
        Section(
            "scope",
            "Scope of this extraction",
            f"Repositories owned by the user, {private} of them private. Organization "
            "repositories and contributions to other projects are not included"
            f"{'' if private else ', and no private repository was accessible'}.\n"
            "Owning a repository does not prove authorship of all its code.\n"
            f"README and language details cover the {min(top_repos, len(repos))} most recently "
            f"pushed of {len(repos)} listed repositories.",
        ),
        _profile_section(user),
    ]

    partial = False
    rate_limited: str | None = None

    def fetch(what: str, call) -> str:
        """Run one detail request; a failure is recorded in place, not hidden."""
        nonlocal partial, rate_limited
        if rate_limited is None:
            try:
                return call()
            except NotFoundError:
                return or_missing(None)
            except RateLimitError as exc:
                rate_limited = str(exc)
                warnings.append(f"details incomplete from {what}: {exc}")
            except IngestError as exc:
                partial = True
                warnings.append(f"{what}: {exc}")
                return f"[unreadable: {exc}]"
        partial = True
        return "[unreadable: GitHub rate limit reached]"

    for index, repo in enumerate(repos):
        name = str(repo.get("name") or "")
        text = _repo_basics(repo)
        if index < top_repos and re.fullmatch(r"[A-Za-z0-9_.-]+", name):
            base = f"/repos/{login}/{name}"

            def languages() -> str:
                data = client.get_json(f"{base}/languages", dict)
                return ", ".join(f"{k} ({v})" for k, v in data.items()) or or_missing(None)

            def readme() -> str:
                content, cut = truncate(client.get_text(f"{base}/readme"), MAX_README_CHARS)
                if cut:
                    warnings.append(f"{name}: README truncated")
                return or_missing(content)

            text += f"\n- Languages (bytes of code): {fetch(f'{name} languages', languages)}"
            text += f"\n\nREADME:\n\n{fetch(f'{name} README', readme)}"
        else:
            text += "\n- Details: [not retrieved: outside github.top_repos]"
        # Repository names are unique per owner; the index only guards the slug collisions.
        section_id = f"repo-{slugify(name, 100) or index}"
        if any(s.id == section_id for s in sections):
            section_id += f"-{index}"
        sections.append(Section(section_id, name or or_missing(None), text))

    return RawDocument(
        name="github.md",
        source_type="github",
        origin=str(user.get("html_url") or f"https://github.com/{login}"),
        sections=sections,
        source_date=user.get("updated_at"),
        source_date_kind="github_profile_updated" if user.get("updated_at") else None,
        partial=partial,
        warnings=warnings,
    )
