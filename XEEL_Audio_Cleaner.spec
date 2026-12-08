# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

datas = []
if Path('assets/app_icon.ico').exists():
    datas.append(('assets/app_icon.ico', 'assets'))

binaries = []
hiddenimports = [
    'noisereduce',
    'tqdm',
    'joblib',
    'scipy.signal',
    'scipy.fft',
    'scipy.special',
    'scipy.ndimage',
    'darkdetect',
    'cffi',
    'soundfile',
    'audio_engine',
    'audio_player',
]
datas += collect_data_files('customtkinter')
datas += collect_data_files('_soundfile_data')
datas += collect_data_files('pygame')
binaries += collect_dynamic_libs('_soundfile_data')
binaries += collect_dynamic_libs('soundfile')
binaries += collect_dynamic_libs('av')
binaries += collect_dynamic_libs('pygame')
hiddenimports += collect_submodules('av')

icon_arg = 'assets/app_icon.ico' if Path('assets/app_icon.ico').exists() else None

a = Analysis(
    ['ui_app.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['librosa', 'matplotlib', 'PIL', 'sklearn', 'numba', 'llvmlite'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='XEEL_Audio_Cleaner',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=True,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    uac_admin=False,
    uac_uiaccess=False,
    icon=icon_arg,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='XEEL_Audio_Cleaner',
)
