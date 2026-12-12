"""Reject a VC runtime that lacks procedures imported by the packaged Qt modules."""
from pathlib import Path
import pefile
import PySide6


def exports(path):
    """Read only a PE export table instead of loading or executing a native binary."""
    image = pefile.PE(str(path), fast_load=True)
    image.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_EXPORT']])
    result = {entry.name for entry in image.DIRECTORY_ENTRY_EXPORT.symbols if entry.name}
    image.close()
    return result


def check(qt_directory=None):
    """Validate the actual matching VC runtime against the Qt Core/Network/Widgets imports."""
    directory = Path(qt_directory) if qt_directory else Path(PySide6.__file__).parent
    cache = {}
    checked = 0
    for filename in ('Qt6Core.dll', 'Qt6Network.dll', 'Qt6Gui.dll', 'Qt6Widgets.dll', 'pyside6.abi3.dll'):
        image = pefile.PE(str(directory / filename), fast_load=True)
        image.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_IMPORT']])
        for dependency in image.DIRECTORY_ENTRY_IMPORT:
            name = dependency.dll.decode('ascii').lower()
            if not name.startswith(('msvcp140', 'vcruntime140')):
                continue
            if name not in cache:
                cache[name] = exports(directory / name)
            missing = [entry.name for entry in dependency.imports if entry.name and entry.name not in cache[name]]
            if missing:
                raise ValueError(f'{filename} requires unavailable runtime procedures in {name}')
            checked += 1
        image.close()
    return checked


if __name__ == '__main__':
    print('Qt runtime import groups checked:', check())
