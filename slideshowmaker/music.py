"""Music playlist management and a lightweight BPM estimator."""

import subprocess
import threading
from tkinter import filedialog
from pathlib import Path

from .constants import AUDIO_EXTS, SUBPROCESS_FLAGS
from .ffmpeg_utils import cached_audio_duration


class MusicMixin:
    """Manages the music playlist and caches an estimated BPM for beat-sync.
    Expects the host to provide self.music_files, self._music_listbox,
    self._music_count_lbl, self.cached_bpm, and self._update_estimate."""

    def _add_music(self) -> None:
        audio_ext = " ".join(f"*{e}" for e in sorted(AUDIO_EXTS))
        paths = filedialog.askopenfilenames(
            title="Select Music Files",
            filetypes=[("Audio files", audio_ext), ("All files", "*.*")],
        )
        added = 0
        for p in paths:
            if p not in self.music_files:
                self.music_files.append(p)
                added += 1
        if added:
            self._refresh_music_list()

    def _remove_music(self) -> None:
        for i in reversed(self._music_listbox.curselection()):
            del self.music_files[i]
        self._refresh_music_list()

    def _move_music_up(self) -> None:
        sel = list(self._music_listbox.curselection())
        if not sel or sel[0] == 0:
            return
        for i in sel:
            self.music_files[i - 1], self.music_files[i] = (
                self.music_files[i], self.music_files[i - 1])
        self._refresh_music_list()
        for i in sel:
            self._music_listbox.selection_set(i - 1)

    def _move_music_down(self) -> None:
        sel = list(self._music_listbox.curselection())
        if not sel or sel[-1] >= len(self.music_files) - 1:
            return
        for i in reversed(sel):
            self.music_files[i], self.music_files[i + 1] = (
                self.music_files[i + 1], self.music_files[i])
        self._refresh_music_list()
        for i in sel:
            self._music_listbox.selection_set(i + 1)

    def _refresh_music_list(self) -> None:
        self._music_listbox.delete(0, "end")
        for path in self.music_files:
            self._music_listbox.insert("end", f"  ♪  {Path(path).name}")
        self._refresh_music_count_label()
        self._update_cached_bpm_async()

    def _refresh_music_count_label(self) -> None:
        """Show the song count and the playlist's total running time. Uses the
        accurate duration once it's cached, otherwise the fast container estimate
        (so the time appears immediately and refines as durations warm)."""
        n = len(self.music_files)
        if not n:
            self._music_count_lbl.config(text="No songs added")
            return
        songs = f"{n} song{'s' if n != 1 else ''}"
        total = self._music_total()
        if total > 0:
            m, s = divmod(int(round(total)), 60)
            self._music_count_lbl.config(text=f"{songs}  ·  {m}:{s:02d} total")
        else:
            self._music_count_lbl.config(text=songs)

    def _estimate_bpm(self, audio_path: str) -> float:
        try:
            cmd = [
                "ffmpeg", "-y",
                "-ss", "20", "-t", "30",
                "-i", audio_path,
                "-ac", "1", "-ar", "8000",
                "-f", "s16le", "-",
            ]
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    creationflags=SUBPROCESS_FLAGS)
            try:
                stdout, _ = proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                stdout, _ = proc.communicate()

            if proc.returncode != 0 or not stdout:
                return 120.0

            import struct
            data = stdout
            samples = [struct.unpack("<h", data[i:i+2])[0] for i in range(0, len(data), 2)]

            if not samples:
                return 120.0

            window_size = 400
            envelope = []
            for i in range(0, len(samples), window_size):
                chunk = samples[i:i+window_size]
                if not chunk:
                    break
                energy = sum(abs(x) for x in chunk) / len(chunk)
                envelope.append(energy)

            n = len(envelope)
            if n < 10:
                return 120.0

            min_lag = 6   # ~200 BPM
            max_lag = 24  # ~50 BPM

            best_lag = 12
            max_corr = -1.0

            mean_env = sum(envelope) / n
            centered = [x - mean_env for x in envelope]

            for lag in range(min_lag, max_lag + 1):
                corr = 0.0
                count = 0
                for i in range(n - lag):
                    corr += centered[i] * centered[i + lag]
                    count += 1
                if count > 0:
                    corr /= count
                if corr > max_corr:
                    max_corr = corr
                    best_lag = lag

            beat_duration = best_lag * 0.05
            bpm = 60.0 / beat_duration

            while bpm < 80:
                bpm *= 2
            while bpm > 160:
                bpm /= 2

            return bpm
        except Exception:
            return 120.0

    def _update_cached_bpm_async(self) -> None:
        if not self.music_files:
            self.cached_bpm = 120.0
            self.after(0, self._update_estimate)
            return

        def _run():
            # Warm the accurate (sample-counted) durations so the fit-to-music
            # estimate reflects the true song length instead of a VBR estimate.
            # Refresh the estimate once after each so it updates progressively.
            for m in list(self.music_files):
                try:
                    cached_audio_duration(m)
                except Exception:
                    pass
                self.after(0, self._update_estimate)
                self.after(0, self._refresh_music_count_label)
            try:
                bpm = self._estimate_bpm(self.music_files[0])
                self.cached_bpm = bpm
            except Exception:
                self.cached_bpm = 120.0
            self.after(0, self._update_estimate)

        threading.Thread(target=_run, daemon=True).start()
