"""
Módulo 2 (audio_player.py): Controlador de Reproducción — Arquitectura XEEL V4 (MAX-TAC Hardened).

Responsabilidad:
- Cargar el archivo temporal .mp3 generado por el Módulo 1 rechazando enlaces simbólicos,
  NTFS Directory Junctions, rutas UNC y flujos ADS.
- Controlar la reproducción (Play, Pause, Stop) en segundo plano sin bloquear la UI,
  evitando reinicios bruscos o pausas fantasma tras finalizar naturalmente una pista.
- Exponer el estado actual de reproducción y posición en segundos.
- Liberar descriptores de archivo en Windows (unload) al detener o cambiar de pista.
"""

from __future__ import annotations

import atexit
import os
import stat
import threading
from pathlib import Path
from typing import TypedDict

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import pygame  # noqa: E402
import soundfile as sf  # noqa: E402


class PlayerStatusDTO(TypedDict):
    """Contrato de salida para get_status."""

    is_playing: bool
    current_pos_sec: float


_PLAYER_LOCK = threading.RLock()
_loaded_track: str | None = None
_is_loaded_in_mixer: bool = False
_is_playing: bool = False
_is_paused: bool = False
_paused_pos_sec: float = 0.0


def _is_reparse_or_unsafe(path_obj: Path) -> bool:
    """Detecta symlinks y NTFS junctions en el archivo o sus directorios ancestros."""
    try:
        for candidate in (path_obj, *path_obj.parents):
            if candidate.is_symlink():
                return True
            if hasattr(candidate, "is_junction") and candidate.is_junction():
                return True
            if candidate.exists():
                st = os.lstat(candidate)
                if getattr(st, "st_reparse_tag", 0) != 0:
                    return True
                if getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
                    return True
        return False
    except OSError:
        return True


def _ensure_mixer_initialized() -> bool:
    """Inicializa pygame.mixer de forma perezosa con fallback dummy si no hay hardware activo."""
    try:
        if pygame.mixer.get_init() is not None:
            return True
        pygame.mixer.init(frequency=44100, size=-16, channels=2, buffer=2048)
        return True
    except pygame.error:
        try:
            os.environ["SDL_AUDIODRIVER"] = "dummy"
            pygame.mixer.init(frequency=44100, size=-16, channels=2, buffer=2048)
            return True
        except Exception:
            return False
    except Exception:
        return False


def _validate_playable_mp3(file_path: str) -> bool:
    """Verifica que el archivo sea local, sin reparse points/ADS y contenedor MP3 válido."""
    if not isinstance(file_path, str) or not file_path.strip() or "\x00" in file_path:
        return False
    stripped = file_path.strip()
    if stripped.startswith("\\\\") or stripped.startswith("//"):
        return False

    path_obj = Path(file_path)
    if ":" in path_obj.name:
        return False

    try:
        if _is_reparse_or_unsafe(path_obj) or not path_obj.exists() or not path_obj.is_file():
            return False
        if path_obj.suffix.lower() != ".mp3":
            return False
        if path_obj.stat().st_size < 128:
            return False
        info = sf.info(str(path_obj))
        return info.format.upper() == "MP3" and info.frames > 0 and info.samplerate > 0
    except Exception:
        return False


def load_track(file_path: str) -> bool:
    """Carga un archivo .mp3 en el reproductor liberando cualquier pista previa."""
    global _loaded_track, _is_loaded_in_mixer, _is_playing, _is_paused, _paused_pos_sec

    with _PLAYER_LOCK:
        stop()

        if not _validate_playable_mp3(file_path):
            _loaded_track = None
            _is_loaded_in_mixer = False
            return False

        if not _ensure_mixer_initialized():
            _loaded_track = None
            _is_loaded_in_mixer = False
            return False

        try:
            resolved_path = str(Path(file_path).resolve())
            pygame.mixer.music.load(resolved_path)
            _loaded_track = resolved_path
            _is_loaded_in_mixer = True
            _is_playing = False
            _is_paused = False
            _paused_pos_sec = 0.0
            return True
        except Exception:
            _loaded_track = None
            _is_loaded_in_mixer = False
            _is_playing = False
            _is_paused = False
            _paused_pos_sec = 0.0
            return False


def play() -> None:
    """Inicia o reanuda la reproducción de forma idempotente."""
    global _is_loaded_in_mixer, _is_playing, _is_paused, _paused_pos_sec

    with _PLAYER_LOCK:
        if not _loaded_track:
            return

        if not _ensure_mixer_initialized():
            return

        try:
            if _is_playing and not _is_paused:
                if bool(pygame.mixer.music.get_busy()):
                    return
                _is_playing = False

            if _is_paused and _is_loaded_in_mixer:
                pygame.mixer.music.unpause()
                _is_paused = False
                _is_playing = True
                return

            if not _is_loaded_in_mixer:
                track_obj = Path(_loaded_track)
                if _is_reparse_or_unsafe(track_obj) or not track_obj.exists() or not track_obj.is_file():
                    return
                pygame.mixer.music.load(_loaded_track)
                _is_loaded_in_mixer = True

            pygame.mixer.music.play()
            _is_playing = True
            _is_paused = False
            _paused_pos_sec = 0.0
        except Exception:
            _is_playing = False
            _is_paused = False


def pause() -> None:
    """Pausa la reproducción activa conservando la posición actual en segundos."""
    global _is_playing, _is_paused, _paused_pos_sec

    with _PLAYER_LOCK:
        if not _is_playing or _is_paused:
            return

        if pygame.mixer.get_init() is None:
            return

        try:
            if not bool(pygame.mixer.music.get_busy()):
                _is_playing = False
                _is_paused = False
                _paused_pos_sec = 0.0
                return

            pos_ms = pygame.mixer.music.get_pos()
            if pos_ms >= 0:
                _paused_pos_sec = round(float(pos_ms) / 1000.0, 2)
            pygame.mixer.music.pause()
            _is_paused = True
            _is_playing = False
        except Exception:
            _is_playing = False


def stop() -> None:
    """Detiene la reproducción, reinicia posición a 0.0s y libera el descriptor (unload)."""
    global _is_loaded_in_mixer, _is_playing, _is_paused, _paused_pos_sec

    with _PLAYER_LOCK:
        _is_playing = False
        _is_paused = False
        _paused_pos_sec = 0.0

        if pygame.mixer.get_init() is not None:
            try:
                pygame.mixer.music.stop()
            except Exception:
                pass
            try:
                pygame.mixer.music.unload()
            except Exception:
                pass

        _is_loaded_in_mixer = False


def get_status() -> dict:
    """Obtiene el estado actual del reproductor y su posición en segundos."""
    global _is_playing, _is_paused, _paused_pos_sec

    with _PLAYER_LOCK:
        if pygame.mixer.get_init() is None or not _loaded_track:
            return dict(PlayerStatusDTO(is_playing=False, current_pos_sec=0.0))

        if _is_paused:
            return dict(PlayerStatusDTO(is_playing=False, current_pos_sec=_paused_pos_sec))

        if _is_playing:
            try:
                busy = bool(pygame.mixer.music.get_busy())
                if not busy:
                    _is_playing = False
                    _paused_pos_sec = 0.0
                    return dict(PlayerStatusDTO(is_playing=False, current_pos_sec=0.0))

                pos_ms = pygame.mixer.music.get_pos()
                pos_sec = round(max(0.0, float(pos_ms) / 1000.0), 2) if pos_ms >= 0 else 0.0
                return dict(PlayerStatusDTO(is_playing=True, current_pos_sec=pos_sec))
            except Exception:
                _is_playing = False
                return dict(PlayerStatusDTO(is_playing=False, current_pos_sec=0.0))

        return dict(PlayerStatusDTO(is_playing=False, current_pos_sec=0.0))


def _shutdown_mixer() -> None:
    """Libera recursos de audio y archivos abiertos al cerrar la aplicación."""
    try:
        stop()
        if pygame.mixer.get_init() is not None:
            pygame.mixer.quit()
    except Exception:
        pass


atexit.register(_shutdown_mixer)
