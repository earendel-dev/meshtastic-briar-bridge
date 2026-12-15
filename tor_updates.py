"""Signed, versioned Tor component updates that never replace a running tree.

Downloads follow the caller's explicit network route. Installation happens in
a private staging directory only after signature verification. The pointer to
the selected component changes atomically; the daemon still starts separately.
"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import contextlib
from datetime import datetime
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sys
import tarfile
import threading
from urllib.parse import urljoin, urlsplit
import uuid
import psutil

import network_probe
import secure_config
from tor_signature import verify_archive

FEED = 'https://aus1.torproject.org/torbrowser/update_3/release/downloads.json'
KEY_URL = 'https://keys.openpgp.org/vks/v1/by-fingerprint/EF6E286DDA85EA2A4BA7DE684E2C6E8793298290'
ALLOWED_HOSTS = {'aus1.torproject.org', 'dist.torproject.org', 'keys.openpgp.org'}
VERSION = re.compile(r'[0-9]+\.[0-9]+(?:\.[0-9]+){0,2}')
REQUIRED = {'tor/tor.exe', 'tor/pluggable_transports/lyrebird.exe',
            'tor/pluggable_transports/pt_config.json', 'data/geoip', 'data/geoip6'}
log = logging.getLogger(__name__)


def version_key(value):
    """Compare stable numeric versions without accepting path fragments."""
    if not isinstance(value, str) or len(value) > 40 or not VERSION.fullmatch(value):
        raise ValueError('Invalid Tor component version')
    parts = tuple(int(item) for item in value.split('.'))
    return parts + (0,) * (4 - len(parts))


def bundled_manifest():
    """Read public build provenance from the application resources."""
    root = Path(sys._MEIPASS) if getattr(sys, 'frozen', False) else Path(__file__).resolve().parent
    return json.loads((root / 'data/tor_bundle.json').read_text(encoding='utf-8'))


def bundle_root():
    """Locate the application-bundled fallback component without writing data."""
    return Path(sys._MEIPASS) / 'vendor/tor' if getattr(sys, 'frozen', False) else Path(__file__).resolve().parent / 'vendor/tor'


def _local_metadata(path, limit):
    """Read bounded component metadata from an ordinary file."""
    if path.is_symlink() or path.is_junction() or not path.is_file():
        raise ValueError('Invalid Tor component metadata')
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('Invalid Tor component metadata')
    try:
        value = json.loads(raw.decode('utf-8'))
    except RecursionError as exc:
        raise ValueError('Invalid Tor component metadata') from exc
    if not isinstance(value, dict):
        raise ValueError('Invalid Tor component metadata')
    return value


def archive_files(payload):
    """Select regular component resources after the archive is authenticated."""
    files = {}
    size = 0
    with tarfile.open(fileobj=io.BytesIO(payload), mode='r:gz') as archive:
        for member in archive.getmembers():
            name = member.name
            allowed = name in REQUIRED or bool(re.fullmatch(r'docs/[a-zA-Z0-9_.-]+\.txt', name))
            if not allowed:
                continue
            if not member.isfile() or member.size > 96 * 1024 * 1024 or name in files:
                raise ValueError('Invalid Tor component resource')
            size += member.size
            if size > 256 * 1024 * 1024:
                raise ValueError('Tor component exceeds its extracted-size limit')
            files[name] = archive.extractfile(member).read()
    if not REQUIRED.issubset(files):
        raise ValueError('Tor update is missing required resources')
    return files


class TorUpdater:
    """Install only authenticated newer components and drain work on shutdown."""
    def __init__(self, emit, root=None):
        """Configure a component scope without creating directories or network I/O."""
        base = Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData/Local'))
        self.root = Path(root if root is not None else base / 'MeshBriarBridge/TorComponents').absolute()
        self._scope = self.root.resolve()
        self.emit = emit
        self._stop = threading.Event()
        self._lock = asyncio.Lock()
        self._tasks = set()
        self._worker = None
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='tor-component')
        self._active_root = None
        self._state = dict(status='idle', version=bundled_manifest()['version'], progress=0)

    def snapshot(self):
        """Return component version and progress without local filesystem paths."""
        return dict(self._state)

    def _publish(self, **values):
        """Emit public update metadata; response bodies and exceptions stay private."""
        previous = (self._state.get('status'), self._state.get('progress', 0) // 10)
        self._state.update(values)
        current = (self._state.get('status'), self._state.get('progress', 0) // 10)
        if current != previous:
            log.info('Tor component update: status=%s progress=%s', self._state.get('status'), self._state.get('progress'))
        self.emit('tor_update', self.snapshot())

    def _check_scope(self):
        """Reject a component-root substitution before any write or deletion."""
        if self.root.is_symlink() or self.root.is_junction() or self.root.resolve() != self._scope:
            raise ValueError('Tor component directory ownership changed')

    def installed_assets(self):
        """Authenticate selected assets again before allowing their execution."""
        self._check_scope()
        pointer = self.root / 'current.json'
        if not pointer.exists() and not pointer.is_symlink():
            return bundle_root(), bundled_manifest()['version']
        value = _local_metadata(pointer, 4096)
        version = value.get('version')
        version_key(version)
        if version_key(version) < version_key(bundled_manifest()['version']):
            return bundle_root(), bundled_manifest()['version']
        path = self.root / version
        if path.is_symlink() or path.is_junction() or path.resolve().parent != self._scope:
            raise ValueError('Invalid installed Tor component path')
        values = []
        for name, limit in (('.archive.tar.gz', 64 * 1024 * 1024), ('.signature.asc', 16384), ('.signing-key.asc', 256 * 1024)):
            file = path / name
            if file.is_symlink() or not file.is_file() or file.stat().st_size > limit:
                raise ValueError('Invalid installed Tor archive resource')
            values.append(file.read_bytes())
        payload, detached, key = values
        verify_archive(payload, detached, key, historical=True)
        files = archive_files(payload)
        for name, expected in files.items():
            file = path / name
            if (file.is_symlink() or not file.resolve().is_relative_to(path.resolve())
                    or not file.is_file() or file.stat().st_size != len(expected)
                    or hashlib.sha256(file.read_bytes()).digest() != hashlib.sha256(expected).digest()):
                raise ValueError('Installed Tor component was modified')
        return path, version

    def selected_assets(self):
        """Keep the active version for retention while the daemon uses it."""
        try:
            root, version = self.installed_assets()
        except (OSError, ValueError):
            self._publish(status='invalid')
            root, version = bundle_root(), bundled_manifest()['version']
        self._active_root = root
        return root, version

    def release_assets(self):
        """Release the local retention lease only after the daemon has stopped."""
        self._active_root = None

    async def _fetch(self, url, proxy, *, limit, timeout=30, progress=None):
        """Follow only HTTPS redirects between approved upstream hosts."""
        for _ in range(4):
            parts = urlsplit(url)
            if parts.scheme != 'https' or parts.hostname not in ALLOWED_HOSTS:
                raise ValueError('Unapproved Tor update origin')
            response = await network_probe.request(url, proxy=proxy, limit=limit, timeout=timeout, progress=progress)
            if response.status in (301, 302, 303, 307, 308):
                url = urljoin(url, response.headers.get('location', ''))
                continue
            if response.status != 200:
                raise OSError('Tor update origin did not return a package')
            return response.body
        raise OSError('Tor update redirect limit exceeded')

    async def check(self, proxy=None):
        """Check and automatically install a newer signed stable component."""
        task = asyncio.current_task()
        self._tasks.add(task)
        try:
            async with self._lock:
                self._stop.clear()
                self._publish(status='checking', progress=0)
                try:
                    current = await asyncio.to_thread(self.installed_assets)
                except (OSError, ValueError):
                    current = bundle_root(), bundled_manifest()['version']
                feed = json.loads((await self._fetch(FEED, proxy, limit=2 * 1024 * 1024)).decode('utf-8'))
                if not isinstance(feed, dict):
                    raise ValueError('Invalid Tor release metadata')
                version = feed.get('version')
                if version_key(version) <= version_key(current[1]):
                    self._publish(status='current', version=current[1], progress=100)
                    return self.snapshot()
                self._publish(status='downloading', available=version, progress=0)
                url = f'https://dist.torproject.org/torbrowser/{version}/tor-expert-bundle-windows-x86_64-{version}.tar.gz'
                def progress(done, total):
                    """Publish download progress without exposing resource content."""
                    self._publish(progress=min(99, int(done * 100 / total)) if total else 0)
                payload, detached, key = await asyncio.gather(
                    self._fetch(url, proxy, limit=64 * 1024 * 1024, timeout=600, progress=progress),
                    self._fetch(url + '.asc', proxy, limit=16384),
                    self._fetch(KEY_URL, proxy, limit=256 * 1024))
                self._publish(status='verifying')
                self._worker = self._executor.submit(self._install, version, payload, detached, key, current)
                await asyncio.wrap_future(self._worker)
                self._publish(status='installed', version=version, progress=100)
                return self.snapshot()
        except asyncio.CancelledError:
            self._stop.set()
            raise
        except Exception:
            self._publish(status='failed')
            raise
        finally:
            self._tasks.discard(task)

    def _install(self, version, payload, detached, key, current):
        """Verify first, then atomically select a complete component directory."""
        self._check_scope()
        created = verify_archive(payload, detached, key)
        baseline = datetime.fromisoformat(bundled_manifest()['signature_created'])
        if current[0] != bundle_root():
            baseline = verify_archive((current[0] / '.archive.tar.gz').read_bytes(),
                                      (current[0] / '.signature.asc').read_bytes(),
                                      (current[0] / '.signing-key.asc').read_bytes(), historical=True)
        if created <= baseline or self._stop.is_set():
            raise ValueError('Tor update is stale or cancelled')
        files = archive_files(payload)
        self.root.mkdir(parents=True, exist_ok=True)
        self._clean_stages()
        stage = self.root / ('.update-' + uuid.uuid4().hex)
        stage.mkdir()
        retired = None
        try:
            (stage / '.stage.json').write_text(json.dumps(dict(owner='MeshBriarBridge/TorStage', pid=os.getpid())), encoding='ascii')
            secure_config._private_acl(stage, directory=True)
            for name, content in dict(files, **{'.archive.tar.gz': payload, '.signature.asc': detached,
                                               '.signing-key.asc': key}).items():
                self._check_scope()
                if self._stop.is_set():
                    raise ValueError('Tor update was cancelled')
                file = stage / name
                if not file.resolve().is_relative_to(stage.resolve()):
                    raise ValueError('Tor component extraction escaped its stage')
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(content)
            (stage / '.component.json').write_text(json.dumps(dict(owner='MeshBriarBridge/TorComponent', version=version)), encoding='utf-8')
            if self._stop.is_set():
                raise ValueError('Tor update was cancelled')
            destination = self.root / version
            if destination.exists():
                if not self._owned_component(destination):
                    raise ValueError('Tor component destination is not owned')
                if self._matches(destination, files, payload, detached, key):
                    # Resume a complete installation whose pointer write was
                    # interrupted; no active files need to be replaced.
                    pass
                else:
                    if destination.resolve() in self._running_assets():
                        raise ValueError('Stop the active Tor component before repairing it')
                    retired = self.root / ('.invalid-' + uuid.uuid4().hex)
                    destination.replace(retired)
                    stage.replace(destination)
            else:
                stage.replace(destination)
            secure_config._atomic_write(self.root / 'current.json', json.dumps(dict(version=version)).encode())
            self._prune(current[0], destination)
            if retired and retired.exists():
                self._check_scope()
                if retired.is_symlink() or retired.is_junction() or retired.resolve().parent != self._scope:
                    raise ValueError('Invalid retired component cleanup path')
                with contextlib.suppress(OSError):
                    shutil.rmtree(retired)
        finally:
            if stage.exists():
                self._check_scope()
                if stage.is_symlink() or stage.is_junction() or stage.resolve().parent != self._scope:
                    raise ValueError('Invalid Tor update cleanup path')
                shutil.rmtree(stage)

    def _clean_stages(self):
        """Remove abandoned owned staging trees, preserving other live installers."""
        self._check_scope()
        for path in self.root.glob('.update-*'):
            marker = path / '.stage.json'
            if (not re.fullmatch(r'\.update-[0-9a-f]{32}', path.name)
                    or path.is_symlink() or path.is_junction() or path.resolve().parent != self._scope):
                continue
            try:
                value = _local_metadata(marker, 1024)
                pid = value.get('pid')
                if (value.get('owner') != 'MeshBriarBridge/TorStage' or type(pid) is not int or pid < 1
                        or pid != os.getpid() and psutil.pid_exists(pid)):
                    continue
                shutil.rmtree(path)
            except (OSError, ValueError):
                continue

    def _owned_component(self, path, *, retired=False):
        """Require a bounded application marker before replacing or deleting a tree."""
        marker = path / '.component.json'
        if path.is_symlink() or path.is_junction() or path.resolve().parent != self._scope:
            return False
        try:
            value = _local_metadata(marker, 1024)
            return (value.get('owner') == 'MeshBriarBridge/TorComponent' and isinstance(value.get('version'), str)
                    and VERSION.fullmatch(value['version']) and (retired or value['version'] == path.name))
        except (OSError, ValueError):
            return False

    @staticmethod
    def _matches(path, files, payload, detached, key):
        """Compare an existing version with the newly authenticated resources."""
        expected = files | {'.archive.tar.gz': payload, '.signature.asc': detached, '.signing-key.asc': key}
        for name, data in expected.items():
            file = path / name
            if (file.is_symlink() or not file.resolve().is_relative_to(path.resolve()) or not file.is_file()
                    or file.stat().st_size != len(data) or hashlib.sha256(file.read_bytes()).digest() != hashlib.sha256(data).digest()):
                return False
        return True

    def _running_assets(self):
        """Retain components used by Tor instances from other local profiles."""
        result = {self._active_root.resolve()} if self._active_root else set()
        for process in psutil.process_iter(['name', 'exe']):
            if (process.info.get('name') or '').lower() not in ('tor.exe', 'lyrebird.exe'):
                continue
            text = process.info.get('exe')
            if not text:
                # If Windows denies the image path, retain old versions rather
                # than risk deleting a component used by another profile.
                return result | {path.resolve() for path in self.root.iterdir() if VERSION.fullmatch(path.name)}
            if text:
                path = Path(text).resolve()
                if path.is_relative_to(self._scope):
                    relative = path.relative_to(self._scope)
                    if relative.parts and VERSION.fullmatch(relative.parts[0]):
                        result.add(self.root / relative.parts[0])
        return result

    def _prune(self, previous, selected):
        """Retain the selected, previous and currently running component trees."""
        keep = {previous.resolve(), selected.resolve()}
        if self._active_root:
            keep.add(self._active_root.resolve())
        keep.update(self._running_assets())
        for path in self.root.iterdir():
            retired = bool(re.fullmatch(r'\.invalid-[0-9a-f]{32}', path.name))
            if not (VERSION.fullmatch(path.name) or retired) or not path.is_dir() or path.resolve() in keep:
                continue
            self._check_scope()
            if (path.is_symlink() or path.is_junction() or path.resolve().parent != self._scope
                    or not self._owned_component(path, retired=retired)):
                continue
            with contextlib.suppress(OSError):
                shutil.rmtree(path)

    async def stop(self):
        """Cancel downloads and drain the installer before a profile can close."""
        self._stop.set()
        current = asyncio.current_task()
        tasks = [task for task in self._tasks if task is not current]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._worker:
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await asyncio.wrap_future(self._worker)
            self._worker = None
        self._clean_stages()
