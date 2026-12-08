"""
Módulo 4 (build_app.py): Empaquetado Reproducible (.exe), Gestión Segura de Icono/Miniatura,
Firma Authenticode HTTPS y Lanzador Parametrizado — Arquitectura XEEL V4 (MAX-TAC Hardened).
"""

from __future__ import annotations

import base64
import io
import ipaddress
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

PROJECT_ROOT = Path(__file__).resolve().parent
APP_NAME = "XEEL_Audio_Cleaner"
PORTABLE_APP_NAME = "XEEL_Audio_Cleaner_Portable"
ENTRYPOINT = PROJECT_ROOT / "ui_app.py"
ONEDIR_SPEC_PATH = PROJECT_ROOT / f"{APP_NAME}.spec"
PORTABLE_SPEC_PATH = PROJECT_ROOT / f"{PORTABLE_APP_NAME}.spec"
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

_THUMBPRINT_SHA1_RE = re.compile(r"^[0-9A-Fa-f]{40}$")
_THUMBPRINT_SHA256_RE = re.compile(r"^[0-9A-Fa-f]{64}$")
_DATA_URI_RE = re.compile(r"data:image/jpeg;base64,([A-Za-z0-9+/=]+)")
_MAX_SVG_BYTES = 5 * 1024 * 1024

_ALLOWED_TSA_HOSTS: frozenset[str] = frozenset(
    {
        "timestamp.digicert.com",
        "timestamp.sectigo.com",
        "timestamp.entrust.net",
        "tsa.izenpe.com",
    }
)


def _is_reparse_point(path_obj: Path) -> bool:
    """Detecta enlaces simbólicos y NTFS Directory Junctions."""
    try:
        if path_obj.is_symlink():
            return True
        if hasattr(path_obj, "is_junction") and path_obj.is_junction():
            return True
        if path_obj.exists():
            st = os.lstat(path_obj)
            if getattr(st, "st_reparse_tag", 0) != 0:
                return True
            return bool(getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
        return False
    except OSError:
        return True


def sync_preview_svg() -> Path | None:
    """Genera assets/preview.svg (compatible con GitHub Markdown/MCP) a partir de assets/preview.jpg."""
    if not PREVIEW_JPG_PATH.exists() or _is_reparse_point(PREVIEW_JPG_PATH):
        return PREVIEW_SVG_PATH if (PREVIEW_SVG_PATH.exists() and not _is_reparse_point(PREVIEW_SVG_PATH)) else None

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
    """Garantiza que assets/app_icon.ico exista reconstruyéndolo de forma segura si falta."""
    if ICON_ICO_PATH.exists() and not _is_reparse_point(ICON_ICO_PATH):
        return ICON_ICO_PATH

    try:
        from PIL import Image, ImageOps

        ASSETS_DIR.mkdir(exist_ok=True)
        if PREVIEW_JPG_PATH.exists() and not _is_reparse_point(PREVIEW_JPG_PATH):
            img = Image.open(PREVIEW_JPG_PATH).convert("RGBA")
        elif (
            PREVIEW_SVG_PATH.exists()
            and not _is_reparse_point(PREVIEW_SVG_PATH)
            and PREVIEW_SVG_PATH.stat().st_size <= _MAX_SVG_BYTES
        ):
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


def validate_timestamp_https_url(raw_url: str) -> str:
    """Valida que el servidor TSA RFC 3161 utilice HTTPS estricto sin inyección de flags ni IPs internas."""
    cleaned = raw_url.strip()
    if not cleaned or cleaned.startswith(("-", "/")) or any(ch.isspace() for ch in cleaned):
        raise ValueError("XEEL_SIGN_TIMESTAMP_URL contiene un formato o prefijo inválido.")

    parsed = urlparse(cleaned)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("XEEL_SIGN_TIMESTAMP_URL debe emplear esquema https:// sin credenciales embebidas.")

    host = parsed.hostname.lower()
    try:
        ip_obj = ipaddress.ip_address(host)
        if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved or ip_obj.is_multicast:
            raise ValueError("No se permiten direcciones IP privadas o reservadas en XEEL_SIGN_TIMESTAMP_URL.")
    except ValueError as exc:
        if "privadas" in str(exc):
            raise

    if host not in _ALLOWED_TSA_HOSTS:
        raise ValueError(f"Servidor TSA '{host}' no figura en la lista blanca permitida.")
    return cleaned


def _resolve_trusted_signtool() -> str:
    """Localiza signtool.exe priorizando Windows Kits oficial y excluyendo el directorio actual (CWD)."""
    prog_x86 = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    kits_bin = prog_x86 / "Windows Kits" / "10" / "bin"
    if kits_bin.is_dir():
        candidates = sorted(kits_bin.glob("10.*/x64/signtool.exe"), reverse=True)
        if candidates:
            return str(candidates[0].resolve())

    cwd_norm = os.path.normcase(os.path.abspath(os.getcwd()))
    proj_norm = os.path.normcase(str(PROJECT_ROOT.resolve()))
    safe_dirs = [
        p
        for p in os.environ.get("PATH", "").split(os.pathsep)
        if p and os.path.normcase(os.path.abspath(p)) not in (cwd_norm, proj_norm)
    ]
    found = shutil.which("signtool.exe", path=os.pathsep.join(safe_dirs))
    if not found:
        raise FileNotFoundError("Se configuró XEEL_SIGN_THUMBPRINT pero no se encontró signtool.exe en rutas seguras.")
    return str(Path(found).resolve())


def sign_executable_if_configured(exe_path: Path) -> bool:
    """
    Firma digitalmente el ejecutable con Authenticode (SHA-256 + TSA HTTPS) si se define
    XEEL_SIGN_THUMBPRINT (SHA-256 de 64 hex o SHA-1 de 40 hex). Soporta modo fail-closed
    mediante XEEL_REQUIRE_SIGNATURE=1.
    """
    thumbprint = os.environ.get("XEEL_SIGN_THUMBPRINT", "").strip()
    if not thumbprint:
        if os.environ.get("XEEL_REQUIRE_SIGNATURE") == "1":
            raise RuntimeError("Compilación bloqueada: XEEL_REQUIRE_SIGNATURE=1 exige XEEL_SIGN_THUMBPRINT.")
        print("[AVISO SEGURIDAD] Ejecutable generado SIN firma Authenticode (XEEL_SIGN_THUMBPRINT vacío).")
        return False

    if _THUMBPRINT_SHA256_RE.match(thumbprint):
        cert_selector = ["/sha256", thumbprint]
    elif _THUMBPRINT_SHA1_RE.match(thumbprint):
        cert_selector = ["/sha1", thumbprint]
    else:
        raise ValueError("XEEL_SIGN_THUMBPRINT debe ser una huella hexadecimal SHA-256 (64) o SHA-1 (40).")

    timestamp_url = validate_timestamp_https_url(
        os.environ.get("XEEL_SIGN_TIMESTAMP_URL", "https://timestamp.digicert.com")
    )
    signtool = _resolve_trusted_signtool()

    cmd = [
        signtool,
        "sign",
        *cert_selector,
        "/fd",
        "SHA256",
        "/tr",
        timestamp_url,
        "/td",
        "SHA256",
        str(exe_path.resolve()),
    ]
    subprocess.run(cmd, check=True)
    return True


def update_local_pythonw_shortcut(custom_dest: Path | None = None) -> Path | None:
    """
    Crea o actualiza de forma segura un acceso directo .lnk parametrizando 100% las rutas
    vía variables de entorno del proceso hijo (cero interpolación en PowerShell -Command).
    """
    pythonw = PROJECT_ROOT / ".venv" / "Scripts" / "pythonw.exe"
    if not pythonw.exists() or not ENTRYPOINT.exists():
        return None

    raw_target = custom_dest if custom_dest is not None else SHORTCUT_PATH
    if _is_reparse_point(raw_target) or _is_reparse_point(raw_target.parent):
        raise ValueError("No se permite crear accesos directos sobre enlaces simbólicos o uniones NTFS.")

    target_lnk = raw_target.resolve()
    if target_lnk.suffix.lower() != ".lnk":
        raise ValueError("El archivo de acceso directo debe tener extensión .lnk.")

    system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    ps_exe = system_root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    ps_cmd = str(ps_exe) if ps_exe.is_file() else "powershell.exe"

    icon_file = ensure_app_icon_ico()
    env = os.environ.copy()
    env["XEEL_SC_LNK"] = str(target_lnk)
    env["XEEL_SC_TARGET"] = str(pythonw.resolve())
    env["XEEL_SC_ARGS"] = f'-E -s "{ENTRYPOINT.resolve()}"'
    env["XEEL_SC_WORKDIR"] = str(PROJECT_ROOT.resolve())
    env["XEEL_SC_ICON"] = f"{icon_file.resolve()},0" if (icon_file and icon_file.exists()) else ""

    ps_script = (
        "$ErrorActionPreference = 'Stop'; "
        "$ws = New-Object -ComObject WScript.Shell; "
        "$sc = $ws.CreateShortcut($env:XEEL_SC_LNK); "
        "$sc.TargetPath = $env:XEEL_SC_TARGET; "
        "$sc.Arguments = $env:XEEL_SC_ARGS; "
        "$sc.WorkingDirectory = $env:XEEL_SC_WORKDIR; "
        "if ($env:XEEL_SC_ICON) { $sc.IconLocation = $env:XEEL_SC_ICON }; "
        "$sc.Description = 'SOUND-OFF — Supresor de Ruido y Reproductor de Audio'; "
        "$sc.Save()"
    )
    subprocess.run(
        [ps_cmd, "-NoProfile", "-NonInteractive", "-Command", ps_script],
        env=env,
        check=True,
    )
    return target_lnk


def _run_pyinstaller_spec(spec_path: Path) -> None:
    """Ejecuta PyInstaller en un subproceso determinista a partir de un archivo .spec inmutable."""
    if not spec_path.exists():
        raise FileNotFoundError(f"No se encontró el archivo de especificación: {spec_path}")

    ensure_app_icon_ico()
    env = os.environ.copy()
    env["PYTHONHASHSEED"] = "0"
    env.setdefault("SOURCE_DATE_EPOCH", "1704067200")

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        f"--distpath={DIST_DIR}",
        f"--workpath={BUILD_DIR}",
        str(spec_path),
    ]
    subprocess.run(cmd, cwd=str(PROJECT_ROOT), env=env, check=True)


def compile_portable_onefile() -> Path:
    """Compila el ejecutable único portátil (--onefile) desde XEEL_Audio_Cleaner_Portable.spec."""
    if not ENTRYPOINT.exists():
        raise FileNotFoundError(f"No se encontró el punto de entrada principal: {ENTRYPOINT}")

    if PORTABLE_EXE_PATH.exists():
        PORTABLE_EXE_PATH.unlink()

    print(f"[XEEL V4] Compilando {PORTABLE_APP_NAME}.exe desde especificación inmutable...")
    _run_pyinstaller_spec(PORTABLE_SPEC_PATH)

    if not PORTABLE_EXE_PATH.exists():
        raise RuntimeError(f"No se generó el ejecutable portátil en: {PORTABLE_EXE_PATH}")

    sign_executable_if_configured(PORTABLE_EXE_PATH)
    return PORTABLE_EXE_PATH


def compile_executable() -> Path:
    """Compila el ejecutable local (--onedir) desde XEEL_Audio_Cleaner.spec."""
    if not ENTRYPOINT.exists():
        raise FileNotFoundError(f"No se encontró el punto de entrada principal: {ENTRYPOINT}")

    print(f"[XEEL V4] Compilando {APP_NAME}.exe en modo --onedir desde especificación inmutable...")
    _run_pyinstaller_spec(ONEDIR_SPEC_PATH)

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
