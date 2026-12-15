# PyInstaller spec: onedir console app -> dist\m365-opencode\m365-opencode.exe (bridge + launcher)
# Build from the repo root: python -m PyInstaller --noconfirm packaging\m365-opencode.spec
import os

from PyInstaller.utils.hooks import collect_all

ROOT = os.path.abspath(os.path.join(SPECPATH, '..'))
BRIDGE = os.path.join(ROOT, 'bridge')

pw_datas, pw_binaries, pw_hidden = collect_all('playwright')

a = Analysis(
    [os.path.join(SPECPATH, 'entry.py')],
    pathex=[BRIDGE],
    binaries=pw_binaries,
    datas=[
        (os.path.join(BRIDGE, 'selectors.json'), '.'),
        (os.path.join(ROOT, 'config', 'opencode.jsonc'), 'config'),
    ] + pw_datas,
    hiddenimports=pw_hidden + ['m365_cli.backends.edge', 'm365_cli.backends.fake', 'm365_bridge.launcher'],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='m365-opencode', console=True)
coll = COLLECT(exe, a.binaries, a.datas, name='m365-opencode')
