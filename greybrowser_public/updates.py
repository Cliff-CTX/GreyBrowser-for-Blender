"""Find and verify GreyBrowser Blender installers published on GitHub."""

from dataclasses import dataclass
import hashlib
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
import re
import stat
import tempfile
import tomllib
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import ZipFile


REPOSITORY = "Cliff-CTX/GreyBrowser-for-Blender"
RELEASES_URL = f"https://github.com/{REPOSITORY}/releases"
TAG = re.compile(r"v?(\d+\.\d+\.\d+)")
ASSET_HOSTS = {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}
MAX_ARCHIVE_BYTES = 8 * 1024 * 1024
UPDATE_FILES = {"LICENSE", "LICENSE.txt", "README.md", "blender_manifest.toml", "material_mapping.dat"}


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    digest: str
    size: int


def version_key(value):
    return tuple(map(int, value.split(".")))


def newer_release(releases, installed):
    candidates = []
    current = version_key(installed)
    if not isinstance(releases, list):
        raise ValueError("GitHub returned an unexpected release list")
    for release in releases:
        tag = release.get("tag_name", "")
        match = TAG.fullmatch(tag)
        if not match or release.get("draft") or release.get("prerelease") or version_key(match[1]) <= current:
            continue
        version = match[1]
        filename = f"greybrowser_public-{version}.zip"
        url = f"{RELEASES_URL}/download/{tag}/{filename}"
        for asset in release.get("assets", ()):
            digest = asset.get("digest") or ""
            size = asset.get("size", 0)
            if (asset.get("name") == filename and asset.get("browser_download_url") == url
                    and re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
                    and isinstance(size, int) and 0 < size <= MAX_ARCHIVE_BYTES):
                candidates.append(Release(version, url, digest[7:], size))
    return max(candidates, key=lambda item: version_key(item.version), default=None)


def checked_url(url, hosts):
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc not in hosts:
        raise ValueError("Unexpected GitHub update URL")


def request(url, hosts, *, timeout):
    class Redirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            checked_url(newurl, hosts)
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    checked_url(url, hosts)
    return build_opener(Redirect()).open(Request(url, headers={
        "User-Agent": "GreyBrowser-Blender",
        "Accept": "application/vnd.github+json" if "api.github.com" in hosts else "application/octet-stream",
    }), timeout=timeout)


def check(installed):
    url = f"https://api.github.com/repos/{REPOSITORY}/releases?per_page=20"
    with request(url, {"api.github.com"}, timeout=8) as response:
        payload = response.read(2 * 1024 * 1024 + 1)
    if len(payload) > 2 * 1024 * 1024:
        raise ValueError("GitHub release list is too large")
    return newer_release(json.loads(payload), installed)


def validate_archive(data, release):
    if len(data) != release.size or hashlib.sha256(data).hexdigest() != release.digest:
        raise ValueError("The update size or checksum did not match GitHub")
    with ZipFile(BytesIO(data)) as archive:
        entries = archive.infolist()
        names = {entry.filename for entry in entries}
        if (len(names) != len(entries) or sum(entry.file_size for entry in entries) > MAX_ARCHIVE_BYTES
                or {"__init__.py", "blender_manifest.toml"} - names):
            raise ValueError("Invalid GreyBrowser update archive")
        for entry in entries:
            name = entry.filename
            path = PurePosixPath(name)
            if (len(path.parts) != 1 or path.name != name or "\\" in name or ":" in name
                    or entry.is_dir() or stat.S_ISLNK(entry.external_attr >> 16)
                    or not (name.endswith(".py") or name in UPDATE_FILES)):
                raise ValueError(f"Unexpected file in the update archive: {name}")
        manifest = tomllib.loads(archive.read("blender_manifest.toml").decode("utf-8"))
        if (manifest.get("id") != "greybrowser_public" or manifest.get("type") != "add-on"
                or manifest.get("version") != release.version):
            raise ValueError("The archive does not match the GreyBrowser release")


def download(directory, release):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"greybrowser_public-{release.version}.zip"
    with tempfile.TemporaryDirectory(dir=directory) as temporary:
        staging = Path(temporary) / destination.name
        with request(release.url, ASSET_HOSTS, timeout=20) as response:
            data = response.read(release.size + 1)
        validate_archive(data, release)
        staging.write_bytes(data)
        staging.replace(destination)
    return destination
