"""Read-only GitHub Releases checks for the Windows portable build."""
from dataclasses import dataclass
import hashlib
import hmac
import json
import re


_VERSION = re.compile(r'v?(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})(?:-(alpha|preview)\.(0|[1-9][0-9]{0,8}))?')
_SHA256 = re.compile(r'sha256:([a-fA-F0-9]{64})')


@dataclass(frozen=True)
class Release:
    tag: str
    notes: str
    checksum: str
    size: int


def version_key(value):
    """Parse the version scheme used by stable and preview Windows builds."""
    match = _VERSION.fullmatch(value) if isinstance(value, str) else None
    if not match:
        return None
    major, minor, patch, channel, number = match.groups()
    return int(major), int(minor), int(patch), not channel, int(number or 0)


def display_version(value):
    """Present the public alpha numbering while retaining sortable release metadata."""
    version = version_key(value)
    if version is not None and '-alpha.' in value:
        major, minor, patch = version[:3]
        return f'Alpha {major}.{minor * 1000 + patch:03d}'
    return value


def compatible_release(raw, installed, app_name, *, include_current=False):
    """Select the newest allowed release with complete HTTPS asset metadata."""
    current = version_key(installed)
    releases = json.loads(raw)
    if current is None or not isinstance(releases, list):
        raise ValueError('Invalid release metadata')
    best = candidate = None
    for row in releases:
        if not isinstance(row, dict) or row.get('draft') is not False:
            continue
        tag = row.get('tag_name')
        version = version_key(tag)
        if (version is None or version < current or (best is not None and version <= best)
                or row.get('prerelease') is not (not version[3]) or (current[3] and not version[3])):
            continue
        if version == current and not (include_current and tag.removeprefix('v') == installed.removeprefix('v')):
            continue
        assets = row.get('assets')
        if not isinstance(assets, list):
            continue
        matches = [asset for asset in assets if isinstance(asset, dict)
                   and asset.get('name') == app_name + '.exe' and asset.get('state') == 'uploaded']
        if len(matches) != 1:
            continue
        asset = matches[0]
        size, digest = asset.get('size'), asset.get('digest')
        checksum = _SHA256.fullmatch(digest) if isinstance(digest, str) else None
        expected = f'https://github.com/earendel-dev/{app_name}/releases/download/{tag}/{app_name}.exe'
        if (type(size) is not int or size <= 0 or not checksum
                or asset.get('browser_download_url') != expected):
            continue
        body = row.get('body')
        candidate = Release(tag, body[:16000] if isinstance(body, str) else '', checksum[1].lower(), size)
        best = version
    return candidate



def verify_download(path, release):
    """Hash exactly the expected byte count and compare the release digest."""
    with open(path, 'rb') as stream:
        digest = hashlib.sha256()
        remaining = release.size
        while remaining:
            chunk = stream.read(min(remaining, 1024 * 1024))
            if not chunk:
                return False
            digest.update(chunk)
            remaining -= len(chunk)
        return not stream.read(1) and hmac.compare_digest(digest.hexdigest(), release.checksum)
