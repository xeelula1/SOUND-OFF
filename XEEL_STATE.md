# XEEL_STATE.md — Estado Consolidado del Proyecto (Protocolo XEEL V4 + Blindaje MAX-TAC)

## 1. ESTADO GENERAL
* **Proyecto:** **SOUND-OFF** — Aplicación Local de Supresión de Ruido de Voz y Reproductor de Audio Multiformato (`.mp3`, `.m4a`, `.wav`, `.flac`, `.ogg`).
* **Versión de Arquitectura:** `XEEL V4 (MAX-TAC Hardened)` (Auditado por 8 subagentes especializados, parcheado y verificado E2E).
* **Estado Actual:** **100% OPERATIVO, ENDURECIDO Y VERIFICADO (10/10 suites automatizadas + escáner determinista MAX-TAC `0` hallazgos + GUI `pythonw.exe -E -s`).**
* **Persistencia:** Cero persistencia de usuario; temporales aislados por PID (`xeel_clean_s<PID>_*`) con endurecimiento de permisos DACL, verificación de integridad criptográfica `SHA-256` (`hmac.compare_digest`) y cierre cooperativo `shutdown_engine()`.

---

## 2. COMANDOS OFICIALES
* **Ejecución normal sin consola (compatible con Windows 11 Smart App Control):**
  * Doble clic en `XEEL Audio Cleaner.lnk` o en `iniciar_app.bat`.
  * Por línea de comandos aislada: `.\.venv\Scripts\pythonw.exe -E -s ui_app.py`
* **Instalación reproducible verificada por hashes SHA-256:**
  * `pip install --require-hashes --only-binary :all: -r requirements.lock`
* **Ejecución de la suite completa de pruebas (10 bloques, incluyendo regresiones MAX-TAC):**
  * `.\.venv\Scripts\python.exe -m unittest test_suite.py -v`
* **Auditoría determinista MAX-TAC:**
  * `uv run --no-project python "$HOME/.gemini/config/plugins/max-tac/scripts/security/run_all_scans.py" "."`
* **Compilación reproducible de ejecutables `.exe` desde especificaciones inmutables:**
  * `.\.venv\Scripts\python.exe build_app.py`
  * *(Opcional para firmado Authenticode HTTPS)*: definir `$env:XEEL_SIGN_THUMBPRINT="<SHA256_64_O_SHA1_40_HEX>"` (y `$env:XEEL_REQUIRE_SIGNATURE="1"` en pipelines de release).

---

## 3. STACK TECNOLÓGICO
* **Lenguaje y Entorno:** `Python 3.12.15` (`.venv` local).
* **Procesamiento Espectral DSP:** `noisereduce==3.0.3`, `scipy==1.18.1`, `numpy==2.5.4`.
* **Decodificación / Codificación Multiformato:** `soundfile==0.14.0` y `av==19.0.2` (`PyAV` / FFmpeg embebido).
* **Reproducción Asíncrona:** `pygame==2.6.1` (`SDL2_mixer`).
* **Interfaz Gráfica e Iconografía:** `customtkinter==6.0.0`, `darkdetect==0.8.0`, `pillow==13.0.0`.
* **Empaquetado:** `pyinstaller==6.22.3`.

---

## 4. ÁRBOL DE ARCHIVOS
```text
supresor de sonido/
├── .gitignore                        # Exclusiones Zero-Leak (.env, .pem, .pfx, .lnk, .exe, temporales)
├── README.md                         # Documentación oficial y miniatura del repositorio
├── XEEL_STATE.md                     # Registro maestro de estado y contratos XEEL V4
├── requirements.txt                  # Dependencias directas estrictamente congeladas (12 paquetes)
├── requirements.lock                 # Lockfile completo con hashes SHA-256 de 32 paquetes directos y transitivos
├── iniciar_app.bat                   # Lanzador aislado sin consola (/D "%~dp0" pythonw.exe -E -s)
├── audio_engine.py                   # Módulo 1: Validación anti-junction/UNC/ADS/políglotas, DSP y exportación SHA-256
├── audio_player.py                   # Módulo 2: Reproductor asíncrono SDL2 y liberación de descriptores
├── ui_app.py                         # Módulo 3: Interfaz CustomTkinter endurecida (SetDllDirectoryW + filtro BiDi)
├── build_app.py                      # Módulo 4: Build reproducible desde .spec, firma HTTPS y .lnk parametrizado
├── test_suite.py                     # Suite automatizada (10 bloques: matriz 5x5, MAX-TAC, 96kHz, GUI, pythonw)
├── XEEL_Audio_Cleaner.spec           # Especificación inmutable PyInstaller modo --onedir
├── XEEL_Audio_Cleaner_Portable.spec  # Especificación inmutable PyInstaller modo --onefile
└── assets/
    ├── app_icon.ico                  # Icono multirresolución (16px–256px) de ventana y accesos directos
    └── preview.svg                   # Miniatura compatible con GitHub Markdown/MCP
```

---

## 5. ESQUEMA DE DATOS Y CONTRATOS VIGENTES (INTACTOS)

### Módulo 1 (`audio_engine.py`)
1. `process_audio(input_path: str) -> dict` (`ProcessResultDTO`):
   ```python
   {
       "success": bool,
       "temp_file_path": str | None,
       "duration_sec": float,
       "error_msg": str | None,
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
3. `cleanup_temp_files() -> bool` | `shutdown_engine() -> bool`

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

## 6. MÓDULOS COMPLETADOS Y BLINDAJES MAX-TAC
* **[audio_engine.py](./audio_engine.py):**
  * Bloqueo unificado de *NTFS Directory Junctions* (`FILE_ATTRIBUTE_REPARSE_POINT`), enlaces simbólicos en ancestros, rutas UNC (`\\`), flujos alternativos NTFS (`:`) y controles Unicode BiDi (`RLO`).
  * Remuestreo polifásico racional `Fraction.limit_denominator(1000)` inmune a bombas FFT OOM de longitud prima y decodificación por bloques `_read_libsndfile_bounded` contra cabeceras Xing/Ogg falsas.
  * Verificación de disposición `attached_pic` en carátulas `.m4a`, cota de `16 MB` en etiquetas `ID3v2`, verificación `SHA-256` (`hmac.compare_digest`) de artefactos temporales, DACLs endurecidas en `%TEMP%` y cierre cooperativo `shutdown_engine()`.
* **[audio_player.py](./audio_player.py):**
  * Validación anti-reparse/UNC/ADS, `play()` idempotente y verificación real `get_busy()` en `pause()`.
* **[ui_app.py](./ui_app.py):**
  * Endurecimiento `SetDllDirectoryW("")` al inicio, `_NullStdStream` para modo sin consola, sanitizador Unicode `_sanitize_ui_text` contra spoofing visual BiDi e icono personalizado en ventana y barra de tareas.
* **[build_app.py](./build_app.py) y `.spec`:**
  * Parametrización 100 % por variables de entorno en PowerShell (`$env:XEEL_SC_*`), TSA Authenticode sobre `https://` con validación estricta, soporte de huellas SHA-256/SHA-1, `disable_windowed_traceback=True`, `uac_admin=False` y compilación reproducible desde `.spec` inmutables.

---

## 7. DEPENDENCIAS CONGELADAS ([requirements.txt](./requirements.txt) y [requirements.lock](./requirements.lock))
* Directas fijadas en `requirements.txt` (`12` paquetes incluyendo `pillow==13.0.0`) y `32` paquetes totales bloqueados con hashes SHA-256 en `requirements.lock`.

---

## 8. SIGUIENTE PASO SUGERIDO
* Evolucionar los futuros módulos planeados en `SOUND-OFF` (eliminación local de fondo en imágenes y video) siguiendo la misma arquitectura aislada por módulos y cobertura en `test_suite.py`.
