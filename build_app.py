"""
Módulo 4 (build_app.py): Empaquetado Ejecutable (.exe), Gestión de Icono/Miniatura,
Firma Authenticode Opcional y Lanzador Local — Arquitectura XEEL V4 (SOUND-OFF).
"""

from __future__ import annotations

import base64
import io
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import PyInstaller.__main__

PROJECT_ROOT = Path(__file__).resolve().parent
APP_NAME = "XEEL_Audio_Cleaner"
PORTABLE_APP_NAME = "XEEL_Audio_Cleaner_Portable"
ENTRYPOINT = PROJECT_ROOT / "ui_app.py"
ASSETS_DIR = PROJECT_ROOT / "assets"
ICON_ICO_PATH = ASSETS_DIR / "app_icon.ico"
PREVIEW_JPG_PATH = ASSETS_DIR / "preview.jpg"
PREVIEW_SVG_PATH = ASSETS_DIR / "preview.svg"
DIST_DIR = PROJECT_ROOT / "dist"
BUILD_DIR = PROJECT_ROOT / "build"
EXE_DIR = DIST_DIR / APP_NAME
EXE_PATH = EXE_DIR / f"{APP_NAME}.exe"
PORTABLE_EXE_PATH = DIST_DIR / f"{PORTABLE_APP_NAME}.exe"
SHORTCUT_PATH = PROJECT_ROOT / "XEEL Audio Cleaner.lnk"

_THUMBPRINT_RE = re.compile(r"^[0-9A-Fa-f]{40}$")
_DATA_URI_RE = re.compile(r"data:image/jpeg;base64,([A-Za-z0-9+/=]+)")


def sync_preview_svg() -> Path | None:
    """Genera assets/preview.svg (compatible con GitHub Markdown/MCP) a partir de assets/preview.jpg."""
    if not PREVIEW_JPG_PATH.exists():
        return PREVIEW_SVG_PATH if PREVIEW_SVG_PATH.exists() else None

    from PIL import Image

    ASSETS_DIR.mkdir(exist_ok=True)
    img = Image.open(PREVIEW_JPG_PATH).convert("RGB")
    img.thumbnail((680, 680), Image.Resampling.LANCZOS)
    w, h = img.size
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=82, optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    svg_text = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}">'
        f'<image width="{w}" height="{h}" href="data:image/jpeg;base64,{b64}"/>'
        "</svg>\n"
    )
    PREVIEW_SVG_PATH.write_text(svg_text, encoding="utf-8")
    return PREVIEW_SVG_PATH


def ensure_app_icon_ico() -> Path | None:
    """Garantiza que assets/app_icon.ico exista reconstruyéndolo desde preview.jpg o preview.svg si falta."""
    if ICON_ICO_PATH.exists():
        return ICON_ICO_PATH

    try:
        from PIL import Image, ImageOps

        ASSETS_DIR.mkdir(exist_ok=True)
        if PREVIEW_JPG_PATH.exists():
            img = Image.open(PREVIEW_JPG_PATH).convert("RGBA")
        elif PREVIEW_SVG_PATH.exists():
            match = _DATA_URI_RE.search(PREVIEW_SVG_PATH.read_text(encoding="utf-8"))
            if not match:
                return None
            raw = base64.b64decode(match.group(1))
            img = Image.open(io.BytesIO(raw)).convert("RGBA")
        else:
            return None

        square = ImageOps.fit(img, (256, 256), method=Image.Resampling.LANCZOS, centering=(0.5, 0.5))
        square.save(
            ICON_ICO_PATH,
            format="ICO",
            sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
        )
        return ICON_ICO_PATH
    except Exception:
        return None


def _common_pyinstaller_flags() -> list[str]:
    """Devuelve las banderas comunes de recolección de recursos, icono y binarios."""
    flags = [
        "--windowed",
        "--noconsole",
        "--noupx",
        "--noconfirm",
        "--clean",
        f"--distpath={DIST_DIR}",
        f"--workpath={BUILD_DIR}",
        f"--specpath={PROJECT_ROOT}",
        "--collect-all=customtkinter",
        "--collect-all=_soundfile_data",
        "--collect-all=soundfile",
        "--collect-all=av",
        "--collect-binaries=pygame",
        "--collect-data=pygame",
        "--hidden-import=noisereduce",
        "--hidden-import=tqdm",
        "--hidden-import=joblib",
        "--hidden-import=scipy.signal",
        "--hidden-import=scipy.fft",
        "--hidden-import=scipy.special",
        "--hidden-import=scipy.ndimage",
        "--hidden-import=darkdetect",
        "--hidden-import=cffi",
        "--hidden-import=audio_engine",
        "--hidden-import=audio_player",
        "--exclude-module=librosa",
        "--exclude-module=matplotlib",
        "--exclude-module=PIL",
        "--exclude-module=sklearn",
        "--exclude-module=numba",
        "--exclude-module=llvmlite",
    ]
    icon_file = ensure_app_icon_ico()
    if icon_file is not None and icon_file.exists():
        flags.append(f"--icon={icon_file}")
        flags.append(f"--add-data={icon_file};assets")
    return flags


def sign_executable_if_configured(exe_path: Path) -> bool:
    """Firma digitalmente el ejecutable con Authenticode si se define XEEL_SIGN_THUMBPRINT."""
    thumbprint = os.environ.get("XEEL_SIGN_THUMBPRINT", "").strip()
    if not thumbprint:
        return False

    if not _THUMBPRINT_RE.match(thumbprint):
        raise ValueError("XEEL_SIGN_THUMBPRINT no tiene un formato hexadecimal válido de 40 caracteres.")

    signtool = shutil.which("signtool") or shutil.which("signtool.exe")
    if not signtool:
        raise FileNotFoundError("Se configuró XEEL_SIGN_THUMBPRINT pero no se encontró signtool.exe en PATH.")

    timestamp_url = os.environ.get("XEEL_SIGN_TIMESTAMP_URL", "http://timestamp.digicert.com").strip()
    cmd = [
        signtool,
        "sign",
        "/sha1",
        thumbprint,
        "/fd",
        "SHA256",
        "/tr",
        timestamp_url,
        "/td",
        "SHA256",
        str(exe_path),
    ]
    subprocess.run(cmd, check=True)
    return True


def update_local_pythonw_shortcut(custom_dest: Path | None = None) -> Path | None:
    """
    Crea o actualiza un acceso directo .lnk apuntando a pythonw.exe + ui_app.py
    con la miniatura personalizada assets/app_icon.ico.
    """
    pythonw = PROJECT_ROOT / ".venv" / "Scripts" / "pythonw.exe"
    if not pythonw.exists() or not ENTRYPOINT.exists():
        return None

    target_lnk = custom_dest if custom_dest is not None else SHORTCUT_PATH
    icon_file = ensure_app_icon_ico()
    icon_stmt = f"$sc.IconLocation = '{str(icon_file)},0'; " if (icon_file and icon_file.exists()) else ""

    ps_script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$sc = $ws.CreateShortcut('{str(target_lnk)}'); "
        f"$sc.TargetPath = '{str(pythonw)}'; "
        f"$sc.Arguments = '\"{str(ENTRYPOINT)}\"'; "
        f"$sc.WorkingDirectory = '{str(PROJECT_ROOT)}'; "
        f"{icon_stmt}"
        "$sc.Description = 'SOUND-OFF — Supresor de Ruido y Reproductor de Audio'; "
        "$sc.Save()"
    )
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_script],
        check=True,
    )
    return target_lnk


def compile_portable_onefile() -> Path:
    """Compila el ejecutable único portátil (--onefile) en dist/XEEL_Audio_Cleaner_Portable.exe."""
    if not ENTRYPOINT.exists():
        raise FileNotFoundError(f"No se encontró el punto de entrada principal: {ENTRYPOINT}")

    if PORTABLE_EXE_PATH.exists():
        PORTABLE_EXE_PATH.unlink()

    args = [
        str(ENTRYPOINT),
        f"--name={PORTABLE_APP_NAME}",
        "--onefile",
        *_common_pyinstaller_flags(),
    ]

    print(f"[XEEL V4] Compilando {PORTABLE_APP_NAME}.exe en modo portátil (--onefile --windowed)...")
    PyInstaller.__main__.run(args)

    if not PORTABLE_EXE_PATH.exists():
        raise RuntimeError(f"No se generó el ejecutable portátil en: {PORTABLE_EXE_PATH}")

    sign_executable_if_configured(PORTABLE_EXE_PATH)
    return PORTABLE_EXE_PATH


def compile_executable() -> Path:
    """Ejecuta PyInstaller en modalidad --onedir local."""
    if not ENTRYPOINT.exists():
        raise FileNotFoundError(f"No se encontró el punto de entrada principal: {ENTRYPOINT}")

    args = [
        str(ENTRYPOINT),
        f"--name={APP_NAME}",
        "--onedir",
        *_common_pyinstaller_flags(),
    ]

    print(f"[XEEL V4] Compilando {APP_NAME}.exe en modo --onedir --windowed...")
    PyInstaller.__main__.run(args)

    if not EXE_PATH.exists():
        raise RuntimeError(f"No se generó el ejecutable en: {EXE_PATH}")

    sign_executable_if_configured(EXE_PATH)
    return EXE_PATH


def main() -> int:
    """Compila el ejecutable portátil --onefile y actualiza el lanzador local con su icono."""
    portable_path = compile_portable_onefile()
    update_local_pythonw_shortcut()
    size_mb = round(portable_path.stat().st_size / (1024 * 1024), 2)

    print("\n" + "=" * 70)
    print("EJECUTABLE PORTÁTIL (--ONEFILE) GENERADO EXITOSAMENTE — XEEL V4")
    print("=" * 70)
    print(f"Archivo único : {portable_path}")
    print(f"Peso total    : {size_mb} MB")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(main())
