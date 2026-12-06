# XEEL_STATE.md — Estado Consolidado del Proyecto (Protocolo XEEL V4)

## 1. ESTADO GENERAL
* **Proyecto:** Aplicación Local de Supresión de Ruido de Voz y Reproductor de Audio Multiformato (`.mp3`, `.m4a`, `.wav`, `.flac`, `.ogg`).
* **Versión de Arquitectura:** `XEEL V4` (Auditado, blindado en seguridad y verificado E2E).
* **Estado Actual:** **100% OPERATIVO, PARCHEADO Y VERIFICADO (9/9 suites automatizadas + matriz 5x5 + 96 kHz + multicanal + GUI sin consola `pythonw.exe`).**
* **Persistencia:** Cero persistencia de usuario; archivos temporales aislados por proceso en subdirectorio privado (`xeel_clean_s<PID>_*`) dentro de `%LOCALAPPDATA%\Temp` con destrucción automática al exportar, seleccionar nuevo archivo o cerrar la ventana.

---

## 2. COMANDOS OFICIALES
* **Ejecución normal sin consola (compatible con Windows 11 Smart App Control):**
  * Doble clic en `XEEL Audio Cleaner.lnk` o en `iniciar_app.bat`.
  * Por línea de comandos: `.\.venv\Scripts\pythonw.exe ui_app.py`
* **Ejecución con consola de depuración:**
  * `.\.venv\Scripts\python.exe ui_app.py`
* **Ejecución de la suite completa de pruebas (unitarias, seguridad, regresión y GUI):**
  * `.\.venv\Scripts\python.exe -m unittest test_suite.py -v`
* **Compilación de ejecutables `.exe` (`--onefile` y `--onedir`):**
  * `.\.venv\Scripts\python.exe build_app.py`
  * *(Opcional para distribución en Windows 11 con Smart App Control activo)*: definir `$env:XEEL_SIGN_THUMBPRINT="<SHA1_40_HEX>"` antes de ejecutar `build_app.py` para firmado Authenticode automático con `signtool.exe`.

---

## 3. STACK TECNOLÓGICO
* **Lenguaje y Entorno:** `Python 3.12.15` (`.venv` local).
* **Procesamiento Espectral DSP:** `noisereduce==3.0.3`, `scipy==1.18.1`, `numpy==2.5.4`.
* **Decodificación / Codificación Multiformato:** `soundfile==0.14.0` (`libsndfile` embebido para `.mp3`, `.wav`, `.flac`, `.ogg`) y `av==19.0.2` (`PyAV` / FFmpeg embebido en memoria para `.m4a` AAC/ALAC).
* **Reproducción Asíncrona:** `pygame==2.6.1` (`SDL2_mixer`).
* **Interfaz Gráfica:** `customtkinter==6.0.0`, `darkdetect==0.8.0`.
* **Empaquetado:** `pyinstaller==6.22.3`.

---

## 4. ÁRBOL DE ARCHIVOS
```text
supresor de sonido/
├── .gitignore                        # Exclusiones de entorno, binarios, secretos y temporales
├── README.md                         # Documentación principal y miniatura del repositorio
├── assets/
│   ├── app_icon.ico                  # Icono multirresolución (16px–256px) de ventana y accesos directos
│   └── preview.svg                   # Miniatura vectorial/embebida compatible con GitHub
├── audio_engine.py                   # Módulo 1: Validación antifraude, DSP, maestro WAV y exportación atómica
├── audio_player.py                   # Módulo 2: Reproductor asíncrono SDL2 y liberación de descriptores
├── ui_app.py                         # Módulo 3: Interfaz CustomTkinter, máquina de estados y flujos seguros
├── build_app.py                      # Módulo 4: Compilación PyInstaller, firma Authenticode opcional y .lnk
├── test_suite.py                     # Suite automatizada (9 bloques: matriz 5x5, seguridad, 96kHz, GUI, pythonw)
├── iniciar_app.bat                   # Lanzador directo sin consola sobre pythonw.exe
├── XEEL Audio Cleaner.lnk            # Acceso directo local configurado hacia .venv\Scripts\pythonw.exe
├── XEEL_Audio_Cleaner.spec           # Especificación PyInstaller modo --onedir
├── XEEL_Audio_Cleaner_Portable.spec  # Especificación PyInstaller modo --onefile
├── requirements.txt                  # Dependencias estrictamente congeladas
└── XEEL_STATE.md                     # Registro maestro de estado y contratos XEEL V4
```

---

## 5. ESQUEMA DE DATOS Y CONTRATOS VIGENTES (INTACTOS)

### Módulo 1 (`audio_engine.py`)
1. `process_audio(input_path: str) -> dict` (`ProcessResultDTO`):
   ```python
   {
       "success": bool,
       "temp_file_path": str | None,  # Ruta al .mp3 de preescucha en directorio privado de sesión
       "duration_sec": float,
       "error_msg": str | None,       # Mensaje sanitizado en español (Zero-Leak)
   }
   ```
2. `export_clean_audio(temp_file_path: str, destination_path: str) -> dict` (`ExportResultDTO`):
   ```python
   {
       "success": bool,
       "saved_path": str | None,
       "error_msg": str | None,
   }
   ```
3. `cleanup_temp_files() -> bool`

### Módulo 2 (`audio_player.py`)
1. `load_track(file_path: str) -> bool`
2. `play() -> None` | `pause() -> None` | `stop() -> None`
3. `get_status() -> dict` (`PlayerStatusDTO`):
   ```python
   {
       "is_playing": bool,
       "current_pos_sec": float,
   }
   ```

---

## 6. MÓDULOS COMPLETADOS Y BLINDAJES APLICADOS
* **[audio_engine.py](./audio_engine.py):**
  * Aislamiento de archivos temporales por proceso (`xeel_clean_s<PID>_*`) evitando borrado de otras instancias y ataques symlink/TOCTOU en `%TEMP%`.
  * Cotas contra bombas de descompresión (`500 MB`, `4 horas`, `8 canales`, `8–192 kHz`, `260M muestras`) con corte en caliente durante decodificación `.m4a`.
  * Bloqueo de ejecutables/documentos políglotas (`MZ`, `ELF`, `PDF`, `ZIP`, `HTML`), validación binaria de tramas MPEG Sync / `ID3v2` en `.mp3` y bloqueo de pistas de video encubiertas en `.m4a`.
  * Maestro temporal interno `FLOAT WAV` sin pérdida + adaptación polifásica (`resample_poly` / *downmix*) para admitir grabaciones de `96 kHz` y multicanal sin degradación generacional al exportar a `.wav`/`.flac`/`.m4a`/`.ogg`.
  * Exportación transaccional atómica (`os.replace`), soporte de re-guardado sobre el mismo `.mp3` (`samefile`), bloqueo de dispositivos reservados Win32 (`CON`, `NUL`, `AUX`, `PRN`, `COM1..9`, `LPT1..9`) y protección `_NullStdStream` para modo sin consola.
* **[audio_player.py](./audio_player.py):**
  * Validación anti-symlink, `play()` idempotente y verificación real de `get_busy()` en `pause()` para impedir pausas fantasma al finalizar pistas.
* **[ui_app.py](./ui_app.py):**
  * Protección `_NullStdStream` cuando `sys.stdout`/`sys.stderr` son `None` (`pythonw.exe` y `--noconsole`), evitando cierres `AttributeError` en `CustomTkinter` y `tqdm`.
  * Retención segura de handles `os.add_dll_directory` solo bajo `sys.frozen`, descarte limpio de temporales si se cierra la ventana durante `PROCESSING` y transiciones coherentes tras exportar.
* **[build_app.py](./build_app.py):**
  * Eliminación de dependencias huérfanas (`librosa`), reparación de rutas relativas en `.spec`, firmado Authenticode opcional por variable de entorno (`XEEL_SIGN_THUMBPRINT`) y generación automática del acceso directo sobre `pythonw.exe`.

---

## 7. DEPENDENCIAS CONGELADAS ([requirements.txt](./requirements.txt))
* `noisereduce==3.0.3`, `soundfile==0.14.0`, `numpy==2.5.4`, `scipy==1.18.1`, `av==19.0.2`, `tqdm==4.70.1`, `joblib==1.6.0`, `pygame==2.6.1`, `customtkinter==6.0.0`, `darkdetect==0.8.0`, `pyinstaller==6.22.3`.

---

## 8. SIGUIENTE PASO SUGERIDO
* Si deseas distribuir `dist\XEEL_Audio_Cleaner_Portable.exe` a terceros con **Smart App Control** activo en Windows 11, adquirir un certificado de firma de código de una CA pública (ej. *Azure Artifact Signing* de Microsoft) y compilar definiendo `$env:XEEL_SIGN_THUMBPRINT` antes de ejecutar `build_app.py`. Para uso local en este equipo, utilizar directamente `XEEL Audio Cleaner.lnk` o `iniciar_app.bat`.
