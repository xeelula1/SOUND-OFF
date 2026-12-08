"""
Módulo 1 (audio_engine.py): Motor de Limpieza y Exportación Multiformato — Arquitectura XEEL V4 (MAX-TAC Hardened).

Responsabilidad:
- Validar estrictamente que el archivo de entrada sea un archivo de audio real e íntegro
  en cualquiera de los formatos soportados (.mp3, .m4a, .wav, .flac, .ogg), rechazando
  extensiones no soportadas, enlaces simbólicos, NTFS Directory Junctions, rutas UNC,
  flujos alternativos NTFS (ADS), controles Unicode BiDi, cabeceras ejecutables/políglotas,
  pistas de video encubiertas, bombas de descompresión o archivos con formato suplantado.
- Decodificar grabaciones (.m4a con PyAV y formatos libsndfile por bloques) con cotas estrictas de RAM.
- Reducir el ruido estacionario de fondo preservando la duración exacta del audio y empleando
  aproximación racional acotada (resample_poly) inmune a bombas FFT de longitud prima.
- Aislar archivos temporales por proceso con permisos restringidos, hashes SHA-256 de integridad
  y cierre cooperativo libre de condiciones de carrera.
- Exportar de forma transaccional y atómica en el formato elegido (.mp3, .m4a, .wav, .flac, .ogg)
  con revalidación anti-TOCTOU y mensajes sanitizados (Zero-Leak).
"""

from __future__ import annotations

import atexit
from fractions import Fraction
import hashlib
import hmac
import io
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unicodedata
from pathlib import Path
from typing import TypedDict


class _NullStdStream(io.TextIOBase):
    """Evita fallos de tqdm/librerías cuando sys.stdout o sys.stderr son None (modo sin consola)."""

    encoding = "utf-8"

    def writable(self) -> bool:
        return True

    def write(self, s: str) -> int:
        return len(s) if isinstance(s, str) else 0

    def flush(self) -> None:
        return None


if sys.stdout is None:
    sys.stdout = _NullStdStream()
if sys.stderr is None:
    sys.stderr = _NullStdStream()

import av  # noqa: E402
import noisereduce as nr  # noqa: E402
import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402
from scipy import signal as scipy_signal  # noqa: E402


class ProcessResultDTO(TypedDict):
    """Contrato de salida para process_audio."""

    success: bool
    temp_file_path: str | None
    duration_sec: float
    error_msg: str | None


class ExportResultDTO(TypedDict):
    """Contrato de salida para export_clean_audio."""

    success: bool
    saved_path: str | None
    error_msg: str | None


_SUPPORTED_FORMATS: dict[str, str] = {
    ".mp3": "MP3",
    ".m4a": "M4A",
    ".wav": "WAV",
    ".flac": "FLAC",
    ".ogg": "OGG",
}

# Tasas de muestreo admitidas por codificadores estándar
_MPEG_SAMPLE_RATES: tuple[int, ...] = (
    8000,
    11025,
    12000,
    16000,
    22050,
    24000,
    32000,
    44100,
    48000,
)
_AAC_SAMPLE_RATES: tuple[int, ...] = (
    8000,
    11025,
    12000,
    16000,
    22050,
    24000,
    32000,
    44100,
    48000,
    64000,
    88200,
    96000,
)

# Cotas defensivas contra agotamiento de memoria (Audio Decompression Bombs / OOM DoS)
_MAX_FILE_SIZE_BYTES: int = 500 * 1024 * 1024  # 500 MB máximo en disco
_MAX_ID3_METADATA_BYTES: int = 16 * 1024 * 1024  # 16 MB máximo para etiquetas ID3v2
_MIN_SAMPLE_RATE: int = 8_000
_MAX_SAMPLE_RATE: int = 192_000
_MAX_CHANNELS: int = 8
_MAX_DURATION_SEC: float = 14_400.0  # 4 horas máximo
_MAX_TOTAL_SAMPLES: int = 260_000_000  # ~1 GB float32 tope duro
_READ_BLOCK_FRAMES: int = 65_536

# Firmas mágicas de ejecutables, archivos comprimidos y documentos prohibidos (anti-políglotas)
_FORBIDDEN_SIGNATURES: tuple[bytes, ...] = (
    b"MZ",
    b"\x7fELF",
    b"PK\x03\x04",
    b"PK\x05\x06",
    b"%PDF-",
    b"Rar!\x1a\x07",
    b"7z\xbc\xaf\x27\x1c",
    b"<!DOCTYP",
    b"<!doctyp",
    b"<html",
    b"<HTML",
    b"<script",
    b"#!",
)

# Nombres de dispositivo reservados en Windows (Win32 namespace)
_WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        "CONIN$",
        "CONOUT$",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
        "COM\u00b9",
        "COM\u00b2",
        "COM\u00b3",
        "LPT\u00b9",
        "LPT\u00b2",
        "LPT\u00b3",
    }
)

# Controles Unicode bidireccionales e invisibles prohibidos en rutas (anti-RLO spoofing)
_BIDI_AND_INVISIBLE_CHARS: frozenset[str] = frozenset(
    chr(c)
    for c in (
        *range(0x202A, 0x202F),
        *range(0x2066, 0x206A),
        0x200E,
        0x200F,
        0x061C,
    )
)

# Códecs de imagen fija tolerados únicamente como portada adjunta (attached_pic) dentro de .m4a
_ALLOWED_COVER_CODECS: frozenset[str] = frozenset({"mjpeg", "png", "bmp", "webp", "gif"})

_TEMP_PREFIX = "xeel_clean_"
_TEMP_SUFFIX = ".mp3"
_SESSION_DIR_PREFIX = f"xeel_clean_s{os.getpid()}_"

_TEMP_LOCK = threading.RLock()
_SESSION_TEMP_DIR: Path | None = None
_ACTIVE_TEMP_FILES: set[str] = set()
_MASTER_WAV_MAP: dict[str, str] = {}
_AUTHORIZED_ARTIFACT_HASHES: dict[str, str] = {}
_ENGINE_SHUTTING_DOWN: bool = False

# Parámetros para procesamiento espectral por bloques
_CHUNK_SIZE = 600_000
_PADDING = 30_000
_PROP_DECREASE = 0.85


def _sanitize_short_token(value: str, max_len: int = 16) -> str:
    """Elimina caracteres de control/formato Unicode y trunca tokens reflejados en mensajes."""
    cleaned = "".join(ch for ch in value if unicodedata.category(ch) not in ("Cc", "Cf"))
    return cleaned[:max_len]


def _is_reparse_point(path_obj: Path) -> bool:
    """Detecta enlaces simbólicos y NTFS Directory Junctions / Mount Points en Windows y POSIX."""
    try:
        if path_obj.is_symlink():
            return True
        if hasattr(path_obj, "is_junction") and path_obj.is_junction():
            return True
        st = os.lstat(path_obj)
        if getattr(st, "st_reparse_tag", 0) != 0:
            return True
        file_attrs = getattr(st, "st_file_attributes", 0)
        return bool(file_attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    except OSError:
        return False


def _is_windows_reserved_component(part: str) -> bool:
    """Comprueba si un componente individual de ruta coincide con un dispositivo reservado Win32."""
    head = part.split(":")[0].split(".")[0].strip(" ")
    return head.upper() in _WINDOWS_RESERVED_NAMES


def _validate_safe_local_path(raw_path: str) -> tuple[bool, str | None]:
    """
    Verifica que una ruta sea estrictamente local y libre de vectores de evasión en Windows:
    sin nulos, sin controles BiDi, sin rutas UNC/dispositivos (\\\\), sin flujos NTFS ADS (:),
    sin nombres reservados Win32 en ningún segmento y sin symlinks/junctions en ancestros.
    """
    if not isinstance(raw_path, str) or not raw_path.strip() or "\x00" in raw_path:
        return False, "La ruta especificada está vacía o contiene caracteres inválidos."

    if any(ch in raw_path for ch in _BIDI_AND_INVISIBLE_CHARS):
        return False, "La ruta contiene caracteres de formato bidireccional no permitidos."

    stripped = raw_path.strip()
    if stripped.startswith("\\\\") or stripped.startswith("//"):
        return False, "Por motivos de seguridad no se permiten rutas de red UNC ni espacios de dispositivo."

    path_obj = Path(raw_path)
    if ":" in path_obj.name:
        return False, "No se permiten flujos de datos alternativos NTFS (ADS)."

    anchor = path_obj.anchor
    for part in path_obj.parts:
        if part == anchor:
            continue
        if ":" in part:
            return False, "Formato de ruta no permitido (flujo alternativo detectado)."
        if _is_windows_reserved_component(part):
            return False, "La ruta utiliza un identificador de dispositivo reservado de Windows."

    if _is_windows_reserved_component(path_obj.name) or _is_windows_reserved_component(path_obj.stem):
        return False, "El nombre del archivo corresponde a un dispositivo reservado de Windows."

    try:
        if _is_reparse_point(path_obj):
            return False, "Por motivos de seguridad no se permiten enlaces simbólicos ni uniones NTFS."
        for parent in path_obj.parents:
            if _is_reparse_point(parent):
                return False, "Por motivos de seguridad no se permiten directorios con enlaces o uniones NTFS."
    except OSError:
        return False, "No fue posible verificar la integridad de la ruta."

    return True, None


def _harden_session_dir_permissions(dir_path: Path) -> None:
    """Restringe permisos del directorio temporal de sesión al propietario actual (POSIX y Windows)."""
    if not sys.platform.startswith("win"):
        try:
            os.chmod(dir_path, 0o700)
        except OSError:
            pass
        return

    username = os.environ.get("USERNAME", "").strip()
    userdomain = os.environ.get("USERDOMAIN", "").strip()
    if not username or any(ch in username for ch in ('"', "'", ";", "&", "|")):
        return
    principal = f"{userdomain}\\{username}" if userdomain else username
    icacls_exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "icacls.exe"
    if not icacls_exe.is_file():
        return
    try:
        subprocess.run(
            [
                str(icacls_exe),
                str(dir_path),
                "/inheritance:r",
                "/grant:r",
                f"{principal}:(OI)(CI)F",
                "*S-1-5-18:(OI)(CI)F",
            ],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        pass


def _get_or_create_session_temp_dir() -> Path:
    """Obtiene o crea el directorio temporal privado aislado para el proceso actual."""
    global _SESSION_TEMP_DIR
    if (
        _SESSION_TEMP_DIR is not None
        and _SESSION_TEMP_DIR.exists()
        and _SESSION_TEMP_DIR.is_dir()
        and not _is_reparse_point(_SESSION_TEMP_DIR)
    ):
        return _SESSION_TEMP_DIR
    created = Path(tempfile.mkdtemp(prefix=_SESSION_DIR_PREFIX))
    _harden_session_dir_permissions(created)
    _SESSION_TEMP_DIR = created
    return created


def _is_inside_session_dir(candidate: Path) -> bool:
    """Verifica si una ruta pertenece al directorio temporal privado de esta sesión."""
    if _SESSION_TEMP_DIR is None:
        return False
    try:
        candidate.resolve().relative_to(_SESSION_TEMP_DIR.resolve())
        return True
    except (ValueError, OSError):
        return False


def _sha256_file(path_obj: Path) -> str:
    """Calcula el digest SHA-256 hexadecimal de un archivo local."""
    digest = hashlib.sha256()
    with path_obj.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _detect_magic_container(header: bytes) -> str | None:
    """Detecta el contenedor real a partir de los primeros bytes mágicos cuando es inequívoco."""
    if len(header) >= 12 and header.startswith(b"RIFF") and header[8:12] == b"WAVE":
        return "WAV"
    if header.startswith(b"fLaC"):
        return "FLAC"
    if header.startswith(b"OggS"):
        return "OGG"
    if len(header) >= 8 and header[4:8] == b"ftyp":
        return "M4A"
    return None


def _is_valid_mpeg_frame_header(hdr: bytes) -> bool:
    """Comprueba si 4 bytes conforman una cabecera de trama MPEG Audio Sync válida."""
    if len(hdr) < 4:
        return False
    b0, b1, b2 = hdr[0], hdr[1], hdr[2]
    if b0 != 0xFF or (b1 & 0xE0) != 0xE0:
        return False
    version_bits = (b1 >> 3) & 0x03
    layer_bits = (b1 >> 1) & 0x03
    bitrate_idx = (b2 >> 4) & 0x0F
    sr_idx = (b2 >> 2) & 0x03
    if version_bits == 0x01 or layer_bits == 0x00 or bitrate_idx in (0x00, 0x0F) or sr_idx == 0x03:
        return False
    return True


def _has_valid_mp3_structure(path_obj: Path, file_size: int) -> bool:
    """
    Verifica que un supuesto .mp3 comience con etiquetas ID3v2 acotadas seguidas de tramas MPEG,
    o directamente con tramas MPEG Audio Sync, bloqueando archivos ejecutables/políglotas.
    """
    try:
        with path_obj.open("rb") as f:
            offset = 0
            for _ in range(3):
                f.seek(offset)
                tag_hdr = f.read(10)
                if len(tag_hdr) < 10 or not tag_hdr.startswith(b"ID3"):
                    break
                ver_major, ver_rev = tag_hdr[3], tag_hdr[4]
                if ver_major == 0xFF or ver_rev == 0xFF:
                    return False
                size_bytes = tag_hdr[6:10]
                if any(b & 0x80 for b in size_bytes):
                    return False
                tag_size = (
                    ((size_bytes[0] & 0x7F) << 21)
                    | ((size_bytes[1] & 0x7F) << 14)
                    | ((size_bytes[2] & 0x7F) << 7)
                    | (size_bytes[3] & 0x7F)
                )
                footer_extra = 10 if (tag_hdr[5] & 0x10) else 0
                offset += 10 + tag_size + footer_extra
                if offset >= file_size or offset > _MAX_ID3_METADATA_BYTES:
                    return False

            f.seek(offset)
            probe = f.read(4096)
            if len(probe) < 4:
                return False

            idx = 0
            max_zero_pad = min(len(probe) - 4, 2048 if offset > 0 else 256)
            while idx < max_zero_pad and probe[idx] == 0x00:
                idx += 1

            return _is_valid_mpeg_frame_header(probe[idx : idx + 4])
    except OSError:
        return False


def _choose_closest_rate(sample_rate: int, allowed_rates: tuple[int, ...]) -> int:
    """Selecciona la frecuencia de muestreo soportada más adecuada sin degradar calidad."""
    if sample_rate in allowed_rates:
        return sample_rate
    higher_or_equal = [r for r in allowed_rates if r >= sample_rate]
    if higher_or_equal:
        return min(higher_or_equal)
    if sample_rate % 44100 == 0 and 44100 in allowed_rates and max(allowed_rates) <= 48000:
        return 44100
    return max(allowed_rates)


def _adapt_audio_for_codec(
    audio_data: np.ndarray,
    sample_rate: int,
    max_channels: int,
    allowed_rates: tuple[int, ...] | None = None,
    max_rate: int | None = None,
) -> tuple[np.ndarray, int]:
    """
    Adapta canales y frecuencia de muestreo empleando exclusivamente filtrado polifásico FIR
    con aproximación racional acotada (Fraction.limit_denominator), inmune a bombas FFT OOM.
    """
    adapted = audio_data
    if adapted.ndim == 1:
        adapted = adapted.reshape(-1, 1)

    channels = adapted.shape[1]
    if channels > max_channels:
        if max_channels == 1:
            adapted = np.mean(adapted, axis=1, keepdims=True, dtype=np.float32)
        elif max_channels == 2:
            left = np.mean(adapted[:, 0::2], axis=1, dtype=np.float32)
            right = np.mean(adapted[:, 1::2], axis=1, dtype=np.float32)
            adapted = np.column_stack((left, right))
        else:
            adapted = adapted[:, :max_channels]

    target_sr = sample_rate
    if allowed_rates is not None:
        target_sr = _choose_closest_rate(sample_rate, allowed_rates)
    elif max_rate is not None and sample_rate > max_rate:
        target_sr = 44100 if (sample_rate % 44100 == 0 and max_rate >= 44100) else max_rate

    if target_sr != sample_rate and adapted.shape[0] > 0:
        ratio = Fraction(target_sr, sample_rate).limit_denominator(1000)
        resampled = scipy_signal.resample_poly(adapted, ratio.numerator, ratio.denominator, axis=0)
        adapted = np.asarray(resampled, dtype=np.float32)

    np.clip(adapted, -1.0, 1.0, out=adapted)
    return adapted, target_sr


def _read_libsndfile_bounded(input_path: str) -> tuple[np.ndarray, int]:
    """
    Decodifica archivos soportados por libsndfile en bloques acotados, abortando de inmediato
    si el flujo real excede _MAX_TOTAL_SAMPLES o _MAX_DURATION_SEC (anti-Xing/Ogg header spoofing).
    """
    chunks: list[np.ndarray] = []
    accumulated_samples = 0
    accumulated_frames = 0

    with sf.SoundFile(input_path, mode="r") as snd:
        sample_rate = int(snd.samplerate)
        if sample_rate < _MIN_SAMPLE_RATE or sample_rate > _MAX_SAMPLE_RATE:
            raise ValueError("Frecuencia de muestreo fuera del rango permitido.")
        if snd.channels <= 0 or snd.channels > _MAX_CHANNELS:
            raise ValueError("Número de canales no soportado.")

        while True:
            block = snd.read(frames=_READ_BLOCK_FRAMES, dtype="float32", always_2d=True)
            if block.size == 0:
                break
            accumulated_frames += block.shape[0]
            accumulated_samples += block.size
            if (
                accumulated_samples > _MAX_TOTAL_SAMPLES
                or (float(accumulated_frames) / float(sample_rate)) > _MAX_DURATION_SEC
            ):
                raise MemoryError("El audio excede el límite seguro de duración o memoria.")
            chunks.append(block)

    if not chunks:
        return np.empty((0, 1), dtype=np.float32), sample_rate
    return np.concatenate(chunks, axis=0), sample_rate


def _read_m4a_audio(input_path: str) -> tuple[np.ndarray, int]:
    """
    Decodifica un archivo .m4a (AAC / ALAC) en memoria usando PyAV con protección
    activa contra bombas de descompresión y devuelve un arreglo float32 2D (frames, channels).
    """
    chunks: list[np.ndarray] = []
    accumulated_samples = 0
    accumulated_frames = 0

    with av.open(input_path) as container:
        if not container.streams.audio:
            raise ValueError("El contenedor .m4a no contiene pistas de audio.")

        stream = container.streams.audio[0]
        sample_rate = int(stream.rate or stream.codec_context.sample_rate or 44100)
        if sample_rate < _MIN_SAMPLE_RATE or sample_rate > _MAX_SAMPLE_RATE:
            raise ValueError("Frecuencia de muestreo fuera del rango permitido.")

        channels = int(stream.codec_context.channels or (len(stream.layout.channels) if stream.layout else 2))
        if channels <= 0 or channels > _MAX_CHANNELS:
            raise ValueError("Número de canales de audio no soportado.")

        layout_name = stream.layout.name if stream.layout else ("mono" if channels == 1 else "stereo")
        resampler = av.AudioResampler(format="fltp", layout=layout_name, rate=sample_rate)

        for frame in container.decode(stream):
            for resampled in resampler.resample(frame):
                arr = resampled.to_ndarray()
                if arr.ndim == 1:
                    arr = arr.reshape(1, -1)
                block = arr.T.astype(np.float32, copy=False)
                accumulated_frames += block.shape[0]
                accumulated_samples += block.size
                if (
                    accumulated_samples > _MAX_TOTAL_SAMPLES
                    or (float(accumulated_frames) / float(sample_rate)) > _MAX_DURATION_SEC
                ):
                    raise MemoryError("El audio excede el límite seguro de duración o memoria.")
                chunks.append(block)

        for resampled in resampler.resample(None):
            arr = resampled.to_ndarray()
            if arr.ndim == 1:
                arr = arr.reshape(1, -1)
            block = arr.T.astype(np.float32, copy=False)
            accumulated_frames += block.shape[0]
            accumulated_samples += block.size
            if (
                accumulated_samples > _MAX_TOTAL_SAMPLES
                or (float(accumulated_frames) / float(sample_rate)) > _MAX_DURATION_SEC
            ):
                raise MemoryError("El audio excede el límite seguro de duración o memoria.")
            chunks.append(block)

    if not chunks:
        raise ValueError("No se pudieron decodificar muestras de audio del archivo .m4a.")

    return np.concatenate(chunks, axis=0), sample_rate


def _write_m4a_audio(dest_path: str, audio_data: np.ndarray, sample_rate: int) -> None:
    """Codifica un arreglo float32 2D hacia .m4a (AAC en contenedor MP4/iPod)."""
    data_to_encode, target_sr = _adapt_audio_for_codec(
        audio_data,
        sample_rate,
        max_channels=2,
        allowed_rates=_AAC_SAMPLE_RATES,
    )
    layout = "mono" if data_to_encode.shape[1] == 1 else "stereo"

    frame_size = 1024
    total_frames = data_to_encode.shape[0]

    with av.open(dest_path, mode="w", format="ipod") as container:
        stream = container.add_stream("aac", rate=target_sr, layout=layout)
        stream.bit_rate = 192_000
        pts = 0

        for start in range(0, total_frames, frame_size):
            chunk = data_to_encode[start : start + frame_size]
            planar = np.ascontiguousarray(chunk.T, dtype=np.float32)
            frame = av.AudioFrame.from_ndarray(planar, format="fltp", layout=layout)
            frame.sample_rate = target_sr
            frame.pts = pts
            pts += chunk.shape[0]

            for packet in stream.encode(frame):
                container.mux(packet)

        for packet in stream.encode(None):
            container.mux(packet)


def _validate_audio_file(input_path: str) -> tuple[bool, str | None]:
    """
    Valida que la ruta corresponda a un archivo de audio real (.mp3, .m4a, .wav, .flac, .ogg)
    y que su ruta, contenedor binario, cabeceras y cotas de seguridad sean íntegros.
    """
    is_safe_path, path_err = _validate_safe_local_path(input_path)
    if not is_safe_path:
        return False, path_err

    path_obj = Path(input_path)
    try:
        if not path_obj.exists():
            return False, "El archivo seleccionado no existe."
        if not path_obj.is_file():
            return False, "La ruta seleccionada no corresponde a un archivo regular válido."
    except OSError:
        return False, "No se pudo verificar el archivo de entrada."

    ext = path_obj.suffix.lower()
    if ext not in _SUPPORTED_FORMATS:
        allowed_str = ", ".join(_SUPPORTED_FORMATS.keys())
        safe_ext = _sanitize_short_token(path_obj.suffix)
        return (
            False,
            f"Extensión no permitida ('{safe_ext}'). Formatos soportados: {allowed_str}.",
        )

    expected_format = _SUPPORTED_FORMATS[ext]

    try:
        file_size = path_obj.stat().st_size
    except OSError:
        return False, "No fue posible leer los metadatos del archivo seleccionado."

    if file_size < 44:
        return False, f"El archivo {ext} está vacío o truncado (tamaño insuficiente)."

    if file_size > _MAX_FILE_SIZE_BYTES:
        max_mb = _MAX_FILE_SIZE_BYTES // (1024 * 1024)
        return False, f"El archivo supera el tamaño máximo permitido ({max_mb} MB)."

    try:
        with path_obj.open("rb") as f:
            header = f.read(32)
    except OSError:
        return False, "Error de lectura al inspeccionar la cabecera del archivo."

    for bad_sig in _FORBIDDEN_SIGNATURES:
        if header.startswith(bad_sig):
            return (
                False,
                "Archivo rechazado por seguridad: la cabecera corresponde a un ejecutable o documento no válido.",
            )

    magic_format = _detect_magic_container(header)
    if magic_format is not None and magic_format != expected_format:
        return (
            False,
            f"Formato inválido: el archivo es un {magic_format} renombrado a {ext}.",
        )
    if expected_format in ("WAV", "FLAC", "OGG", "M4A") and magic_format != expected_format:
        return (
            False,
            f"Formato inválido: la cabecera binaria no corresponde a un {expected_format} real.",
        )
    if expected_format == "MP3" and not _has_valid_mp3_structure(path_obj, file_size):
        return (
            False,
            "Formato inválido: el archivo no posee una estructura de tramas MP3 auténtica.",
        )

    if expected_format == "M4A":
        try:
            with av.open(str(path_obj)) as container:
                fmt_name = (container.format.name or "").lower()
                if not any(tag in fmt_name for tag in ("m4a", "mp4", "mov", "3gp")):
                    return (
                        False,
                        "Formato inválido: el contenedor binario no corresponde a un archivo M4A válido.",
                    )

                attached_flag = int(getattr(av.stream.Disposition, "attached_pic", 0x0400))
                for vstream in container.streams.video:
                    codec_name = (vstream.codec_context.name or "").lower()
                    disp_val = int(getattr(vstream.disposition, "value", vstream.disposition) or 0)
                    is_cover = bool(disp_val & attached_flag) or (0 < int(vstream.frames or 0) <= 1)
                    if codec_name not in _ALLOWED_COVER_CODECS or not is_cover:
                        return (
                            False,
                            "Archivo rechazado: el contenedor .m4a incluye pistas de video no permitidas.",
                        )

                if not container.streams.audio:
                    return False, "El archivo .m4a no contiene pistas de audio válidas."

                stream = container.streams.audio[0]
                sr = int(stream.rate or stream.codec_context.sample_rate or 0)
                if sr < _MIN_SAMPLE_RATE or sr > _MAX_SAMPLE_RATE:
                    return (
                        False,
                        f"Frecuencia de muestreo no soportada ({sr} Hz). Rango válido: {_MIN_SAMPLE_RATE}-{_MAX_SAMPLE_RATE} Hz.",
                    )

                channels = int(
                    stream.codec_context.channels or (len(stream.layout.channels) if stream.layout else 0)
                )
                if channels <= 0 or channels > _MAX_CHANNELS:
                    return (
                        False,
                        f"Cantidad de canales no soportada ({channels}). Máximo permitido: {_MAX_CHANNELS}.",
                    )

                if container.duration is not None and container.duration > 0:
                    dur_sec = float(container.duration) / 1_000_000.0
                    if dur_sec > _MAX_DURATION_SEC:
                        return False, "La duración del archivo supera el límite máximo permitido (4 horas)."
            return True, None
        except Exception:
            return False, "El archivo .m4a está corrupto o no es un contenedor de audio válido."

    try:
        info = sf.info(str(path_obj))
    except Exception:
        return (
            False,
            f"El archivo {ext} está corrupto o no contiene un flujo de audio válido.",
        )

    detected_format = info.format.upper()
    if detected_format != expected_format:
        return (
            False,
            f"Formato inválido: el archivo no es un {expected_format} real (detectado: {detected_format}).",
        )

    if info.frames <= 0 or info.samplerate <= 0 or info.channels <= 0:
        return False, f"El archivo {ext} no contiene muestras de audio válidas."

    if info.samplerate < _MIN_SAMPLE_RATE or info.samplerate > _MAX_SAMPLE_RATE:
        return (
            False,
            f"Frecuencia de muestreo no soportada ({info.samplerate} Hz). Rango válido: {_MIN_SAMPLE_RATE}-{_MAX_SAMPLE_RATE} Hz.",
        )

    if info.channels > _MAX_CHANNELS:
        return (
            False,
            f"Cantidad de canales no soportada ({info.channels}). Máximo permitido: {_MAX_CHANNELS}.",
        )

    duration_est = float(info.frames) / float(info.samplerate)
    if duration_est > _MAX_DURATION_SEC or (info.frames * info.channels) > _MAX_TOTAL_SAMPLES:
        return False, "El archivo de audio excede el límite seguro de duración o memoria."

    return True, None


def process_audio(input_path: str) -> dict:
    """
    Valida el archivo de audio de entrada (.mp3, .m4a, .wav, .flac, .ogg), aplica reducción
    de ruido estacionario, preserva un maestro temporal sin pérdida con hash SHA-256
    y genera el archivo temporal de preescucha (.mp3) compatible con el reproductor.
    """
    cleanup_temp_files()

    is_valid, error_msg = _validate_audio_file(input_path)
    if not is_valid:
        return dict(
            ProcessResultDTO(
                success=False,
                temp_file_path=None,
                duration_sec=0.0,
                error_msg=error_msg,
            )
        )

    temp_mp3_path: str | None = None
    master_wav_path: str | None = None
    try:
        ext = Path(input_path).suffix.lower()
        if ext == ".m4a":
            audio_data, sample_rate = _read_m4a_audio(input_path)
        else:
            audio_data, sample_rate = _read_libsndfile_bounded(input_path)

        if audio_data.size == 0 or audio_data.shape[0] == 0:
            return dict(
                ProcessResultDTO(
                    success=False,
                    temp_file_path=None,
                    duration_sec=0.0,
                    error_msg="El archivo de audio no contiene muestras decodificables.",
                )
            )

        original_frames = audio_data.shape[0]
        duration_sec = round(float(original_frames) / float(sample_rate), 3)

        if duration_sec > _MAX_DURATION_SEC or audio_data.size > _MAX_TOTAL_SAMPLES:
            return dict(
                ProcessResultDTO(
                    success=False,
                    temp_file_path=None,
                    duration_sec=0.0,
                    error_msg="El archivo de audio supera los límites seguros de memoria.",
                )
            )

        if audio_data.shape[1] == 1:
            signal_in = audio_data[:, 0]
            clean_signal = nr.reduce_noise(
                y=signal_in,
                sr=sample_rate,
                stationary=True,
                prop_decrease=_PROP_DECREASE,
                chunk_size=_CHUNK_SIZE,
                padding=_PADDING,
                n_jobs=1,
            )
            clean_audio = np.asarray(clean_signal, dtype=np.float32).reshape(-1, 1)
        else:
            signal_in = audio_data.T
            clean_signal = nr.reduce_noise(
                y=signal_in,
                sr=sample_rate,
                stationary=True,
                prop_decrease=_PROP_DECREASE,
                chunk_size=_CHUNK_SIZE,
                padding=_PADDING,
                n_jobs=1,
            )
            clean_audio = np.asarray(clean_signal, dtype=np.float32).T

        if clean_audio.shape[0] > original_frames:
            clean_audio = clean_audio[:original_frames, :]
        elif clean_audio.shape[0] < original_frames:
            pad_len = original_frames - clean_audio.shape[0]
            clean_audio = np.pad(clean_audio, ((0, pad_len), (0, 0)), mode="constant")

        np.clip(clean_audio, -1.0, 1.0, out=clean_audio)

        preview_audio, preview_sr = _adapt_audio_for_codec(
            clean_audio,
            sample_rate,
            max_channels=2,
            allowed_rates=_MPEG_SAMPLE_RATES,
        )

        with _TEMP_LOCK:
            if _ENGINE_SHUTTING_DOWN:
                return dict(
                    ProcessResultDTO(
                        success=False,
                        temp_file_path=None,
                        duration_sec=0.0,
                        error_msg="Procesamiento cancelado por cierre de la aplicación.",
                    )
                )
            session_dir = _get_or_create_session_temp_dir()
            fd_wav, master_wav_path = tempfile.mkstemp(
                prefix="xeel_master_", suffix=".wav", dir=str(session_dir)
            )
            os.close(fd_wav)
            fd_mp3, temp_mp3_path = tempfile.mkstemp(
                prefix=_TEMP_PREFIX, suffix=_TEMP_SUFFIX, dir=str(session_dir)
            )
            os.close(fd_mp3)
            _ACTIVE_TEMP_FILES.add(master_wav_path)
            _ACTIVE_TEMP_FILES.add(temp_mp3_path)

            sf.write(master_wav_path, clean_audio, sample_rate, format="WAV", subtype="FLOAT")
            sf.write(temp_mp3_path, preview_audio, preview_sr, format="MP3")

            mp3_resolved = str(Path(temp_mp3_path).resolve())
            wav_resolved = str(Path(master_wav_path).resolve())
            _MASTER_WAV_MAP[mp3_resolved] = wav_resolved
            _AUTHORIZED_ARTIFACT_HASHES[mp3_resolved] = _sha256_file(Path(mp3_resolved))
            _AUTHORIZED_ARTIFACT_HASHES[wav_resolved] = _sha256_file(Path(wav_resolved))

        return dict(
            ProcessResultDTO(
                success=True,
                temp_file_path=temp_mp3_path,
                duration_sec=duration_sec,
                error_msg=None,
            )
        )

    except MemoryError:
        _discard_failed_temps(temp_mp3_path, master_wav_path)
        return dict(
            ProcessResultDTO(
                success=False,
                temp_file_path=None,
                duration_sec=0.0,
                error_msg="Memoria insuficiente o archivo excede el límite seguro para procesamiento.",
            )
        )
    except Exception:
        _discard_failed_temps(temp_mp3_path, master_wav_path)
        return dict(
            ProcessResultDTO(
                success=False,
                temp_file_path=None,
                duration_sec=0.0,
                error_msg="No fue posible completar el procesamiento espectral del archivo de audio.",
            )
        )


def _discard_failed_temps(*paths: str | None) -> None:
    """Elimina de forma segura archivos temporales parciales tras un fallo."""
    for p in paths:
        if not p:
            continue
        try:
            p_obj = Path(p)
            if not _is_reparse_point(p_obj) and p_obj.exists():
                p_obj.unlink()
        except OSError:
            pass
        with _TEMP_LOCK:
            _ACTIVE_TEMP_FILES.discard(p)


def export_clean_audio(temp_file_path: str, destination_path: str) -> dict:
    """
    Exporta de forma atómica el audio limpio a la ruta y formato elegidos por el usuario
    (.mp3, .m4a, .wav, .flac, .ogg) verificando integridad SHA-256 de temporales de sesión,
    revalidando orígenes externos y protegiendo contra condiciones TOCTOU.
    """
    ok_src_path, src_path_err = _validate_safe_local_path(temp_file_path)
    if not ok_src_path:
        return dict(ExportResultDTO(success=False, saved_path=None, error_msg=src_path_err))

    ok_dst_path, dst_path_err = _validate_safe_local_path(destination_path)
    if not ok_dst_path:
        return dict(ExportResultDTO(success=False, saved_path=None, error_msg=dst_path_err))

    temp_path_obj = Path(temp_file_path)
    try:
        if not temp_path_obj.exists() or not temp_path_obj.is_file():
            return dict(
                ExportResultDTO(
                    success=False,
                    saved_path=None,
                    error_msg="El archivo temporal de origen ya no se encuentra disponible.",
                )
            )
    except OSError:
        return dict(
            ExportResultDTO(
                success=False,
                saved_path=None,
                error_msg="No fue posible acceder al archivo temporal de origen.",
            )
        )

    dest_path_obj = Path(destination_path)
    if dest_path_obj.suffix == "":
        dest_path_obj = dest_path_obj.with_suffix(".mp3")

    ok_final_dst, final_dst_err = _validate_safe_local_path(str(dest_path_obj))
    if not ok_final_dst:
        return dict(ExportResultDTO(success=False, saved_path=None, error_msg=final_dst_err))

    dest_ext = dest_path_obj.suffix.lower()
    if dest_ext not in _SUPPORTED_FORMATS:
        allowed_str = ", ".join(_SUPPORTED_FORMATS.keys())
        safe_ext = _sanitize_short_token(dest_path_obj.suffix)
        return dict(
            ExportResultDTO(
                success=False,
                saved_path=None,
                error_msg=(
                    f"Formato de exportación no soportado ('{safe_ext}'). "
                    f"Formatos válidos: {allowed_str}."
                ),
            )
        )

    parent_dir = dest_path_obj.parent
    try:
        if _is_reparse_point(parent_dir) or not parent_dir.exists() or not parent_dir.is_dir():
            return dict(
                ExportResultDTO(
                    success=False,
                    saved_path=None,
                    error_msg="La carpeta de destino seleccionada no existe o no es válida.",
                )
            )
        if dest_path_obj.exists() and dest_path_obj.is_dir():
            return dict(
                ExportResultDTO(
                    success=False,
                    saved_path=None,
                    error_msg="La ruta de destino apunta a una carpeta existente.",
                )
            )
    except OSError:
        return dict(
            ExportResultDTO(
                success=False,
                saved_path=None,
                error_msg="No fue posible validar la carpeta de destino.",
            )
        )

    if _is_inside_session_dir(dest_path_obj):
        return dict(
            ExportResultDTO(
                success=False,
                saved_path=None,
                error_msg="Elija una carpeta de usuario fuera del directorio temporal interno.",
            )
        )

    # Verificar integridad de sesión o revalidar estrictamente si el archivo proviene de fuera de la sesión
    resolved_temp_key = str(temp_path_obj.resolve())
    with _TEMP_LOCK:
        expected_temp_hash = _AUTHORIZED_ARTIFACT_HASHES.get(resolved_temp_key)
        master_candidate_str = _MASTER_WAV_MAP.get(resolved_temp_key)

    if expected_temp_hash is not None:
        try:
            actual_temp_hash = _sha256_file(temp_path_obj)
        except OSError:
            return dict(
                ExportResultDTO(
                    success=False,
                    saved_path=None,
                    error_msg="No fue posible verificar la integridad del archivo temporal.",
                )
            )
        if not hmac.compare_digest(actual_temp_hash, expected_temp_hash):
            return dict(
                ExportResultDTO(
                    success=False,
                    saved_path=None,
                    error_msg="Alerta de seguridad: el archivo temporal fue modificado externamente.",
                )
            )
    else:
        valid_ext_src, ext_src_err = _validate_audio_file(str(temp_path_obj))
        if not valid_ext_src:
            return dict(ExportResultDTO(success=False, saved_path=None, error_msg=ext_src_err))

    # Re-exportación idempotente sobre el mismo archivo ya validado
    try:
        if dest_path_obj.exists() and os.path.samefile(str(temp_path_obj), str(dest_path_obj)):
            cleanup_temp_files()
            return dict(
                ExportResultDTO(
                    success=True,
                    saved_path=str(dest_path_obj.resolve()),
                    error_msg=None,
                )
            )
    except OSError:
        pass

    target_format = _SUPPORTED_FORMATS[dest_ext]

    source_for_hq = temp_path_obj
    if master_candidate_str:
        master_candidate = Path(master_candidate_str)
        if master_candidate.exists() and master_candidate.is_file() and not _is_reparse_point(master_candidate):
            with _TEMP_LOCK:
                expected_master_hash = _AUTHORIZED_ARTIFACT_HASHES.get(master_candidate_str)
            if expected_master_hash and hmac.compare_digest(_sha256_file(master_candidate), expected_master_hash):
                source_for_hq = master_candidate
            else:
                return dict(
                    ExportResultDTO(
                        success=False,
                        saved_path=None,
                        error_msg="Alerta de seguridad: el maestro temporal falló la verificación de integridad.",
                    )
                )

    staging_path: str | None = None
    try:
        fd_stage, staging_path = tempfile.mkstemp(
            prefix=".xeel_export_",
            suffix=dest_ext,
            dir=str(parent_dir),
        )
        os.close(fd_stage)

        if dest_ext == ".mp3" and temp_path_obj.suffix.lower() == ".mp3":
            shutil.copy2(str(temp_path_obj), staging_path)
        elif dest_ext == ".m4a":
            audio_data, sample_rate = _read_libsndfile_bounded(str(source_for_hq))
            _write_m4a_audio(staging_path, audio_data, sample_rate)
        elif dest_ext == ".mp3":
            audio_data, sample_rate = _read_libsndfile_bounded(str(source_for_hq))
            mp3_audio, mp3_sr = _adapt_audio_for_codec(
                audio_data, sample_rate, max_channels=2, allowed_rates=_MPEG_SAMPLE_RATES
            )
            sf.write(staging_path, mp3_audio, mp3_sr, format="MP3")
        elif dest_ext == ".ogg":
            audio_data, sample_rate = _read_libsndfile_bounded(str(source_for_hq))
            ogg_audio, ogg_sr = _adapt_audio_for_codec(
                audio_data, sample_rate, max_channels=2, max_rate=48000
            )
            sf.write(staging_path, ogg_audio, ogg_sr, format="OGG", subtype="VORBIS")
        elif dest_ext == ".flac":
            audio_data, sample_rate = _read_libsndfile_bounded(str(source_for_hq))
            flac_audio, flac_sr = _adapt_audio_for_codec(
                audio_data, sample_rate, max_channels=8, max_rate=192000
            )
            sf.write(staging_path, flac_audio, flac_sr, format="FLAC", subtype="PCM_24")
        else:  # .wav
            audio_data, sample_rate = _read_libsndfile_bounded(str(source_for_hq))
            sf.write(staging_path, audio_data, sample_rate, format=target_format, subtype="PCM_16")

        stage_obj = Path(staging_path)
        if not stage_obj.exists() or stage_obj.stat().st_size == 0:
            raise OSError("Archivo de salida vacío.")

        # Revalidación anti-TOCTOU inmediatamente antes del reemplazo atómico
        ok_recheck, _ = _validate_safe_local_path(str(dest_path_obj))
        if not ok_recheck or (dest_path_obj.exists() and dest_path_obj.is_dir()):
            raise PermissionError("El destino cambió a un estado no seguro antes de confirmar la escritura.")

        os.replace(staging_path, str(dest_path_obj))
        staging_path = None

        saved_resolved = str(dest_path_obj.resolve())
        cleanup_temp_files()

        # Autorizar el hash del archivo recién exportado por si el usuario re-exporta en la misma sesión
        try:
            with _TEMP_LOCK:
                _AUTHORIZED_ARTIFACT_HASHES[saved_resolved] = _sha256_file(Path(saved_resolved))
        except OSError:
            pass

        return dict(
            ExportResultDTO(
                success=True,
                saved_path=saved_resolved,
                error_msg=None,
            )
        )
    except PermissionError:
        _discard_failed_temps(staging_path)
        return dict(
            ExportResultDTO(
                success=False,
                saved_path=None,
                error_msg="Permiso denegado al guardar en la ubicación elegida (verifique que el archivo no esté en uso).",
            )
        )
    except MemoryError:
        _discard_failed_temps(staging_path)
        return dict(
            ExportResultDTO(
                success=False,
                saved_path=None,
                error_msg="Memoria insuficiente al codificar el archivo de exportación.",
            )
        )
    except OSError:
        _discard_failed_temps(staging_path)
        return dict(
            ExportResultDTO(
                success=False,
                saved_path=None,
                error_msg="Error de escritura en disco al exportar el archivo de audio limpio.",
            )
        )
    except Exception:
        _discard_failed_temps(staging_path)
        return dict(
            ExportResultDTO(
                success=False,
                saved_path=None,
                error_msg="Error al codificar el audio hacia el formato seleccionado.",
            )
        )


def cleanup_temp_files() -> bool:
    """
    Elimina exclusivamente los archivos temporales registrados en _ACTIVE_TEMP_FILES
    verificando ausencia de enlaces simbólicos y uniones NTFS (junctions).
    """
    global _SESSION_TEMP_DIR
    all_cleaned = True

    with _TEMP_LOCK:
        tracked_files = list(_ACTIVE_TEMP_FILES)
        session_dir = _SESSION_TEMP_DIR

        for file_path in tracked_files:
            try:
                p_obj = Path(file_path)
                if _is_reparse_point(p_obj):
                    _ACTIVE_TEMP_FILES.discard(file_path)
                    continue
                if p_obj.exists() and p_obj.is_file():
                    resolved_str = str(p_obj.resolve())
                    p_obj.unlink()
                    _AUTHORIZED_ARTIFACT_HASHES.pop(resolved_str, None)
                _ACTIVE_TEMP_FILES.discard(file_path)
            except OSError:
                all_cleaned = False

        if all_cleaned:
            _MASTER_WAV_MAP.clear()
            if session_dir is not None and session_dir.exists() and not _is_reparse_point(session_dir):
                try:
                    session_dir.rmdir()
                    _SESSION_TEMP_DIR = None
                except OSError:
                    pass

    return all_cleaned


def shutdown_engine() -> bool:
    """Marca cierre cooperativo definitivo e impide creación tardía de temporales por hilos worker."""
    global _ENGINE_SHUTTING_DOWN
    with _TEMP_LOCK:
        _ENGINE_SHUTTING_DOWN = True
        return cleanup_temp_files()


atexit.register(shutdown_engine)
