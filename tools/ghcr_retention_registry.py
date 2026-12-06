"""Read-only GitHub package inventory and public GHCR manifest access."""

# Standard Python Libraries
import hashlib
import http.client
import json
from pathlib import Path
import re
import shutil
import ssl
import subprocess  # nosec B404
import sys
import time
from urllib.parse import urlencode, urljoin, urlsplit

# Third-Party Libraries
from ghcr_retention_policy import (
    MEDIA_TYPES,
    OWNER,
    PACKAGES,
    REPOSITORY,
    digest,
    inventory,
    timestamp,
)

ACCEPT = ", ".join(sorted(MEDIA_TYPES))
INDEX = "application/vnd.oci.image.index.v1+json"
MAX_BODY = 16 * 1024 * 1024


def parse_pages(output):
    """Decode concatenated JSON arrays emitted by legacy and current gh."""
    decoder = json.JSONDecoder()
    rows = []
    offset = 0
    count = 0
    while offset < len(output):
        while offset < len(output) and output[offset] in " \t\r\n":
            offset += 1
        if offset == len(output):
            break
        page, offset = decoder.raw_decode(output, offset)
        if not isinstance(page, list) or any(not isinstance(row, dict) for row in page):
            raise ValueError("Unexpected GitHub API pagination format")
        rows.extend(page)
        count += 1
    if not count:
        raise ValueError("Missing GitHub API pagination result")
    return rows


def gh_pages(endpoint):
    """Use authenticated gh pagination without invoking a shell or writes."""
    gh = shutil.which("gh")
    if not gh:
        raise RuntimeError("The authenticated GitHub CLI (gh) is required")
    result = subprocess.run(  # nosec B603
        [
            gh,
            "api",
            "--method",
            "GET",
            "--hostname",
            "github.com",
            "--paginate",
            endpoint,
        ],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    if result.returncode:
        # Report safe diagnostic categories, not raw stderr which may contain
        # credentials, response data or terminal control sequences.
        match = re.search(r"\bHTTP ([1-5][0-9]{2})\b", result.stderr)
        detail = f"HTTP {match.group(1)}" if match else "CLI request failed"
        if "unknown flag:" in result.stderr:
            detail = "unsupported CLI flag"
        raise RuntimeError(
            f"GitHub API {endpoint}: exit {result.returncode} ({detail})"
        )
    return parse_pages(result.stdout)


def package_versions(package):
    """Fetch every package-version page from the configured public package."""
    if package not in PACKAGES:
        raise ValueError("Unexpected package")
    endpoint = f"/users/{OWNER}/packages/container/{package}/versions?per_page=100"
    return inventory(gh_pages(endpoint))


def pull_requests():
    """Collect complete pull request state and closure timestamps."""
    endpoint = f"/repos/{OWNER}/{REPOSITORY}/pulls?state=all&per_page=100"
    prs = {}
    for row in gh_pages(endpoint):
        number = row["number"]
        state = row["state"]
        closed = row.get("closed_at")
        if (
            type(number) is not int
            or number <= 0
            or number in prs
            or state not in {"open", "closed"}
            or (state == "closed" and not closed)
        ):
            raise ValueError("Invalid or duplicate pull request state")
        if closed:
            timestamp(closed)
        prs[number] = {"state": state, "closed_at": closed}
    return prs


def next_page(link, current, expected_path):
    """Follow only same-origin pagination links for the same registry endpoint."""
    if not link:
        return None
    match = re.fullmatch(r'\s*<([^>]+)>\s*;\s*rel="next"\s*', link)
    if not match:
        raise ValueError("Unsupported registry pagination link")
    url = urlsplit(urljoin("https://ghcr.io" + current, match.group(1)))
    if (
        url.scheme != "https"
        or url.netloc != "ghcr.io"
        or url.path != expected_path
        or url.fragment
    ):
        raise ValueError("Unexpected registry pagination destination")
    return url.path + ("?" + url.query if url.query else "")


class Registry:
    """Fetch registry metadata over TLS using a public pull-scoped token."""

    def __init__(self, package, cache=None):
        """Restrict the client to one allowlisted package."""
        if package not in PACKAGES:
            raise ValueError("Unexpected package")
        self.name = f"{OWNER}/{package}"
        self.prefix = f"/v2/{self.name}"
        self.connection = None
        self.token = None
        self.cache = Path(cache) / package if cache is not None else None
        if self.cache is not None:
            self.cache.mkdir(parents=True, exist_ok=True)

    def close(self):
        """Close the active HTTPS connection."""
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def _request(self, path, accept, token=None):
        if self.connection is None:
            self.connection = http.client.HTTPSConnection(
                "ghcr.io", timeout=30, context=ssl.create_default_context()
            )
        headers = {"Accept": accept, "User-Agent": "weewx-ghcr-retention/1"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self.connection.request("GET", path, headers=headers)
        response = self.connection.getresponse()
        body = response.read(MAX_BODY + 1)
        if len(body) > MAX_BODY:
            self.close()
            raise ValueError("Registry response exceeds size limit")
        return response.status, response.headers, body

    def _refresh(self):
        query = urlencode(
            {"service": "ghcr.io", "scope": f"repository:{self.name}:pull"}
        )
        status, _, body = self._request("/token?" + query, "application/json")
        if status != 200:
            raise RuntimeError(f"GHCR pull-token request returned HTTP {status}")
        self.token = json.loads(body)["token"]
        if not isinstance(self.token, str) or not self.token:
            raise ValueError("Missing registry pull token")

    def get(self, path, accept):
        """Retry bounded transient failures and refresh expired pull tokens."""
        for attempt in range(4):
            try:
                if not self.token:
                    self._refresh()
                status, headers, body = self._request(path, accept, self.token)
                if status == 401:
                    self.token = None
                elif status not in {429, 500, 502, 503, 504}:
                    return status, headers, body
            except (OSError, http.client.HTTPException):
                self.close()
            if attempt < 3:
                time.sleep(2**attempt)
        raise RuntimeError(f"Registry request exhausted retries: {path}")

    def manifest(self, key, live=False):
        """Fetch or reuse digest-verified bytes; live checks bypass the cache."""
        digest(key)
        path = self.cache / key[7:] if self.cache is not None else None
        if not live and path is not None and path.is_file():
            body = path.read_bytes()
            headers = {}
        else:
            status, headers, body = self.get(
                f"{self.prefix}/manifests/{key}", ACCEPT
            )
            if status != 200:
                raise RuntimeError(f"Manifest {key}: HTTP {status}")
        if len(body) > MAX_BODY:
            raise ValueError("Cached manifest exceeds size limit")
        if "sha256:" + hashlib.sha256(body).hexdigest() != key:
            raise ValueError(f"Manifest digest mismatch: {key}")
        document = json.loads(body)
        media_type = headers.get("Content-Type", "").split(";", 1)[0].strip()
        kind = document.get("mediaType", media_type)
        if kind not in MEDIA_TYPES or (
            media_type in MEDIA_TYPES and media_type != kind
        ):
            raise ValueError(f"Unsupported or inconsistent manifest type: {key}")
        if (
            kind != "application/vnd.oci.artifact.manifest.v1+json"
            and document.get("schemaVersion") != 2
        ):
            raise ValueError(f"Unsupported manifest schema: {key}")
        document["mediaType"] = kind
        if path is not None and "mediaType" in json.loads(body):
            path.write_bytes(body)
        return document

    def verify_tag(self, tag, key):
        """Confirm a live tag points to the inventoried manifest digest."""
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", tag):
            raise ValueError("Unsupported registry tag")
        status, _, body = self.get(f"{self.prefix}/manifests/{tag}", ACCEPT)
        if status != 200 or "sha256:" + hashlib.sha256(body).hexdigest() != key:
            raise ValueError(f"Registry tag digest mismatch: {tag}")

    def tags(self):
        """Enumerate the live registry tags independently of GitHub inventory."""
        endpoint = self.prefix + "/tags/list"
        path = endpoint + "?n=100"
        seen = set()
        tags = set()
        while path:
            if path in seen:
                raise ValueError("Registry tag pagination loop")
            seen.add(path)
            status, headers, body = self.get(path, "application/json")
            if status != 200:
                raise RuntimeError(f"Registry tag listing: HTTP {status}")
            document = json.loads(body)
            values = document.get("tags")
            if document.get("name") != self.name or not isinstance(values, list):
                raise ValueError("Unexpected registry tag listing")
            if (
                any(not isinstance(tag, str) or not tag for tag in values)
                or len(set(values)) != len(values)
                or tags.intersection(values)
            ):
                raise ValueError("Duplicate or invalid registry tag")
            tags.update(values)
            path = next_page(headers.get("Link"), path, endpoint)
        return tags

    def referrers(self, key):
        """Read OCI referrer pages or signal the standard tag-index fallback."""
        endpoint = f"{self.prefix}/referrers/{digest(key)}"
        path = endpoint
        seen = set()
        refs = set()
        while path:
            if path in seen:
                raise ValueError("Registry referrer pagination loop")
            seen.add(path)
            status, headers, body = self.get(path, INDEX)
            if status in {404, 405} and len(seen) == 1:
                return None
            if status != 200:
                raise RuntimeError(f"Referrers for {key}: HTTP {status}")
            document = json.loads(body)
            if (
                document.get("mediaType") != INDEX
                or document.get("schemaVersion") != 2
                or not isinstance(document.get("manifests"), list)
            ):
                raise ValueError("Invalid OCI referrers response")
            for item in document["manifests"]:
                target = digest(item["digest"])
                if target in refs:
                    raise ValueError("Duplicate referrer across registry pages")
                refs.add(target)
            path = next_page(headers.get("Link"), path, endpoint)
        return refs


def registry_graph(package, versions):
    """Resolve all manifests and referrers; validate the independent tag list."""
    registry = Registry(package)
    expected_tags = {tag for row in versions.values() for tag in row["tags"]}
    manifests = {}
    refs = {}
    fallback = 0
    try:
        if registry.tags() != expected_tags:
            raise ValueError("Registry tags disagree with GitHub package inventory")
        for index, key in enumerate(sorted(versions), 1):
            manifests[key] = registry.manifest(key)
            children = registry.referrers(key)
            if children is None:
                # The OCI fallback index and legacy Cosign tags are included
                # in the independently checked, complete manifest inventory.
                # The policy graph links them to their subjects by tag.
                fallback += 1
                children = set()
            refs[key] = children
            if index % 100 == 0:
                print(f"{package}: {index}/{len(versions)} manifests", file=sys.stderr)
        for key, row in sorted(versions.items()):
            for tag in row["tags"]:
                registry.verify_tag(tag, key)
        if registry.tags() != expected_tags:
            raise ValueError("Registry tags changed during inspection")
    finally:
        registry.close()
    return manifests, refs, fallback
