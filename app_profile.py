"""Own a protected Briar application profile and terminal, scoped data removal."""
from __future__ import annotations

import os
from pathlib import Path
import secrets
import shutil
import stat
import time

import secure_config

OWNER = 'MeshBriarBridge/profile/v1'


def require_plain_path(path):
    """Inspect the path itself before following it or changing its contents."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError('Profile contains linked paths')


def require_plain_tree(directory):
    """Reject linked descendants and propagate unreadable-directory failures."""
    def unreadable(error):
        """Fail closed if the walk cannot inspect the entire owned tree."""
        raise error

    require_plain_path(directory)
    for current, directories, files in os.walk(directory, followlinks=False, onerror=unreadable):
        for name in directories + files:
            require_plain_path(Path(current) / name)


class AppProfile:
    """Separate immutable program components from explicitly owned private account data."""

    def __init__(self, directory: Path):
        """Require an ownership marker before opening an existing private profile tree."""
        requested = directory.absolute()
        require_plain_path(requested)
        self.directory = requested.resolve()
        self.path = self.directory / 'profile.config'
        self.account = self.directory / 'account'
        self.marker = self.directory / '.meshbriar-profile'
        self.closed = False
        require_plain_path(self.marker)
        require_plain_path(self.path)
        existed = self.directory.exists()
        if existed and not self.marker.is_file() and any(self.directory.iterdir()):
            raise ValueError('Unowned profile directory')
        self.directory.mkdir(parents=True, exist_ok=True)
        require_plain_path(self.directory)
        if self.marker.exists() and self.marker.read_text() != OWNER:
            raise ValueError('Invalid profile owner')
        if os.name == 'nt':
            secure_config._private_acl(self.directory, directory=True)
        self.marker.write_text(OWNER, encoding='ascii')
        self.values = None

    def load(self, password=None):
        """Unlock existing settings or create the requested initial Briar account defaults once."""
        if self.closed:
            raise RuntimeError('Profile closed')
        require_plain_path(self.path)
        if self.path.exists():
            if secure_config.password_protected(self.path):
                if password is None:
                    raise secure_config.PasswordRequired('Password required')
                secure_config.unlock(self.path, password)
            self.values, protected = secure_config.read(self.path)
            if not protected or self.values.get('version') != 1:
                raise ValueError('Invalid protected application profile')
            if self._retire_group_route():
                self.save()
        else:
            self.values = dict(version=1, nickname='bridge' + f'{secrets.randbelow(10000):04d}',
                               account_password=secrets.token_urlsafe(32), language='en',
                               lan=True, bluetooth=True, internet=True,
                               tor_transport='auto', tor_bridges=[], tor_auto_update=True,
                               ui_theme='bitchat', preferences={}, blocked=[], route=None)
            self.save()
        return self.values

    def account_credentials(self):
        """Journal a legacy password upgrade before changing the native database key."""
        current = self.values['account_password']
        pending = self.values.get('pending_account_password')
        if current == '1234567890' and pending is None:
            pending = secrets.token_urlsafe(32)
            self.values['pending_account_password'] = pending
        if pending is not None:
            if not isinstance(pending, str) or len(pending) < 40 or pending == current:
                raise ValueError('Invalid account password migration')
            self.save()
            return pending, current
        return current, None

    def confirm_account_password(self, password):
        """Forget the legacy secret only after native authentication and identity checks."""
        if self.values.get('pending_account_password') == password:
            previous = self.values['account_password']
            self.values['account_password'] = password
            del self.values['pending_account_password']
            try:
                self.save()
            except Exception:
                self.values['account_password'] = previous
                self.values['pending_account_password'] = password
                raise

    def save(self):
        """Persist an authenticated profile without accepting writes after terminal Wipe."""
        if self.closed or self.values is None:
            raise RuntimeError('Profile unavailable')
        self._retire_group_route()
        secure_config.write(self.path, self.values)

    def _retire_group_route(self):
        """Discard obsolete forwarding choices while preserving account and administrator data."""
        route = self.values.get('route')
        if route is not None and (not isinstance(route, dict) or route.get('kind', 'private') != 'private'
                                  or route.get('conversation_id')):
            self.values['route'] = None
            return True
        return False

    def close(self):
        """Block stale worker writes and release cached encryption keys."""
        self.closed = True
        secure_config.block_writes(self.path)
        secure_config.forget(self.path)
        if self.values is not None:
            self.values.clear()

    def wipe(self):
        """Remove only the verified owned tree after all native workers have stopped."""
        if (self.directory.is_symlink() or self.directory.is_junction()
                or not self.marker.is_file() or self.marker.is_symlink() or self.marker.read_text() != OWNER):
            raise ValueError('Profile ownership missing')
        require_plain_tree(self.directory)
        self.close()
        deadline = time.monotonic() + 5
        while True:
            try:
                shutil.rmtree(self.directory)
                return
            except OSError:
                if not self.directory.exists():
                    return
                if time.monotonic() >= deadline:
                    # Preserve the marker if partial cleanup reached it before
                    # a Windows file lock, allowing a later explicit retry.
                    self.marker.write_text(OWNER, encoding='ascii')
                    raise
                time.sleep(.1)
