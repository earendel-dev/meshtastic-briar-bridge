"""Animate the small transparent PNG in the Windows one-file bootloader."""
from pathlib import Path

from PyInstaller.building.splash import Splash


class StartupDots(Splash):
    """Keep the PyInstaller positioning, transparency and close protocol."""

    def generate_script(self):
        """Reveal one more five-pixel dot every 400 ms, including one empty frame."""
        script = super().generate_script() + r"""
wm title . "BridgeStartupDots"
wm attributes . -toolwindow 1
set cover [.root.canvas create rectangle 6 0 26 6 -fill magenta -outline {}]
proc dots {count} {
    global cover
    .root.canvas coords $cover [expr {$count * 10}] 0 30 6
    after 400 [list dots [expr {($count + 1) % 4}]]
}
dots 1
"""
        Path(self.script_name).write_text(script, encoding='utf-8')
        return script
