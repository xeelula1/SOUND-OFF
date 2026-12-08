# SOUND-OFF

<p align="center">
  <img src="./assets/preview.svg" width="420" alt="SOUND-OFF Thumbnail" />
</p>

**App de supresión de sonido y futuro eliminador de fondo de videos y fotos.**

Aplicación de escritorio **100 % local en Windows** para limpieza espectral de grabaciones de voz y reproducción integrada multiformato (`.mp3`, `.m4a`, `.wav`, `.flac`, `.ogg`), construida bajo arquitectura modular **XEEL V4** con cero envío de datos a la nube.

---

## Características Principales

* **Soporte Multiformato Nativo (5×5):** Importa y exporta entre `.mp3`, `.m4a` (grabaciones de iPhone AAC/ALAC vía `PyAV` embebido sin requerir instalar FFmpeg externo), `.wav`, `.flac` y `.ogg`.
* **Alta Fidelidad y Multicanal:** Conserva un maestro temporal interno sin pérdida (`FLOAT WAV`) y adapta automáticamente grabaciones de alta resolución (`96 kHz` / `192 kHz`) y multicanal sin degradación generacional.
* **Preescucha Asíncrona Integrada:** Controles `Play`, `Pausa` y `Stop` con reloj en tiempo real (`pygame.mixer` / `SDL2`) y liberación garantizada de descriptores de archivo en Windows.
* **Seguridad Endurecida (Zero-Leak):**
  * Validación estricta de cabeceras mágicas y tramas MPEG/MP4 (bloqueo de ejecutables políglotas `MZ`, `PDF`, `ZIP` y contenedores de video encubiertos).
  * Protección contra bombas de descompresión de audio (*OOM DoS*) y enlaces simbólicos (*symlinks*).
  * Aislamiento de archivos temporales por sesión (`%TEMP%\xeel_clean_s<PID>_*`) y exportación transaccional atómica (`os.replace`).

---

## Instalación Rápida (Windows)

```powershell
# 1. Crear y activar entorno virtual Python 3.12+
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Instalar dependencias verificadas por hash SHA-256 (o requirements.txt)
pip install --require-hashes --only-binary :all: -r requirements.lock

# 3. Generar icono .ico y acceso directo local sin consola
.\.venv\Scripts\python.exe -c "import build_app; build_app.ensure_app_icon_ico(); build_app.update_local_pythonw_shortcut()"
```

## Uso y Pruebas

* **Iniciar aplicación (sin consola):** doble clic en `iniciar_app.bat` o `XEEL Audio Cleaner.lnk`, o ejecutar:
  ```powershell
  .\.venv\Scripts\pythonw.exe ui_app.py
  ```
* **Ejecutar suite completa de pruebas (matriz 5×5, seguridad, 96 kHz y GUI):**
  ```powershell
  .\.venv\Scripts\python.exe -m unittest test_suite.py -v
  ```

---

## Estructura Modular

* `audio_engine.py` — Motor de validación antifraude, supresión de ruido estacionario por bloques y exportación atómica.
* `audio_player.py` — Controlador de reproducción asíncrona en segundo plano.
* `ui_app.py` — Interfaz gráfica en modo oscuro (`CustomTkinter`) con icono personalizado y máquina de estados estricta.
* `build_app.py` — Automatización de icono `.ico`, accesos directos `.lnk` y empaquetado `PyInstaller` con soporte opcional de firma Authenticode (`XEEL_SIGN_THUMBPRINT`).
* `test_suite.py` — Suite automatizada de pruebas unitarias, seguridad e integración E2E.
