"""
Módulo 3 (ui_app.py): Ventana Principal (CustomTkinter) — Arquitectura XEEL V4 (MAX-TAC Hardened).

Responsabilidad:
- Interfaz gráfica 100% local en modo oscuro (600x460, no redimensionable) con orden de carga
  de DLLs endurecido (SetDllDirectoryW) y protección anti-reparse points.
- Sanitización de controles Unicode BiDi / caracteres invisibles en etiquetas y diálogos.
- Máquina de estados estricta y coherente (IDLE, FILE_SELECTED, PROCESSING, READY).
- Ejecución de limpieza de ruido en hilo secundario (threading.Thread + queue.Queue)
  con cierre cooperativo sincronizado (shutdown_engine) sin residuos en %TEMP%.
"""

from __future__ import annotations

import io
import os
import queue
import stat
import sys
import threading
import unicodedata
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Literal


class _NullStdStream(io.TextIOBase):
    """Flujo nulo en memoria para procesos GUI sin consola (pythonw.exe / PyInstaller --noconsole)."""

    encoding = "utf-8"

    def writable(self) -> bool:
        return True

    def write(self, s: str) -> int:
        return len(s) if isinstance(s, str) else 0

    def flush(self) -> None:
        return None


def _ensure_gui_stdio() -> None:
    """Garantiza que sys.stdout y sys.stderr nunca sean None en subsistema Windows GUI."""
    if sys.stdout is None:
        sys.stdout = _NullStdStream()
    if sys.stderr is None:
        sys.stderr = _NullStdStream()


def _harden_windows_dll_search_order() -> None:
    """Elimina el directorio de trabajo actual (CWD) del orden clásico de búsqueda LoadLibrary."""
    if sys.platform.startswith("win"):
        try:
            import ctypes

            ctypes.windll.kernel32.SetDllDirectoryW("")
        except Exception:
            pass


def _set_windows_app_user_model_id() -> None:
    """Asigna un AppUserModelID propio en Windows para mostrar el icono personalizado en la barra de tareas."""
    if sys.platform.startswith("win"):
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("XEEL.SoundOff.AudioCleaner.V4")
        except Exception:
            pass


def _is_reparse_dir_or_file(path_obj: Path) -> bool:
    """Comprueba ausencia de enlaces simbólicos y NTFS Directory Junctions."""
    try:
        if path_obj.is_symlink():
            return True
        if hasattr(path_obj, "is_junction") and path_obj.is_junction():
            return True
        st = os.lstat(path_obj)
        if getattr(st, "st_reparse_tag", 0) != 0:
            return True
        return bool(getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    except OSError:
        return True


def _sanitize_ui_text(text: str, max_len: int = 64) -> str:
    """Filtra caracteres de control y bidireccionales Unicode (RLO/BiDi) y acota longitud en UI."""
    cleaned = "".join(ch for ch in text if unicodedata.category(ch) not in ("Cc", "Cf")).strip()
    if len(cleaned) > max_len:
        return f"{cleaned[: max_len - 1]}…"
    return cleaned


def _resolve_app_icon_path() -> Path | None:
    """Localiza assets/app_icon.ico de forma segura en ejecución local o congelada."""
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "assets" / "app_icon.ico")
    candidates.append(Path(__file__).resolve().parent / "assets" / "app_icon.ico")

    for icon_path in candidates:
        try:
            if icon_path.exists() and icon_path.is_file() and not _is_reparse_dir_or_file(icon_path):
                return icon_path
        except OSError:
            continue
    return None


_ensure_gui_stdio()
_harden_windows_dll_search_order()
_set_windows_app_user_model_id()

_DLL_DIR_HANDLES: list[object] = []


def _configure_frozen_meipass_env() -> None:
    """Registra directorios de DLLs internas cuando se ejecuta congelado con PyInstaller."""
    if not getattr(sys, "frozen", False):
        return
    meipass = getattr(sys, "_MEIPASS", None)
    if not meipass:
        return
    base = Path(meipass)
    try:
        if not base.exists() or not base.is_dir() or _is_reparse_dir_or_file(base):
            return
    except OSError:
        return

    if hasattr(os, "add_dll_directory"):
        for sub in ("", "_soundfile_data", "av.libs", "numpy.libs", "scipy.libs", "pygame"):
            candidate = base / sub if sub else base
            try:
                if candidate.exists() and candidate.is_dir() and not _is_reparse_dir_or_file(candidate):
                    handle = os.add_dll_directory(str(candidate.resolve()))
                    _DLL_DIR_HANDLES.append(handle)
            except OSError:
                pass


_configure_frozen_meipass_env()

import customtkinter as ctk  # noqa: E402

import audio_engine  # noqa: E402
import audio_player  # noqa: E402

UIState = Literal["IDLE", "FILE_SELECTED", "PROCESSING", "READY"]


def format_seconds_mmss(seconds: float) -> str:
    """Formatea una cantidad de segundos (float) en formato MM:SS."""
    total_sec = max(0, int(round(seconds)))
    minutes = total_sec // 60
    secs = total_sec % 60
    return f"{minutes:02d}:{secs:02d}"


class NoiseSuppressorApp(ctk.CTk):
    """Ventana principal de la aplicación de supresión de ruido y reproductor de audio."""

    WINDOW_WIDTH = 600
    WINDOW_HEIGHT = 460
    CLOCK_POLL_MS = 200
    QUEUE_POLL_MS = 100

    def __init__(self) -> None:
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")
        super().__init__()

        # Rehabilitar el motor si una instancia previa en el mismo proceso ejecutó shutdown_engine()
        audio_engine._ENGINE_SHUTTING_DOWN = False

        self.title("SOUND-OFF — Supresor de Ruido y Reproductor de Audio")
        self._center_window(self.WINDOW_WIDTH, self.WINDOW_HEIGHT)
        self.resizable(False, False)

        # Estado interno de datos y concurrencia
        self.current_state: UIState = "IDLE"
        self.selected_file_path: str | None = None
        self.temp_file_path: str | None = None
        self.duration_sec: float = 0.0
        self._is_closing: bool = False
        self._result_queue: queue.Queue[dict] = queue.Queue()
        self._clock_after_id: str | None = None
        self._queue_after_id: str | None = None
        self._icon_after_id: str | None = None

        # Aplicar icono personalizado ahora y tras los 200ms internos de CustomTkinter
        self._apply_window_icon()
        self._icon_after_id = self.after(250, self._apply_window_icon)

        # Protocolo de cierre seguro con la X de la ventana
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        # Construcción de los 3 paneles
        self._build_ui()

        # Estado inicial e inicio del reloj en vivo
        self._set_ui_state("IDLE")
        self._schedule_clock_update()

    def _apply_window_icon(self) -> None:
        """Aplica el icono .ico personalizado a la ventana principal si está disponible."""
        if self._is_closing:
            return
        icon_path = _resolve_app_icon_path()
        if icon_path is not None:
            try:
                self.iconbitmap(str(icon_path))
            except Exception:
                pass

    def _center_window(self, width: int, height: int) -> None:
        """Centra la ventana de dimensiones fijas en la pantalla del usuario."""
        self.update_idletasks()
        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()
        pos_x = max(0, (screen_w - width) // 2)
        pos_y = max(0, (screen_h - height) // 2)
        self.geometry(f"{width}x{height}+{pos_x}+{pos_y}")

    def _build_ui(self) -> None:
        """Construye los 3 paneles (Carga, Limpieza, Preescucha/Exportación)."""
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure((0, 1, 2), weight=1)

        # 1. PANEL SUPERIOR (Carga)
        self.top_frame = ctk.CTkFrame(self, corner_radius=10)
        self.top_frame.grid(row=0, column=0, padx=18, pady=(16, 8), sticky="nsew")
        self.top_frame.grid_columnconfigure(0, weight=1)

        self.lbl_title = ctk.CTkLabel(
            self.top_frame,
            text="🎙️ Supresor de Ruido de Voz y Reproductor de Audio",
            font=ctk.CTkFont(size=17, weight="bold"),
        )
        self.lbl_title.grid(row=0, column=0, padx=16, pady=(12, 6))

        self.btn_select = ctk.CTkButton(
            self.top_frame,
            text="📂 Seleccionar Audio",
            width=220,
            height=34,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._on_select_file,
        )
        self.btn_select.grid(row=1, column=0, padx=16, pady=4)

        self.lbl_file_info = ctk.CTkLabel(
            self.top_frame,
            text="Ningún archivo seleccionado (.mp3, .m4a, .wav, .flac, .ogg)",
            font=ctk.CTkFont(size=12),
            text_color="#A0AEC0",
        )
        self.lbl_file_info.grid(row=2, column=0, padx=16, pady=(2, 10))

        # 2. PANEL CENTRAL (Limpieza)
        self.mid_frame = ctk.CTkFrame(self, corner_radius=10)
        self.mid_frame.grid(row=1, column=0, padx=18, pady=8, sticky="nsew")
        self.mid_frame.grid_columnconfigure(0, weight=1)

        self.btn_clean = ctk.CTkButton(
            self.mid_frame,
            text="✨ Limpiar Ruido de Fondo",
            width=240,
            height=36,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._on_clean_audio,
        )
        self.btn_clean.grid(row=0, column=0, padx=16, pady=(14, 8))

        self.progress_bar = ctk.CTkProgressBar(
            self.mid_frame,
            width=420,
            height=12,
            mode="determinate",
        )
        self.progress_bar.set(0.0)
        self.progress_bar.grid(row=1, column=0, padx=24, pady=6)

        self.lbl_status = ctk.CTkLabel(
            self.mid_frame,
            text="Esperando archivo...",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color="#CBD5E0",
        )
        self.lbl_status.grid(row=2, column=0, padx=16, pady=(2, 12))

        # 3. PANEL INFERIOR (Preescucha y Exportación)
        self.bot_frame = ctk.CTkFrame(self, corner_radius=10)
        self.bot_frame.grid(row=2, column=0, padx=18, pady=(8, 16), sticky="nsew")
        self.bot_frame.grid_columnconfigure(0, weight=1)

        self.controls_frame = ctk.CTkFrame(self.bot_frame, fg_color="transparent")
        self.controls_frame.grid(row=0, column=0, padx=16, pady=(12, 4))

        self.btn_play = ctk.CTkButton(
            self.controls_frame,
            text="▶ Play",
            width=100,
            height=32,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._on_play,
        )
        self.btn_play.grid(row=0, column=0, padx=6, pady=2)

        self.btn_pause = ctk.CTkButton(
            self.controls_frame,
            text="⏸ Pausa",
            width=100,
            height=32,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._on_pause,
        )
        self.btn_pause.grid(row=0, column=1, padx=6, pady=2)

        self.btn_stop = ctk.CTkButton(
            self.controls_frame,
            text="⏹ Stop",
            width=100,
            height=32,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._on_stop,
        )
        self.btn_stop.grid(row=0, column=2, padx=6, pady=2)

        self.lbl_clock = ctk.CTkLabel(
            self.bot_frame,
            text="00:00 / 00:00",
            font=ctk.CTkFont(family="Consolas", size=14, weight="bold"),
            text_color="#E2E8F0",
        )
        self.lbl_clock.grid(row=1, column=0, padx=16, pady=4)

        self.btn_export = ctk.CTkButton(
            self.bot_frame,
            text="💾 Guardar Audio Limpio",
            width=240,
            height=36,
            fg_color="#1F8B4C",
            hover_color="#166637",
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._on_export_file,
        )
        self.btn_export.grid(row=2, column=0, padx=16, pady=(4, 12))

    def _set_ui_state(self, state: UIState) -> None:
        """Transiciona los controles entre IDLE, FILE_SELECTED, PROCESSING y READY."""
        if self._is_closing:
            return

        self.current_state = state

        if state == "IDLE":
            self.btn_select.configure(state="normal")
            self.btn_clean.configure(state="disabled")
            self.btn_play.configure(state="disabled")
            self.btn_pause.configure(state="disabled")
            self.btn_stop.configure(state="disabled")
            self.btn_export.configure(state="disabled")

            self.progress_bar.stop()
            self.progress_bar.configure(mode="determinate")
            self.progress_bar.set(0.0)
            self.lbl_status.configure(text="Esperando archivo...", text_color="#CBD5E0")
            self.lbl_clock.configure(text="00:00 / 00:00")

        elif state == "FILE_SELECTED":
            self.btn_select.configure(state="normal")
            self.btn_clean.configure(state="normal")
            self.btn_play.configure(state="disabled")
            self.btn_pause.configure(state="disabled")
            self.btn_stop.configure(state="disabled")
            self.btn_export.configure(state="disabled")

            self.progress_bar.stop()
            self.progress_bar.configure(mode="determinate")
            self.progress_bar.set(0.0)
            self.lbl_status.configure(text="Archivo listo para limpiar...", text_color="#CBD5E0")
            self.lbl_clock.configure(text="00:00 / 00:00")

        elif state == "PROCESSING":
            self.btn_select.configure(state="disabled")
            self.btn_clean.configure(state="disabled")
            self.btn_play.configure(state="disabled")
            self.btn_pause.configure(state="disabled")
            self.btn_stop.configure(state="disabled")
            self.btn_export.configure(state="disabled")

            self.progress_bar.configure(mode="indeterminate")
            self.progress_bar.start()
            self.lbl_status.configure(
                text="Limpiando ruido en segundo plano...",
                text_color="#63B3ED",
            )

        elif state == "READY":
            self.btn_select.configure(state="normal")
            self.btn_clean.configure(state="normal")
            self.btn_play.configure(state="normal")
            self.btn_pause.configure(state="normal")
            self.btn_stop.configure(state="normal")
            self.btn_export.configure(state="normal")

            self.progress_bar.stop()
            self.progress_bar.configure(mode="determinate")
            self.progress_bar.set(1.0)
            self.lbl_status.configure(
                text="¡Audio limpio y listo!",
                text_color="#48BB78",
            )
            total_str = format_seconds_mmss(self.duration_sec)
            self.lbl_clock.configure(text=f"00:00 / {total_str}")

    def _on_select_file(self) -> None:
        """Abre el selector multiformato de archivos de audio y prepara FILE_SELECTED."""
        if self.current_state == "PROCESSING":
            return
        file_path = filedialog.askopenfilename(
            title="Seleccionar grabación de voz",
            filetypes=[
                ("Archivos de Audio", "*.mp3 *.m4a *.wav *.flac *.ogg"),
                ("Archivo MP3 (*.mp3)", "*.mp3"),
                ("Audio iPhone M4A (*.m4a)", "*.m4a"),
                ("Archivo WAV (*.wav)", "*.wav"),
                ("Archivo FLAC (*.flac)", "*.flac"),
                ("Archivo OGG (*.ogg)", "*.ogg"),
                ("Todos los archivos", "*.*"),
            ],
        )
        if not file_path:
            return

        self.select_file_from_path(file_path)

    def select_file_from_path(self, file_path: str) -> None:
        """Configura la ruta del archivo seleccionado deteniendo previamente reproducción y temporales."""
        if self.current_state == "PROCESSING":
            return

        audio_player.stop()
        audio_engine.cleanup_temp_files()

        self.selected_file_path = file_path
        self.temp_file_path = None
        self.duration_sec = 0.0

        safe_name = _sanitize_ui_text(Path(file_path).name, max_len=46)
        self.lbl_file_info.configure(
            text=f"📄 {safe_name} (Duración: pendiente de análisis)",
            text_color="#E2E8F0",
        )
        self._set_ui_state("FILE_SELECTED")

    def _on_clean_audio(self) -> None:
        """Inicia la limpieza de ruido en un hilo secundario daemon."""
        if not self.selected_file_path or self.current_state == "PROCESSING":
            return

        audio_player.stop()

        while not self._result_queue.empty():
            try:
                self._result_queue.get_nowait()
            except queue.Empty:
                break

        self._set_ui_state("PROCESSING")

        worker = threading.Thread(
            target=self._worker_process_audio,
            args=(self.selected_file_path,),
            daemon=True,
        )
        worker.start()
        self._schedule_queue_check()

    def _worker_process_audio(self, input_path: str) -> None:
        """Ejecuta audio_engine.process_audio en segundo plano con descarte limpio si la ventana cerró."""
        result = audio_engine.process_audio(input_path)
        if self._is_closing:
            audio_engine.shutdown_engine()
            return
        self._result_queue.put(result)

    def _schedule_queue_check(self) -> None:
        """Programa la revisión periódica de la cola de resultados en el hilo principal."""
        if self._is_closing:
            return
        self._queue_after_id = self.after(self.QUEUE_POLL_MS, self._check_processing_queue)

    def _check_processing_queue(self) -> None:
        """Revisa en el hilo principal si el hilo secundario terminó de procesar el audio."""
        if self._is_closing:
            return

        try:
            result = self._result_queue.get_nowait()
        except queue.Empty:
            if self.current_state == "PROCESSING":
                self._schedule_queue_check()
            return

        self._handle_process_result(result)

    def _handle_process_result(self, result: dict) -> None:
        """Procesa el ProcessResultDTO en el hilo principal de la GUI."""
        if self._is_closing:
            return

        success = bool(result.get("success", False))
        temp_path = result.get("temp_file_path")
        duration = float(result.get("duration_sec", 0.0))
        error_msg = _sanitize_ui_text(
            str(result.get("error_msg") or "No se pudo procesar el archivo de audio seleccionado."),
            max_len=240,
        )

        if not success or not temp_path:
            self.temp_file_path = None
            self.duration_sec = 0.0
            self._set_ui_state("IDLE")
            self.lbl_file_info.configure(
                text="Archivo rechazado o inválido",
                text_color="#FC8181",
            )
            self.lbl_status.configure(
                text="Error al procesar el archivo.",
                text_color="#FC8181",
            )
            if os.environ.get("XEEL_SILENT_DIALOGS") != "1":
                messagebox.showerror("Error de Validación / Procesamiento", error_msg)
            return

        track_loaded = audio_player.load_track(temp_path)
        if not track_loaded:
            audio_engine.cleanup_temp_files()
            self.temp_file_path = None
            self.duration_sec = 0.0
            self._set_ui_state("IDLE")
            self.lbl_status.configure(
                text="Error al cargar la preescucha.",
                text_color="#FC8181",
            )
            if os.environ.get("XEEL_SILENT_DIALOGS") != "1":
                messagebox.showerror(
                    "Error del Reproductor",
                    "El audio fue procesado pero no pudo cargarse en el reproductor local.",
                )
            return

        self.temp_file_path = temp_path
        self.duration_sec = duration

        raw_name = Path(self.selected_file_path).name if self.selected_file_path else "audio"
        safe_name = _sanitize_ui_text(raw_name, max_len=44)
        dur_str = format_seconds_mmss(self.duration_sec)
        self.lbl_file_info.configure(
            text=f"📄 {safe_name}  •  Duración: {dur_str} ({self.duration_sec:.1f}s)",
            text_color="#E2E8F0",
        )
        self._set_ui_state("READY")

    def _on_play(self) -> None:
        if self.current_state != "READY":
            return
        audio_player.play()
        self._refresh_clock_label()

    def _on_pause(self) -> None:
        if self.current_state != "READY":
            return
        audio_player.pause()
        self._refresh_clock_label()

    def _on_stop(self) -> None:
        if self.current_state != "READY":
            return
        audio_player.stop()
        self._refresh_clock_label()

    def _schedule_clock_update(self) -> None:
        if self._is_closing:
            return
        self._clock_after_id = self.after(self.CLOCK_POLL_MS, self._update_clock_loop)

    def _update_clock_loop(self) -> None:
        if self._is_closing:
            return
        if self.current_state == "READY":
            self._refresh_clock_label()
        self._schedule_clock_update()

    def _refresh_clock_label(self) -> None:
        status = audio_player.get_status()
        current_pos = float(status.get("current_pos_sec", 0.0))
        if self.duration_sec > 0:
            current_pos = min(current_pos, self.duration_sec)

        cur_str = format_seconds_mmss(current_pos)
        tot_str = format_seconds_mmss(self.duration_sec)
        self.lbl_clock.configure(text=f"{cur_str} / {tot_str}")

    def _on_export_file(self) -> None:
        """Abre el diálogo para guardar el audio limpio en .mp3, .m4a, .wav, .flac u .ogg."""
        if self.current_state != "READY" or not self.temp_file_path:
            return

        default_ext = ".mp3"
        default_name = "voz_limpia.mp3"
        if self.selected_file_path:
            orig_path = Path(self.selected_file_path)
            if orig_path.suffix.lower() in (".mp3", ".m4a", ".wav", ".flac", ".ogg"):
                default_ext = orig_path.suffix.lower()
            safe_stem = _sanitize_ui_text(orig_path.stem, max_len=48) or "voz"
            default_name = f"{safe_stem}_limpio{default_ext}"

        dest_path = filedialog.asksaveasfilename(
            title="Guardar Audio Limpio",
            defaultextension=default_ext,
            initialfile=default_name,
            filetypes=[
                ("Archivo MP3 (*.mp3)", "*.mp3"),
                ("Audio iPhone M4A (*.m4a)", "*.m4a"),
                ("Archivo WAV (*.wav)", "*.wav"),
                ("Archivo FLAC (*.flac)", "*.flac"),
                ("Archivo OGG (*.ogg)", "*.ogg"),
            ],
        )
        if not dest_path:
            return

        self.export_to_path(dest_path)

    def export_to_path(self, dest_path: str) -> dict:
        """Ejecuta la exportación liberando antes el archivo temporal en el reproductor."""
        if not self.temp_file_path:
            return {"success": False, "saved_path": None, "error_msg": "No hay audio limpio disponible."}

        previous_temp = self.temp_file_path
        audio_player.stop()

        export_res = audio_engine.export_clean_audio(previous_temp, dest_path)
        if export_res.get("success") and export_res.get("saved_path"):
            saved_path = str(export_res["saved_path"])
            saved_ext = Path(saved_path).suffix.lower()

            if saved_ext == ".mp3" and audio_player.load_track(saved_path):
                self.temp_file_path = saved_path
                self.current_state = "READY"
            else:
                self.temp_file_path = None
                self._set_ui_state("FILE_SELECTED")
                self.progress_bar.set(1.0)

            safe_saved_name = _sanitize_ui_text(Path(saved_path).name, max_len=48)
            self.lbl_status.configure(
                text=f"¡Guardado exitosamente en {safe_saved_name}!",
                text_color="#48BB78",
            )
            if os.environ.get("XEEL_SILENT_DIALOGS") != "1":
                safe_full_path = _sanitize_ui_text(saved_path, max_len=240)
                messagebox.showinfo(
                    "Exportación Exitosa",
                    f"El archivo de audio limpio se guardó correctamente en:\n{safe_full_path}",
                )
        else:
            if Path(previous_temp).exists():
                audio_player.load_track(previous_temp)
            err = _sanitize_ui_text(
                str(export_res.get("error_msg") or "Error desconocido al guardar el archivo."),
                max_len=240,
            )
            if os.environ.get("XEEL_SILENT_DIALOGS") != "1":
                messagebox.showerror("Error al Exportar", err)

        return export_res

    def _on_close(self) -> None:
        """Protocolo de cierre cooperativo seguro (WM_DELETE_WINDOW)."""
        self._is_closing = True

        if self._icon_after_id is not None:
            try:
                self.after_cancel(self._icon_after_id)
            except Exception:
                pass
            self._icon_after_id = None

        if self._clock_after_id is not None:
            try:
                self.after_cancel(self._clock_after_id)
            except Exception:
                pass
            self._clock_after_id = None

        if self._queue_after_id is not None:
            try:
                self.after_cancel(self._queue_after_id)
            except Exception:
                pass
            self._queue_after_id = None

        try:
            audio_player.stop()
        finally:
            try:
                audio_engine.shutdown_engine()
            finally:
                self.destroy()


if __name__ == "__main__":
    app = NoiseSuppressorApp()
    app.mainloop()
