"""
Suite Integral de Pruebas Unitarias, Seguridad MAX-TAC, Regresión e Integración GUI — XEEL V4.

Ejecución oficial:
    .\\.venv\\Scripts\\python.exe -m unittest test_suite.py -v
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ["XEEL_SILENT_DIALOGS"] = "1"
os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"

import av  # noqa: E402
import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402

import audio_engine  # noqa: E402
import audio_player  # noqa: E402
import build_app  # noqa: E402
import ui_app  # noqa: E402


def _generate_signal(sr: int = 44100, channels: int = 1, duration: float = 0.8) -> np.ndarray:
    """Genera una señal sintética de voz simulada + ruido blanco estacionario."""
    frames = int(sr * duration)
    t = np.linspace(0.0, duration, frames, endpoint=False, dtype=np.float32)
    rng = np.random.default_rng(12345)
    voice = 0.45 * np.sin(2.0 * np.pi * 320.0 * t)
    noise = 0.06 * rng.normal(0.0, 1.0, size=frames).astype(np.float32)
    mono = np.clip(voice + noise, -0.95, 0.95).astype(np.float32)
    if channels == 1:
        return mono.reshape(-1, 1)
    return np.column_stack([mono * (1.0 - 0.05 * ch) for ch in range(channels)]).astype(np.float32)


def _create_sample_file(dest: Path, sr: int = 44100, channels: int = 1, duration: float = 0.8) -> None:
    """Crea un archivo de audio real en cualquiera de los 5 formatos soportados."""
    data = _generate_signal(sr=sr, channels=channels, duration=duration)
    ext = dest.suffix.lower()
    if ext == ".m4a":
        audio_engine._write_m4a_audio(str(dest), data, sr)
    elif ext == ".mp3":
        sf.write(str(dest), data, sr, format="MP3")
    elif ext == ".wav":
        sf.write(str(dest), data, sr, format="WAV", subtype="PCM_16")
    elif ext == ".flac":
        sf.write(str(dest), data, sr, format="FLAC", subtype="PCM_24")
    elif ext == ".ogg":
        sf.write(str(dest), data, sr, format="OGG", subtype="VORBIS")
    else:
        raise ValueError(f"Extensión no soportada en helper: {ext}")


class TestAudioEngineAndSecurity(unittest.TestCase):
    """Pruebas del motor espectral, matriz 5x5, alta resolución y blindaje de seguridad."""

    def setUp(self) -> None:
        audio_engine._ENGINE_SHUTTING_DOWN = False
        self.work_dir = Path(tempfile.mkdtemp(prefix="xeel_unittest_"))

    def tearDown(self) -> None:
        audio_player.stop()
        audio_engine.cleanup_temp_files()
        shutil.rmtree(self.work_dir, ignore_errors=True)

    def test_01_full_5x5_format_matrix(self) -> None:
        """Verifica las 25 combinaciones de entrada y exportación (.mp3, .m4a, .wav, .flac, .ogg)."""
        formats = (".mp3", ".m4a", ".wav", ".flac", ".ogg")
        inputs: dict[str, Path] = {}
        for ext in formats:
            p = self.work_dir / f"in_sample{ext}"
            _create_sample_file(p, sr=44100, channels=2, duration=0.7)
            inputs[ext] = p

        for in_ext in formats:
            for out_ext in formats:
                with self.subTest(in_ext=in_ext, out_ext=out_ext):
                    res = audio_engine.process_audio(str(inputs[in_ext]))
                    self.assertTrue(res["success"], msg=f"Fallo process {in_ext}: {res}")
                    self.assertIsNotNone(res["temp_file_path"])
                    self.assertAlmostEqual(res["duration_sec"], 0.7, delta=0.12)

                    out_path = self.work_dir / f"out_{in_ext[1:]}_to_{out_ext[1:]}{out_ext}"
                    exp = audio_engine.export_clean_audio(str(res["temp_file_path"]), str(out_path))
                    self.assertTrue(exp["success"], msg=f"Fallo export {in_ext}->{out_ext}: {exp}")
                    self.assertTrue(out_path.exists() and out_path.stat().st_size > 64)

                    is_valid_out, err_out = audio_engine._validate_audio_file(str(out_path))
                    self.assertTrue(is_valid_out, msg=f"Salida inválida {out_ext}: {err_out}")

    def test_02_high_samplerate_96khz_and_multichannel_4ch(self) -> None:
        """Verifica soporte de grabaciones de 96 kHz y de 4 canales sin caídas ni pérdida en WAV."""
        wav_96k = self.work_dir / "studio_96k.wav"
        _create_sample_file(wav_96k, sr=96000, channels=2, duration=0.6)

        res_96k = audio_engine.process_audio(str(wav_96k))
        self.assertTrue(res_96k["success"], msg=res_96k)

        out_wav_96k = self.work_dir / "clean_96k.wav"
        exp_wav = audio_engine.export_clean_audio(str(res_96k["temp_file_path"]), str(out_wav_96k))
        self.assertTrue(exp_wav["success"], msg=exp_wav)
        self.assertEqual(sf.info(str(out_wav_96k)).samplerate, 96000)

        wav_4ch = self.work_dir / "field_4ch_96k.wav"
        _create_sample_file(wav_4ch, sr=96000, channels=4, duration=0.6)
        res_4ch = audio_engine.process_audio(str(wav_4ch))
        self.assertTrue(res_4ch["success"], msg=res_4ch)

        out_m4a = self.work_dir / "downmix_clean.m4a"
        exp_m4a = audio_engine.export_clean_audio(str(res_4ch["temp_file_path"]), str(out_m4a))
        self.assertTrue(exp_m4a["success"], msg=exp_m4a)

    def test_03_rejects_polyglots_and_spoofed_containers(self) -> None:
        """Bloquea ejecutables MZ/PDF/ZIP políglotas con cola MP3 y formatos renombrados."""
        valid_mp3 = self.work_dir / "legit.mp3"
        _create_sample_file(valid_mp3, sr=44100, channels=1, duration=0.5)
        mp3_bytes = valid_mp3.read_bytes()

        for name, prefix in (
            ("pe_exec.mp3", b"MZ\x90\x00\x03\x00\x00\x00FAKE_EXE_HEADER"),
            ("doc_pdf.mp3", b"%PDF-1.7\n1 0 obj\n"),
            ("zip_pkg.mp3", b"PK\x03\x04\x14\x00\x00\x00"),
            ("xss_html.mp3", b"<script>alert(1)</script>"),
        ):
            poly = self.work_dir / name
            poly.write_bytes(prefix + mp3_bytes)
            res = audio_engine.process_audio(str(poly))
            self.assertFalse(res["success"], msg=f"Políglota {name} no fue bloqueado")
            self.assertNotIn("Temp", res["error_msg"] or "")

        valid_wav = self.work_dir / "legit.wav"
        _create_sample_file(valid_wav, sr=44100, channels=1, duration=0.5)
        fake_mp3 = self.work_dir / "spoofed.mp3"
        fake_m4a = self.work_dir / "spoofed.m4a"
        shutil.copy2(valid_wav, fake_mp3)
        shutil.copy2(valid_wav, fake_m4a)

        self.assertFalse(audio_engine.process_audio(str(fake_mp3))["success"])
        self.assertFalse(audio_engine.process_audio(str(fake_m4a))["success"])

    def test_04_rejects_video_stream_inside_m4a(self) -> None:
        """Rechaza contenedores MP4 con video real (incluso mjpeg multipic) renombrados a .m4a."""
        fake_video_m4a = self.work_dir / "video_disguised.m4a"
        with av.open(str(fake_video_m4a), mode="w", format="mp4") as container:
            vstream = container.add_stream("mjpeg", rate=15)
            vstream.width = 64
            vstream.height = 64
            vstream.pix_fmt = "yuvj420p"
            astream = container.add_stream("aac", rate=44100, layout="mono")

            for _ in range(3):
                vframe = av.VideoFrame(64, 64, "yuvj420p")
                for pkt in vstream.encode(vframe):
                    container.mux(pkt)
            for pkt in vstream.encode(None):
                container.mux(pkt)

            aframe = av.AudioFrame.from_ndarray(np.zeros((1, 1024), dtype=np.float32), format="fltp", layout="mono")
            aframe.sample_rate = 44100
            for pkt in astream.encode(aframe):
                container.mux(pkt)
            for pkt in astream.encode(None):
                container.mux(pkt)

        res = audio_engine.process_audio(str(fake_video_m4a))
        self.assertFalse(res["success"])
        self.assertIn("video", (res["error_msg"] or "").lower())

    def test_05_windows_reserved_names_symlinks_and_temp_isolation(self) -> None:
        """Verifica bloqueo de nombres reservados Win32, symlinks y aislamiento de temporales."""
        wav_in = self.work_dir / "voice.wav"
        _create_sample_file(wav_in)

        fd_foreign, foreign_tmp_str = tempfile.mkstemp(prefix="xeel_clean_foreign_", suffix=".tmp")
        with os.fdopen(fd_foreign, "w", encoding="utf-8") as fh:
            fh.write("NO_BORRAR")
        foreign_tmp = Path(foreign_tmp_str)
        try:
            res = audio_engine.process_audio(str(wav_in))
            self.assertTrue(res["success"])
            temp_mp3 = str(res["temp_file_path"])

            for reserved in ("CON.mp3", "NUL.wav", "AUX.flac", "COM1.ogg", "LPT1.m4a", "CON:ads.mp3"):
                exp_bad = audio_engine.export_clean_audio(temp_mp3, str(self.work_dir / reserved))
                self.assertFalse(exp_bad["success"], msg=f"No bloqueó {reserved}")

            with mock.patch.object(Path, "is_symlink", return_value=True):
                self.assertFalse(audio_engine.process_audio(str(wav_in))["success"])
                self.assertFalse(
                    audio_engine.export_clean_audio(temp_mp3, str(self.work_dir / "out.mp3"))["success"]
                )

            audio_engine.cleanup_temp_files()
            self.assertTrue(foreign_tmp.exists(), "cleanup_temp_files borró un archivo ajeno en %TEMP%!")
        finally:
            if foreign_tmp.exists():
                foreign_tmp.unlink()

    def test_06_atomic_export_preserves_existing_file_on_failure(self) -> None:
        """Si falla la codificación durante la exportación, el archivo destino previo queda intacto."""
        wav_in = self.work_dir / "voice.wav"
        _create_sample_file(wav_in)
        res = audio_engine.process_audio(str(wav_in))
        self.assertTrue(res["success"])

        existing_dest = self.work_dir / "important_existing.wav"
        original_bytes = b"CONTENIDO_ORIGINAL_PROTEGIDO_12345"
        existing_dest.write_bytes(original_bytes)

        with mock.patch.object(sf, "write", side_effect=OSError("Disco lleno simulado")):
            exp = audio_engine.export_clean_audio(str(res["temp_file_path"]), str(existing_dest))
            self.assertFalse(exp["success"])

        self.assertEqual(existing_dest.read_bytes(), original_bytes)

    def test_10_max_tac_hardening_regressions(self) -> None:
        """Verifica controles MAX-TAC: UNC, ADS, BiDi, Junctions, coprime resample, SHA-256 y TSA HTTPS."""
        # 1. Bloqueo de rutas UNC, flujos NTFS ADS y controles BiDi (RLO U+202E)
        self.assertFalse(audio_engine.process_audio(r"\\192.0.2.10\share\audio.mp3")["success"])
        self.assertFalse(audio_engine.process_audio(str(self.work_dir / "doc.txt:oculto.mp3"))["success"])
        self.assertFalse(audio_engine.process_audio(str(self.work_dir / "voz_\u202e3pm.exe.mp3"))["success"])

        # 2. Bloqueo de NTFS Junction simulada (FILE_ATTRIBUTE_REPARSE_POINT = 0x400 cuando is_symlink=False)
        wav_coprime = self.work_dir / "coprime_44101.wav"
        _create_sample_file(wav_coprime, sr=44101, channels=1, duration=0.5)
        fake_stat = mock.MagicMock(st_reparse_tag=0xA0000003, st_file_attributes=0x410)
        with mock.patch("audio_engine.os.lstat", return_value=fake_stat):
            self.assertFalse(audio_engine.process_audio(str(wav_coprime))["success"])

        # 3. Frecuencia coprima 44101 Hz procesada vía Fraction.limit_denominator (sin explosión FFT)
        res_cp = audio_engine.process_audio(str(wav_coprime))
        self.assertTrue(res_cp["success"], msg=res_cp)

        # 4. Detección de adulteración SHA-256 en el archivo temporal antes de exportar
        temp_mp3_path = Path(str(res_cp["temp_file_path"]))
        temp_mp3_path.write_bytes(temp_mp3_path.read_bytes() + b"\x00TAMPER")
        exp_tampered = audio_engine.export_clean_audio(str(temp_mp3_path), str(self.work_dir / "tampered_out.wav"))
        self.assertFalse(exp_tampered["success"])
        self.assertIn("modificado", (exp_tampered["error_msg"] or "").lower())

        # 5. Validación estricta HTTPS y anti-inyección en XEEL_SIGN_TIMESTAMP_URL
        self.assertEqual(
            build_app.validate_timestamp_https_url("https://timestamp.digicert.com"),
            "https://timestamp.digicert.com",
        )
        for bad_url in (
            "http://timestamp.digicert.com",
            "-f malicious.pfx",
            "/ac extra",
            "https://127.0.0.1/tsa",
            "https://evil.example.com/tsa",
        ):
            with self.assertRaises(ValueError):
                build_app.validate_timestamp_https_url(bad_url)

        # 6. Acceso directo .lnk parametrizado con comillas simples en el nombre (anti-CMDi PowerShell)
        tricky_dir = self.work_dir / "O'Connor_Audio"
        tricky_dir.mkdir()
        tricky_lnk = tricky_dir / "SOUND'OFF.lnk"
        created_lnk = build_app.update_local_pythonw_shortcut(custom_dest=tricky_lnk)
        if created_lnk is not None:
            self.assertTrue(created_lnk.exists())

        # 7. Sanitización de texto UI ante controles BiDi
        sanitized = ui_app._sanitize_ui_text("demo\u202e_spoof\nfile.mp3")
        self.assertNotIn("\u202e", sanitized)
        self.assertNotIn("\n", sanitized)


class TestAudioPlayerAndUIIntegration(unittest.TestCase):
    """Pruebas de integración entre audio_engine, audio_player y NoiseSuppressorApp (GUI)."""

    def setUp(self) -> None:
        audio_engine._ENGINE_SHUTTING_DOWN = False
        self.work_dir = Path(tempfile.mkdtemp(prefix="xeel_ui_test_"))

    def tearDown(self) -> None:
        audio_player.stop()
        audio_engine.cleanup_temp_files()
        shutil.rmtree(self.work_dir, ignore_errors=True)

    def test_07_player_lifecycle_and_descriptor_release(self) -> None:
        """Verifica carga, play idempotente, pausa, reanudación, stop y borrado en Windows."""
        mp3_file = self.work_dir / "track.mp3"
        _create_sample_file(mp3_file, sr=44100, channels=2, duration=1.0)

        self.assertTrue(audio_player.load_track(str(mp3_file)))
        audio_player.play()
        audio_player.play()
        time.sleep(0.15)
        audio_player.pause()
        status_paused = audio_player.get_status()
        self.assertFalse(status_paused["is_playing"])

        audio_player.play()
        audio_player.stop()
        status_stopped = audio_player.get_status()
        self.assertFalse(status_stopped["is_playing"])
        self.assertEqual(status_stopped["current_pos_sec"], 0.0)

        mp3_file.unlink()
        self.assertFalse(mp3_file.exists())

    def test_08_gui_end_to_end_workflow_and_reexport_mp3(self) -> None:
        """Prueba completa E2E de la ventana CustomTkinter en hilo principal + worker secundario."""
        in_m4a = self.work_dir / "iphone_memo.m4a"
        _create_sample_file(in_m4a, sr=48000, channels=1, duration=0.8)

        app = ui_app.NoiseSuppressorApp()
        try:
            self.assertEqual(app.current_state, "IDLE")
            app.select_file_from_path(str(in_m4a))
            self.assertEqual(app.current_state, "FILE_SELECTED")

            app._on_clean_audio()
            self.assertEqual(app.current_state, "PROCESSING")

            deadline = time.monotonic() + 15.0
            while app.current_state == "PROCESSING" and time.monotonic() < deadline:
                app.update()
                time.sleep(0.05)

            self.assertEqual(app.current_state, "READY")
            self.assertIsNotNone(app.temp_file_path)

            app._on_play()
            app._on_pause()
            app._on_stop()

            saved_mp3 = self.work_dir / "memo_limpio.mp3"
            exp1 = app.export_to_path(str(saved_mp3))
            self.assertTrue(exp1["success"], msg=exp1)
            self.assertEqual(app.current_state, "READY")

            exp2 = app.export_to_path(str(saved_mp3))
            self.assertTrue(exp2["success"], msg=exp2)

            saved_wav = self.work_dir / "memo_limpio.wav"
            exp3 = app.export_to_path(str(saved_wav))
            self.assertTrue(exp3["success"], msg=exp3)
            self.assertEqual(app.current_state, "FILE_SELECTED")
            self.assertTrue(saved_wav.exists() and saved_wav.stat().st_size > 100)
        finally:
            if not app._is_closing:
                app._on_close()

    def test_09_chunked_long_audio_and_pythonw_noconsole_execution(self) -> None:
        """Verifica audios >600k muestras y ejecución real bajo pythonw.exe -E -s sin consola."""
        long_wav = self.work_dir / "long_15s.wav"
        _create_sample_file(long_wav, sr=44100, channels=1, duration=15.0)

        res = audio_engine.process_audio(str(long_wav))
        self.assertTrue(res["success"], msg=res)
        self.assertAlmostEqual(res["duration_sec"], 15.0, delta=0.1)

        pythonw = Path(sys.executable).with_name("pythonw.exe")
        if pythonw.exists():
            smoke_script = self.work_dir / "run_noconsole_smoke.py"
            project_dir = str(Path(__file__).resolve().parent)
            smoke_script.write_text(
                "import sys\n"
                f"sys.path.insert(0, {project_dir!r})\n"
                "import ui_app\n"
                "app = ui_app.NoiseSuppressorApp()\n"
                "app.after(250, app._on_close)\n"
                "app.mainloop()\n",
                encoding="utf-8",
            )
            proc = subprocess.run([str(pythonw), "-E", "-s", str(smoke_script)], timeout=20, check=False)
            self.assertEqual(proc.returncode, 0, "Fallo al ejecutar la GUI bajo pythonw.exe -E -s sin consola")


if __name__ == "__main__":
    unittest.main(verbosity=2)
