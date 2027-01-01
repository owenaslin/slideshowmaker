"""The ffmpeg render pipeline: clip encoding, transitions, audio mixing.

Coupled to the Tk app via self.after / self._set_status / self._set_busy /
self._prog_var / self._rendering, matching the rest of the GUI's threading model.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import concurrent.futures
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from .color import AS_BT709, HDR_TRANSFERS, TO_BT709, write_hdr_lut
from .constants import RES_VALUES, IMAGE_EXTS, HEIC_EXTS, HEIC_GRID, SUBPROCESS_FLAGS
from .ffmpeg_utils import (
    cached_duration,
    cached_has_audio,
    cached_video_color,
    cached_audio_duration,
    peek_audio_duration,
    detect_video_encoder,
    encoder_video_args,
    encoder_sessions,
)

# Intermediate clips carry PCM audio (not AAC) so the concat demuxer can join
# them sample-accurately. AAC bakes ~20-50 ms of encoder priming/delay into the
# start of every segment; a stream-copy concat keeps that padding, so across
# many clips it accumulates into audible A/V drift — video sound lagging its
# picture, music creeping off the timeline. PCM has no priming, and pinning a
# fixed 44.1 kHz stereo layout keeps every segment's audio parameters identical,
# which the concat demuxer requires to join without re-encoding. Audio is
# encoded to AAC exactly once, at the final mux. The container is MKV because
# mp4 cannot hold pcm_s16le cleanly.
_INTERMEDIATE_AUDIO = ["-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2"]

# The joined pieces leave tiny timestamp gaps in the assembled audio; this fills
# them with silence. Filters that count samples would otherwise let the gaps add
# up and end the mix early, and -shortest would then cut the video to match.
_FILL_AUDIO_GAPS = "aresample=async=1:first_pts=0"


def _concat_entry(path: str, dur: float | None = None) -> str:
    """One file for the concat demuxer's list. Give `dur` to start the next file
    exactly that much later, instead of after this one's longest stream."""
    entry = "file '{}'\n".format(path.replace("\\", "/"))
    return entry if dur is None else f"{entry}duration {dur:.6f}\n"


# ---------------------------------------------------------------------------
# Still photos. Decoding and scaling a 12-48 MP photo costs far more than
# encoding a motionless 1080p frame, so a photo must go through the decoder and
# the scale/blur/caption filters exactly ONCE and then be repeated at output
# size. (`-loop 1 -i photo` does the opposite: it re-reads, re-decodes and
# re-filters the full-size file for every output frame.)
# ---------------------------------------------------------------------------

# Decode video clips on the GPU. Direct3D 11 covers Intel, NVIDIA and AMD on
# Windows; a codec the GPU doesn't support falls back to software inside ffmpeg.
# -max_error_rate 0 turns any decode error into a failed run, so a driver glitch
# is retried in software (see _run_encode) rather than leaving damaged frames.
HW_DECODE_ARGS = (["-hwaccel", "d3d11va", "-max_error_rate", "0"]
                  if sys.platform == "win32" else [])


def _frame_count(dur: float, fps: float) -> int:
    """Whole frames that fit in `dur` (at least one). Rounds down so the video
    never outlasts the piece's audio: the concat demuxer advances by the longer
    stream, so rounding up would stretch the timeline a little at every join."""
    return max(1, int(dur * fps + 1e-6))


def _hold_filter(dur: float, fps) -> str:
    """Filter chain that repeats a single frame for `dur` seconds."""
    return (f"loop=loop={_frame_count(dur, float(fps)) - 1}:size=1:start=0,"
            f"settb=1/{fps},setpts=N,fps={fps}")


def _silence_input(dur: float) -> list[str]:
    return ["-f", "lavfi", "-t", f"{dur:.3f}",
            "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]


def _photo_cmd(path: str, vf: str, fps, body_dur: float, enc: list[str],
               threads: int, body_out: str, still_out: str | None) -> list[str]:
    """Encode a photo's `body_dur` seconds of screen time to `body_out`.

    `still_out`, when given, also receives the finished frame losslessly, for
    the transition pieces on either side to use as their source."""
    # trim keeps only the first frame of an animated GIF/WEBP.
    graph = f"[0:v:0]trim=end_frame=1,{vf}"
    still_args: list[str] = []
    if still_out:
        graph += ",split[still][s];[s]"
        still_args = ["-map", "[still]", "-c:v", "ffv1", still_out]
    else:
        graph += ","
    graph += f"{_hold_filter(body_dur, fps)}[v]"
    return [
        "ffmpeg", "-y", "-i", path, *_silence_input(body_dur),
        "-filter_complex", graph,
        *still_args,
        "-map", "[v]", "-map", "1:a:0",
        *enc, *_INTERMEDIATE_AUDIO,
        "-threads", str(threads), body_out,
    ]


def _heic_still_cmd(path: str, vf: str, source: str, still_out: str) -> list[str]:
    """Write a HEIC photo's finished frame losslessly to `still_out`.

    A separate step from _photo_cmd because holding a frame in the same graph
    that assembles a tile grid drops most of the repeats (seen in ffmpeg 9)."""
    return ["ffmpeg", "-y", "-i", path,
            "-filter_complex", f"[{source}]trim=end_frame=1,{vf}[v]",
            "-map", "[v]", "-c:v", "ffv1", still_out]


def _video_cmd(path: str, vf: str, fps, dur: float, t_dur: float,
               has_audio: bool, enc: list[str], threads: int,
               body_out: str | None, head_out: str | None,
               tail_out: str | None) -> list[str]:
    """Split a video clip into its body and the `t_dur` of overlap at either end,
    decoding it once.

    The body is encoded at its exact length with normal keyframes and goes into
    the final file untouched. The head and tail are only blended into transition
    pieces, so they are stored near-losslessly with a fast preset. A piece whose
    path is None is left out (no neighbour on that side, or no body left)."""
    rate  = float(fps)
    n_t   = _frame_count(t_dur, rate)
    start = t_dur if head_out else 0.0
    end   = dur - t_dur if tail_out else dur
    tail0 = max(0, _frame_count(dur, rate) - n_t)
    body0 = n_t if head_out else 0
    fast  = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "12"]
    pieces = [p for p in (                # (label, out, first frame, frames, from, to, codec)
        ("h", head_out, 0, n_t, 0.0, t_dur, fast),
        ("b", body_out, body0, _frame_count(end - start, rate), start, end, enc),
        ("t", tail_out, tail0, n_t, dur - t_dur, dur, fast),
    ) if p[1]]
    k = len(pieces)

    # Drop surplus frames (phones record 60 fps) before paying to scale them.
    # tpad/apad keep every piece full length if one stream ends early.
    last = max(first + count for _, _, first, count, *_ in pieces)
    chains = [
        f"[0:v:0]fps={fps}:start_time=0,{vf},tpad=stop_mode=clone:stop=-1,"
        f"trim=end_frame={last},split={k}" + "".join(f"[v{p[0]}0]" for p in pieces),
        f"[{'0:a:0' if has_audio else '1:a:0'}]aresample=44100:async=1:first_pts=0,"
        f"aformat=sample_fmts=s16:channel_layouts=stereo,apad,atrim=end={dur:.3f},"
        f"asplit={k}" + "".join(f"[a{p[0]}0]" for p in pieces),
    ]
    outputs: list[str] = []
    for label, out, first, count, t0, t1, codec in pieces:
        chains.append(f"[v{label}0]trim=start_frame={first}:end_frame={first + count},"
                      f"setpts=PTS-STARTPTS[v{label}]")
        chains.append(f"[a{label}0]atrim=start={t0:.3f}:end={t1:.3f},"
                      f"asetpts=PTS-STARTPTS[a{label}]")
        outputs += ["-map", f"[v{label}]", "-map", f"[a{label}]",
                    *codec, *_INTERMEDIATE_AUDIO, "-threads", str(threads), out]
    return [
        "ffmpeg", "-y", "-i", path,
        *([] if has_audio else _silence_input(dur)),
        "-filter_complex", ";".join(chains), *outputs,
    ]


def _transition_cmd(a: str, a_is_still: bool, b: str, b_is_still: bool,
                    trans_name: str, t_dur: float, fps, enc: list[str],
                    threads: int, out: str) -> list[str]:
    """Blend `a` (end of one slide) into `b` (start of the next) over `t_dur`.

    Each side is either a photo's saved still, held for t_dur over silence, or
    the t_dur-long head/tail piece of a video clip with its own audio."""
    inputs: list[str] = []
    chains: list[str] = []
    audio:  list[str] = []
    count = 0
    for label, src, is_still in (("va", a, a_is_still), ("vb", b, b_is_still)):
        inputs += ["-i", src]
        chain = _hold_filter(t_dur, fps) if is_still else f"fps={fps}"
        chains.append(f"[{count}:v]{chain}[{label}]")
        audio.append("" if is_still else f"[{count}:a]")
        count += 1

    chains.append(f"[va][vb]xfade=transition={trans_name}:"
                  f"duration={t_dur:.3f}:offset=0,fps={fps},format=yuv420p[v]")
    if any(audio):
        for k in (0, 1):
            if not audio[k]:
                inputs += _silence_input(t_dur)
                audio[k] = f"[{count}:a]"
                count += 1
        # Not acrossfade: given inputs exactly as long as the fade it can emit
        # no samples at all, leaving a hole in the timeline that later makes the
        # music mix (-shortest) cut the end off the slideshow. apad+atrim pin
        # the length even if a clip's own audio runs out early.
        d = f"{t_dur:.3f}"
        chains.append(f"{audio[0]}afade=t=out:st=0:d={d}[aa]")
        chains.append(f"{audio[1]}afade=t=in:st=0:d={d}[ab]")
        chains.append(f"[aa][ab]amix=inputs=2:duration=longest:normalize=0,"
                      f"apad,atrim=end={d}[a]")
        audio_map = "[a]"
    else:
        inputs += _silence_input(t_dur)
        audio_map = f"{count}:a:0"
    return [
        "ffmpeg", "-y", *inputs,
        "-filter_complex", ";".join(chains),
        "-map", "[v]", "-map", audio_map,
        *enc, *_INTERMEDIATE_AUDIO,
        "-threads", str(threads), out,
    ]


class RenderMixin:
    """Drives the full render: validate inputs, encode clips in parallel, apply
    transitions (per-boundary xfade pieces stitched with the concat demuxer),
    then mix audio."""

    @staticmethod
    def _skip_name_list(paths: list[str], cap: int = 10) -> str:
        """A bulleted, capped list of file names for skip/abort dialogs."""
        names = "\n".join(f"  • {Path(p).name}" for p in paths[:cap])
        if len(paths) > cap:
            names += f"\n  … and {len(paths) - cap} more"
        return names

    def _start_render(self) -> None:
        from tkinter import messagebox   # deferred: keeps this module tkinter-free

        if not self.media_files:
            messagebox.showerror("Nothing to Render", "Please add at least one photo or video.")
            return
        if not self.output_path.get():
            messagebox.showerror("No Output Path", "Please set an output file path.")
            return

        # Stop any background validation so it doesn't compete with rendering
        self._validation_stop.set()

        # Separate invalid files so we can warn and skip them
        invalid = [p for p in self.media_files if p in self._invalid_files]
        files_to_render = [p for p in self.media_files if p not in self._invalid_files]

        if invalid:
            names = self._skip_name_list(invalid)
            if not files_to_render:
                messagebox.showerror(
                    "No Valid Files",
                    f"All {len(invalid)} file(s) failed validation and cannot be rendered:\n\n{names}",
                )
                return
            if not messagebox.askyesno(
                "Invalid Files Will Be Skipped",
                f"{len(invalid)} file(s) cannot be processed and will be skipped:\n\n"
                + names
                + f"\n\nProceed with the remaining {len(files_to_render)} file(s)?",
            ):
                return

        # Files that have vanished from disk since they were added: check now,
        # on click, so the user gets immediate feedback instead of an ffmpeg
        # failure partway through the build.
        missing = [p for p in files_to_render if not os.path.exists(p)]
        if missing:
            names = self._skip_name_list(missing)
            remaining = [p for p in files_to_render if p not in set(missing)]
            if not remaining:
                messagebox.showerror(
                    "Files Not Found",
                    f"None of the {len(missing)} media file(s) could be found on disk:\n\n{names}",
                )
                return
            if not messagebox.askyesno(
                "Missing Files Will Be Skipped",
                f"{len(missing)} file(s) are no longer on disk and will be skipped:\n\n"
                + names
                + f"\n\nProceed with the remaining {len(remaining)} file(s)?",
            ):
                return
            files_to_render = remaining

        if os.path.exists(self.output_path.get()):
            if not messagebox.askyesno(
                "File Exists",
                f"'{Path(self.output_path.get()).name}' already exists.\nOverwrite?"
            ):
                return

        # Resolve title image (validate path if enabled)
        title_image: str | None = None
        title_dur = max(0.5, self.title_image_dur.get())
        if self.use_title_image.get():
            tp = self.title_image_path.get()
            if not tp:
                messagebox.showerror("No Title Image", "Enable title image is checked but no image is selected.")
                return
            if not os.path.exists(tp):
                messagebox.showerror("Title Image Not Found", f"Title image not found:\n{tp}")
                return
            if not self._probe_file(tp):
                messagebox.showerror("Invalid Title Image", f"The title image file could not be parsed as a valid image:\n{tp}")
                return
            title_image = tp

        self._rendering = True
        self._render_btn.config(state="disabled")
        self._cancel_btn.config(state="normal")
        self._set_editing_enabled(False)
        self._prog_var.set(0)
        threading.Thread(
            target=self._render_thread,
            args=(files_to_render, title_image, title_dur),
            daemon=True,
        ).start()

    def _cancel_render(self) -> None:
        """Ask the running render to stop. Create and editing stay locked until
        its thread has ended (_on_render_complete), so a new render can never
        overlap the old one."""
        self._rendering = False
        # Terminate every running ffmpeg. _rendering was cleared first, so a
        # worker that starts one after this loop kills it itself (see
        # _tracked_process).
        with self._procs_lock:
            for proc in self._ffmpeg_procs:
                try:
                    proc.terminate()
                except Exception:
                    pass
        self._set_status("Cancelling…")
        self._cancel_btn.config(state="disabled")

    def _render_thread(self, files: list[str], title_image: str | None, title_dur: float) -> None:
        error: str | None = None
        try:
            self._do_render(files, title_image, title_dur)
        except Exception as exc:
            error = str(exc)
        self.after(0, lambda: self._on_render_complete(error))

    def _song_durations(self) -> list[float]:
        """Per-track length of the playlist, in order.

        Uses the accurate (sample-counted) duration when it's already cached;
        otherwise falls back to the fast container estimate so the live estimate
        never blocks. The accurate value is warmed in the background when music
        changes (and synchronously before a render), so by render time fitting
        is based on the real audio length — not a VBR over-estimate."""
        out: list[float] = []
        for m in self.music_files:
            d = peek_audio_duration(m)
            if d is None:
                d = cached_duration(m)
            out.append(d or 0.0)
        return out

    def _crossfade_dur(self, durs: list[float] | None = None) -> float:
        """Effective per-join crossfade between consecutive songs, in seconds
        (0.0 when the option is off, or there are fewer than two songs).

        Capped at 45% of the shortest track so acrossfade always has enough
        audio on both sides of every join. The same value is used by the length
        math here and by the actual stitch in _prepare_audio, so they agree."""
        if not (getattr(self, "crossfade_songs", None) and self.crossfade_songs.get()):
            return 0.0
        if durs is None:
            durs = self._song_durations()
        valid = [d for d in durs if d > 0]
        if len(valid) < 2:
            return 0.0
        try:
            want = max(0.1, float(self.crossfade_songs_dur.get()))
        except (ValueError, AttributeError):
            want = 2.0
        return min(want, 0.45 * min(valid))

    def _music_total(self) -> float:
        """Combined playback length of the music playlist (0.0 when empty).

        When songs crossfade, each join overlaps two tracks by the crossfade
        length, so the playlist plays for ``sum(durations) − (n−1)·crossfade``."""
        durs = self._song_durations()
        total = sum(durs)
        xf = self._crossfade_dur(durs)
        if xf > 0 and len(durs) > 1:
            total -= (len(durs) - 1) * xf
        return max(0.0, total)

    def _fit_photo_dur(
        self, files: list[str], title_image: str | None, title_dur: float,
    ) -> float:
        """Per-photo duration that makes the slideshow span the music length.

        Solved by bisection on the timeline (which is monotonic in the photo
        duration), so it stays correct even when the transition length gets
        capped at very short photo durations. Falls back to the manual
        duration when there's nothing to fit (no music, or no still images to
        stretch — videos have fixed lengths).
        """
        manual = max(0.5, self.photo_dur.get())
        music_total = self._music_total()
        if music_total <= 0:
            return manual
        # Only still photos are stretchable: the title image holds for its own
        # title_dur and videos keep their real length, so neither responds to
        # the fitted photo duration. With nothing to stretch, keep the manual.
        if not any(Path(p).suffix.lower() in IMAGE_EXTS for p in files):
            return manual

        def total_at(p: float) -> float:
            durs, t = self._clip_durations(files, title_image, title_dur, photo_dur=p)
            num_trans = max(0, len(durs) - 1) if t > 0 else 0
            return sum(durs) - num_trans * t

        lo, hi = 0.5, 120.0
        # Clamp to the achievable range; otherwise bisect to the target.
        if music_total <= total_at(lo):
            return lo
        if music_total >= total_at(hi):
            return hi
        for _ in range(40):
            mid = (lo + hi) / 2.0
            if total_at(mid) < music_total:
                lo = mid
            else:
                hi = mid
        return (lo + hi) / 2.0

    def _effective_photo_dur(
        self, files: list[str], title_image: str | None, title_dur: float,
    ) -> float:
        """The photo duration the render should actually use: the fitted value
        when 'fit to music' is on, otherwise the manual setting."""
        if getattr(self, "fit_to_music", None) and self.fit_to_music.get():
            return self._fit_photo_dur(files, title_image, title_dur)
        return max(0.5, self.photo_dur.get())

    def _clip_durations(
        self, files: list[str], title_image: str | None, title_dur: float,
        photo_dur: float | None = None,
    ) -> tuple[list[float], float]:
        """Per-clip encoded durations (title image first when present) and the
        capped transition length.

        durs[i] is how long clip i is *encoded*. When transitions are enabled a
        crossfade overlap of t_dur is later trimmed off each border of every
        clip, so a still image would only stay fully on screen for
        ``set_duration − 2·t_dur``. To keep "5 seconds" meaning 5 seconds on
        screen, each still image is padded here by the t_dur it loses at its
        borders (one for the first/last clip, two for an interior clip). Videos
        are never padded — their content can't be stretched, so they crossfade
        the normal way.

        Returns (durs, t_dur); t_dur is 0.0 when transitions are off.

        photo_dur overrides the still-image hold time; when None it resolves to
        the effective duration (fitted to music if that option is enabled).
        """
        if photo_dur is None:
            photo_dur = self._effective_photo_dur(files, title_image, title_dur)
        else:
            photo_dur = max(0.5, photo_dur)
        transitions = self.transition_type.get() != "None (Cut)"
        beat_sync   = self.sync_to_beat.get() and bool(self.music_files)
        beat_len    = 60.0 / getattr(self, "cached_bpm", 120.0)

        raw:      list[float] = []
        is_image: list[bool]  = []
        if title_image:
            raw.append(title_dur)
            is_image.append(True)
        for p in files:
            if Path(p).suffix.lower() in IMAGE_EXTS:
                d = photo_dur
                if beat_sync:
                    d = max(1, round(d / beat_len)) * beat_len
                raw.append(d)
                is_image.append(True)
            else:
                raw.append(cached_duration(p) or photo_dur)
                is_image.append(False)

        if not transitions or not raw:
            return raw, 0.0

        t_dur = min(self.transition_dur.get(), min(raw) / 2.0)

        n = len(raw)
        durs = []
        for i in range(n):
            if is_image[i]:
                borders = (1 if i > 0 else 0) + (1 if i < n - 1 else 0)
                durs.append(raw[i] + borders * t_dur)
            else:
                durs.append(raw[i])
        return durs, t_dur

    def _do_render(self, files: list[str], title_image: str | None = None, title_dur: float = 5.0) -> None:
        output     = self.output_path.get()
        fps        = self.fps.get()
        res        = RES_VALUES.get(self.resolution.get(), "1920:1080")
        has_music  = bool(self.music_files)

        # Pick the video encoder once for the whole render. The smoke-test in
        # detect_video_encoder is cached, so this is cheap on repeat renders.
        pref_map = {"Auto": "auto", "Hardware": "hardware", "Software": "software"}
        preferred = pref_map.get(getattr(self, "video_encoder", None) and self.video_encoder.get(), "auto")
        self._encoder = detect_video_encoder(preferred)
        # Quality tier (preset + CRF/qp), shared by every encode in this render.
        self._quality = getattr(self, "video_quality", None) and self.video_quality.get() or "Balanced"

        # Parallelism: run N ffmpeg workers simultaneously, each with T threads.
        # Target: fully occupy all logical processors without over-subscribing.
        cpu       = os.cpu_count() or 4
        workers   = max(2, cpu // 4)          # e.g. 4 workers on 16-core
        # Hardware encoders (QSV/NVENC/AMF) only support a few concurrent
        # sessions — extra parallel workers queue or fail rather than help. Cap
        # the worker count to the encoder's session limit and let each worker
        # take more CPU threads for the filter stages (scale/boxblur/overlay),
        # which still run on the CPU regardless of the encoder.
        workers   = min(workers, encoder_sessions(self._encoder))
        tpt       = max(1, cpu // workers)    # threads per worker (e.g. 4)

        # Photos and transitions are light: mostly one thread decoding or
        # blending, then a quick encode. Run more of them at once, but fewer at
        # 4K, where each large photo can take close to 1 GB of memory.
        big           = max(int(v) for v in res.split(":")) > 1920
        light_workers = max(workers, min(4 if big else 8, cpu, encoder_sessions(self._encoder)))
        video_slots   = threading.Semaphore(workers)

        def threads_each(jobs: int) -> int:
            """Encoder threads for each of `jobs` light jobs sharing the CPU."""
            return max(1, cpu // min(light_workers, jobs))

        tmpdir:              str | None = None
        clips_concat_path:  str | None = None
        tmp_video:           str | None = None
        audio_tmp_to_delete: str | None = None

        try:
            # Measure the real (sample-counted) length of every track now, on the
            # render thread, so fit-to-music below is based on the true audio
            # length rather than a VBR container estimate. Cached, so this is the
            # one place that pays the decode cost.
            if has_music:
                for m in self.music_files:
                    if not self._rendering:
                        return
                    cached_audio_duration(m)

            # Per-clip encoded durations, shared by the encode pass (below) and
            # the transition pass (phase 2) so they can never drift apart. durs
            # already includes crossfade padding for still images; t_dur is the
            # capped transition length (0.0 when transitions are off).
            durs, t_dur = self._clip_durations(files, title_image, title_dur)

            paths_in_order = ([title_image] if title_image else []) + list(files)
            # (path, encoded_dur) for every clip; workers fill clips[] by index.
            all_inputs: list[tuple[str, float]] = list(zip(paths_in_order, durs))

            num_trans = max(0, len(durs) - 1) if t_dur > 0 else 0
            total_dur = sum(durs) - num_trans * t_dur

            # ----------------------------------------------------------
            # Phase 1 — convert each file to a numbered temp clip in
            # parallel.  User paths go directly to ffmpeg as argv.
            # Every clip is generated with video and audio streams.
            # ----------------------------------------------------------
            tmpdir = tempfile.mkdtemp()
            n      = len(all_inputs)
            clips  = [None] * n          # pre-allocated; workers fill by index
            has_body = [True] * n        # False when transitions use up a whole clip
            done   = [0]                 # shared counter
            self._write_hdr_luts(paths_in_order, tmpdir)
            lock   = threading.Lock()

            self.after(0, lambda: self._set_status(
                f"Encoding {n} clips, up to {light_workers} at a time…"
            ))

            def encode_clip(i: int, path: str, clip_dur: float) -> None:
                if not self._rendering:
                    return
                clip = os.path.join(tmpdir, f"clip_{i:05d}.mkv")
                ext  = Path(path).suffix.lower()
                name = Path(path).name
                # Encoded length already includes any beat-sync and crossfade
                # padding (see _clip_durations); use it verbatim.
                dur = clip_dur

                rw, rh = res.split(":")

                # Build the video filter pipeline dynamically for this clip. The
                # scale/pad vs blur-background choice is identical for images and
                # videos, so it depends only on use_blur_bg.
                if self.use_blur_bg.get():
                    # Blurred fill behind the letterboxed foreground. The blur is
                    # computed on a tiny downscaled copy and then upscaled to
                    # cover the frame: boxblur cost grows with pixel count, so
                    # blurring at ~120p instead of full res is far cheaper (a big
                    # win at 4K) and looks identical once it's this blurred. The
                    # small radius is enough at that size. format=auto because
                    # overlay's default loses full-range levels on older ffmpeg.
                    vf_prefix = (
                        f"split[s0][s1];"
                        f"[s0]scale=-2:120,boxblur=4,"
                        f"scale={rw}:{rh}:force_original_aspect_ratio=increase,crop={rw}:{rh}[bg];"
                        f"[s1]scale={rw}:{rh}:force_original_aspect_ratio=decrease[fg];"
                        f"[bg][fg]overlay=(main_w-overlay_w)/2:(main_h-overlay_h)/2:format=auto"
                    )
                else:
                    vf_prefix = (
                        f"scale={res}:force_original_aspect_ratio=decrease,"
                        f"pad={res}:(ow-iw)/2:(oh-ih)/2:color=black"
                    )

                # Add caption overlay if present. The caption is written to a
                # sidecar file in tmpdir and pulled in via drawtext=textfile,
                # referenced by *basename* (ffmpeg runs with cwd=tmpdir below).
                # That keeps any colon/backslash/quote out of the filtergraph,
                # and expansion=none renders the text literally, so arbitrary
                # user input ( % : ' " \ {} ) can't corrupt the graph. drawtext
                # needs an explicit fontfile on Windows (no fontconfig); its
                # path's drive colon must be escaped (\:) for the filter parser.
                caption = self.captions.get(path, "")
                font_file = next(
                    (f for f in (
                        "C:/Windows/Fonts/arial.ttf",
                        "C:/Windows/Fonts/segoeui.ttf",
                        "C:/Windows/Fonts/calibri.ttf",
                    ) if os.path.exists(f)),
                    None,
                )
                if caption and font_file:
                    # Sized for 1080p and scaled to match at other resolutions.
                    unit = min(int(rw), int(rh)) / 1080
                    cap_file = os.path.join(tmpdir, f"caption_{i:05d}.txt")
                    with open(cap_file, "w", encoding="utf-8") as cf:
                        cf.write(caption)
                    font_esc = font_file.replace(":", r"\:")
                    drawtext_filter = (
                        f"drawtext=textfile='caption_{i:05d}.txt':expansion=none:"
                        f"fontfile='{font_esc}':fontsize={unit * 36:.0f}:fontcolor=white:"
                        f"x=(w-text_w)/2:y=h-{unit * 100:.0f}:box=1:boxcolor=black@0.4:"
                        f"boxborderw={unit * 10:.0f}"
                    )
                    vf_prefix += f",{drawtext_filter}"
                color_in, color_out = "", TO_BT709
                if ext not in IMAGE_EXTS:
                    color_in, color_out = self._video_color_filters(path, res)
                vf = f"{color_in}{vf_prefix},{color_out}"

                # Set command inputs and mapping (adding silent audio where necessary)
                has_audio = (ext not in IMAGE_EXTS) and (not self.mute_videos.get()) and cached_has_audio(path)

                # With transitions, each clip is encoded only for the time it is
                # fully on screen; the t_dur overlap at each border is saved
                # separately for phase 2 to blend (a still for a photo, head/tail
                # pieces for a video). Nothing is cut or re-encoded afterwards.
                before   = t_dur > 0 and i > 0
                after    = t_dur > 0 and i < n - 1
                body_dur = dur - (int(before) + int(after)) * t_dur
                has_body[i] = body_dur > 0.5 / float(fps)
                errmsg   = f"Failed to process '{name}'."

                def piece(kind: str) -> str:
                    return os.path.join(tmpdir, f"{kind}_{i:05d}.mkv")

                if ext in IMAGE_EXTS:
                    src, photo_vf = path, vf
                    still = piece("still") if before or after else None
                    if ext in HEIC_EXTS:
                        self._render_heic_still(path, vf, piece("still"), tmpdir, errmsg)
                        src, photo_vf, still = piece("still"), "null", None
                    if not self._rendering:
                        return
                    self._run_encode(
                        lambda enc: _photo_cmd(src, photo_vf, fps, body_dur, enc,
                                               threads_each(n), clip, still),
                        tmpdir, errmsg)
                else:
                    if before or after:
                        def video_cmd(enc: list[str]) -> list[str]:
                            return _video_cmd(
                                path, vf, fps, dur, t_dur, has_audio, enc, tpt,
                                clip if has_body[i] else None,
                                piece("head") if before else None,
                                piece("tail") if after else None)
                    else:
                        def video_cmd(enc: list[str]) -> list[str]:
                            return [
                                "ffmpeg", "-y", "-i", path,
                                *([] if has_audio else _silence_input(dur)),
                                "-vf", f"fps={fps},{vf}",
                                "-map", "0:v:0", "-map", "0:a:0" if has_audio else "1:a:0",
                                *enc, *_INTERMEDIATE_AUDIO,
                                "-threads", str(tpt), clip,
                            ]
                    with video_slots:   # heavier than photos, so fewer at once
                        if not self._rendering:
                            return
                        self._run_encode(video_cmd, tmpdir, errmsg, is_video=True)

                clips[i] = clip
                with lock:
                    done[0] += 1
                    count = done[0]
                pct = count / n * (75 if has_music else 85)
                self.after(0, lambda p=pct: self._prog_var.set(p))
                self.after(0, lambda c=count, nm=name: self._set_status(
                    f"Encoded {c}/{n}: {nm}"
                ))

            ex = concurrent.futures.ThreadPoolExecutor(max_workers=light_workers)
            try:
                futs = [ex.submit(encode_clip, i, p, d) for i, (p, d) in enumerate(all_inputs)]
                for fut in concurrent.futures.as_completed(futs):
                    if not self._rendering:
                        break
                    fut.result()  # re-raises any exception from encode_clip
            finally:
                # On cancel, drop queued-but-unstarted clips instead of letting
                # the pool drain them; running workers exit fast (procs killed).
                ex.shutdown(wait=True, cancel_futures=True)

            if not self._rendering:
                return

            # ----------------------------------------------------------
            # Phase 2 — concatenate all clips.
            # If transition_type is None, stream-copy (instant, no re-encoding).
            # Otherwise, use xfade filter script and re-encode.
            # ----------------------------------------------------------
            ready_clips = [c for c in clips if c is not None]
            tmp_video = output + ".tmp_video.mkv"

            if self.transition_type.get() == "None (Cut)":
                self.after(0, lambda k=len(ready_clips): self._set_status(
                    f"Concatenating {k} clips…"
                ))
                self.after(0, lambda: self._set_busy(True))

                with tempfile.NamedTemporaryFile(
                    mode="w", suffix=".txt", delete=False,
                    encoding="utf-8", newline="\n",
                ) as f:
                    clips_concat_path = f.name
                    for clip, (path, dur) in zip(clips, all_inputs):
                        if clip:
                            # A photo is a whole number of frames, so say how
                            # long it's really meant to be. A video is as long
                            # as it is.
                            photo = Path(path).suffix.lower() in IMAGE_EXTS
                            f.write(_concat_entry(clip, dur if photo else None))

                concat_cmd = [
                    "ffmpeg", "-y",
                    "-f", "concat", "-safe", "0", "-i", clips_concat_path,
                    "-map", "0",
                    "-c", "copy",
                    tmp_video,
                ]
                self._run_tracked(concat_cmd, None, "Failed to concatenate clips.")
                self.after(0, lambda: self._set_busy(False))
            else:
                # With transitions (Crossfade or Dip to Black).
                #
                # A chained xfade/acrossfade graph buffers decoded frames for the
                # whole span it spans, so memory grows with OUTPUT duration and a
                # long render aborts with -12 "Cannot allocate memory" — no matter
                # how few inputs each graph has. So we never let one filtergraph
                # span the timeline: phase 1 encoded each clip's body at its exact
                # length and saved its borders separately; here each transition is
                # rendered as its own ~t_dur clip from those borders (two tiny
                # inputs), then everything is stitched with the concat *demuxer*
                # (-c copy), which uses no filtergraph at all. Every graph touches
                # only ~t_dur of video, so peak memory is flat for any slideshow
                # length, and only the transitions are encoded in this phase.
                trans_name = "fade" if self.transition_type.get() == "Crossfade" else "fadeblack"

                is_photo = [Path(p).suffix.lower() in IMAGE_EXTS for p, _ in all_inputs]

                ps = 75 if has_music else 85
                pe = 85 if has_music else 95

                jobs:        list[tuple[str, Callable]] = []    # (out_name, enc -> cmd)
                piece_order: list[tuple[str, float]] = []       # (out_name, dur) in order

                for i in range(n):
                    if has_body[i]:
                        borders = int(t_dur > 0 and i > 0) + int(t_dur > 0 and i < n - 1)
                        piece_order.append((f"clip_{i:05d}.mkv", all_inputs[i][1] - borders * t_dur))
                    if t_dur > 0 and i < n - 1:
                        # Transition = end of clip i blended into the start of i+1.
                        out = f"trans_{i:05d}.mkv"
                        jobs.append((out, lambda enc, i=i, out=out: _transition_cmd(
                            f"{'still' if is_photo[i] else 'tail'}_{i:05d}.mkv", is_photo[i],
                            f"{'still' if is_photo[i + 1] else 'head'}_{i + 1:05d}.mkv", is_photo[i + 1],
                            trans_name, t_dur, fps, enc, threads_each(n - 1), out,
                        )))
                        piece_order.append((out, t_dur))

                total_jobs = len(jobs)
                self.after(0, lambda k=n: self._set_status(
                    f"Building {k} clips with transitions…"
                ))
                jdone = [0]
                jlock = threading.Lock()

                def run_job(name: str, make_cmd: Callable) -> None:
                    if not self._rendering:
                        return
                    self._run_encode(
                        make_cmd, tmpdir,
                        f"Failed to build transition piece '{name}'.",
                    )
                    with jlock:
                        jdone[0] += 1
                        c = jdone[0]
                    pct = ps + (c / total_jobs) * (pe - ps)
                    self.after(0, lambda p=pct: self._prog_var.set(p))
                    self.after(0, lambda c=c, t=total_jobs: self._set_status(
                        f"Building transitions… {c}/{t}"
                    ))

                # Pieces are independent — run them in parallel (bounded by the
                # encoder's session limit, like the clip-encode phase).
                ex = concurrent.futures.ThreadPoolExecutor(max_workers=light_workers)
                try:
                    futs = [ex.submit(run_job, nm, make_cmd) for nm, make_cmd in jobs]
                    for fut in concurrent.futures.as_completed(futs):
                        if not self._rendering:
                            break
                        fut.result()
                finally:
                    ex.shutdown(wait=True, cancel_futures=True)

                if not self._rendering:
                    return

                # Stitch the pieces with the concat demuxer (stream-copy, no
                # filtergraph). Absolute paths so resolution is independent of cwd.
                self.after(0, lambda: self._set_status("Joining transition pieces…"))
                self.after(0, lambda: self._set_busy(True))
                with tempfile.NamedTemporaryFile(
                    mode="w", suffix=".txt", delete=False,
                    encoding="utf-8", newline="\n",
                ) as f:
                    clips_concat_path = f.name
                    for name, dur in piece_order:
                        f.write(_concat_entry(os.path.join(tmpdir, name), dur))
                concat_cmd = [
                    "ffmpeg", "-y",
                    "-f", "concat", "-safe", "0", "-i", clips_concat_path,
                    "-map", "0", "-c", "copy",
                    tmp_video.replace("\\", "/"),
                ]
                self._run_tracked(concat_cmd, tmpdir, "Failed to join transition pieces.")
                self.after(0, lambda: self._set_busy(False))

            if not self._rendering:
                return   # cancelled while joining; don't touch the output file

            self.after(0, lambda: self._prog_var.set(85 if has_music else 95))

            # ----------------------------------------------------------
            # Phase 3 — mix in audio (only when music files are present)
            # ----------------------------------------------------------
            if has_music:
                audio_path, audio_tmp_to_delete = self._prepare_audio(self.music_files)
                if not self._rendering:
                    return   # cancelled; don't touch the output file
                self.after(0, lambda: self._set_status("Mixing audio…"))
                loop_args = ["-stream_loop", "-1"] if self.loop_music.get() else []

                # amix notes:
                #  - duration=longest (not first): every clip carries an audio
                #    track, so [1:a] spans the whole video. "longest" keeps the
                #    output as long as the video; the music ends (or loops) and
                #    video audio fills any remainder. With duration=first the
                #    output would be cut to the music length, truncating the
                #    slideshow whenever the music is shorter and looping is off.
                #  - normalize=0: amix's default normalize halves every input by
                #    the input count, so music would play at 50% over the silent
                #    image-clip track. Disable it so music stays at full volume.
                # Optional fade-out: smooth the music's ending instead of the
                # hard cut you get when the track stops (either because it's
                # shorter than the slideshow, or because -shortest clips it at the
                # video's end). Fade the final mix over the last `fade_dur`
                # seconds of audio. When looping is off and the music is shorter
                # than the video, the audio actually ends at the music length, so
                # we anchor the fade there; otherwise it ends with the video.
                fade_out = (getattr(self, "fade_music_out", None)
                            and self.fade_music_out.get())
                if fade_out:
                    try:
                        fade_dur = max(0.5, float(self.fade_music_dur.get()))
                    except (ValueError, AttributeError):
                        fade_dur = 3.0
                    if self.loop_music.get():
                        audio_end = total_dur
                    else:
                        audio_end = min(self._music_total() or total_dur, total_dur)
                    fade_dur = min(fade_dur, audio_end)          # can't fade longer than there is
                    fade_st  = max(0.0, audio_end - fade_dur)

                mix_label = "[mix]" if fade_out else "[a]"
                fill = f"[1:a]{_FILL_AUDIO_GAPS}"
                if self.use_ducking.get() and not self.mute_videos.get():
                    # Duck music [0:a] when video audio [1:a] has sound, then mix them
                    filter_str = (f"{fill},asplit=2[va1][va2]; "
                                  "[0:a][va1]sidechaincompress=threshold=0.05:ratio=20:attack=15:release=1000[music_ducked]; "
                                  f"[music_ducked][va2]amix=inputs=2:duration=longest:dropout_transition=2:normalize=0{mix_label}")
                else:
                    # Plain mix
                    filter_str = f"{fill}[va]; [0:a][va]amix=inputs=2:duration=longest:dropout_transition=2:normalize=0{mix_label}"
                if fade_out:
                    filter_str += f"; [mix]afade=t=out:st={fade_st:.3f}:d={fade_dur:.3f}[a]"

                pass2 = [
                    "ffmpeg", "-y",
                    *loop_args, "-vn", "-i", audio_path,
                    "-i", tmp_video,
                    "-filter_complex", filter_str,
                    "-map", "1:v:0",
                    "-map", "[a]",
                    "-c:v", "copy",
                    "-c:a", "aac", "-b:a", "192k",
                    "-shortest",
                    output,
                ]
                self._run_ffmpeg(pass2, total_dur, prog_start=85, prog_end=100)
            else:
                # No music: the assembled video lives in an MKV whose audio is
                # the gaplessly-concatenated PCM track. Mux to the final
                # container, copying the H.264 video and encoding the now
                # contiguous audio to AAC in a single pass (so AAC priming is
                # added once, at the very end, where it can't accumulate).
                self.after(0, lambda: self._set_status("Finalizing…"))
                final_cmd = [
                    "ffmpeg", "-y", "-i", tmp_video,
                    "-map", "0:v:0", "-map", "0:a:0",
                    "-c:v", "copy",
                    "-af", _FILL_AUDIO_GAPS,
                    "-c:a", "aac", "-b:a", "192k",
                    output,
                ]
                self._run_ffmpeg(final_cmd, total_dur, prog_start=95, prog_end=100)

        finally:
            if tmpdir:
                shutil.rmtree(tmpdir, ignore_errors=True)
            for p in (clips_concat_path, audio_tmp_to_delete, tmp_video):
                if p and os.path.exists(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass

    def _prepare_audio(self, music_files: list[str]) -> tuple[str, str | None]:
        """
        Returns (audio_path, temp_file_to_delete).
        - Single file: returns (original_path, None)  — nothing to clean up.
        - Multiple files: concatenates into a temp file and returns
          (temp_path, temp_path) so the caller knows to delete it.
        """
        if len(music_files) == 1:
            return music_files[0], None

        self.after(0, lambda: self._set_status("Preparing audio playlist…"))

        with tempfile.NamedTemporaryFile(suffix=".mka", delete=False) as _f:
            audio_out = _f.name

        # Decode + resample every track to a common format, then join them. The
        # concat *demuxer* cannot reconcile tracks that have different sample
        # rates or channel layouts (common across mp3/wav/etc.): it keeps the
        # timeline length but emits SILENCE after the first track, so it is unsafe
        # for a mixed playlist. We resample each input to a uniform 44.1 kHz
        # stereo fltp stream first, then join with a filter.
        inputs: list[str] = []
        for path in music_files:
            inputs.extend(["-i", path])
        n = len(music_files)
        parts = [
            f"[{i}:a]aresample=44100,"
            f"aformat=sample_fmts=fltp:channel_layouts=stereo[a{i}]"
            for i in range(n)
        ]

        xf = self._crossfade_dur()
        if xf > 0:
            # Crossfade consecutive songs: overlap each join by xf seconds so one
            # track fades down as the next fades up. acrossfade joins two streams
            # at a time, so chain them: ((a0×a1)×a2)×… The result is shorter than
            # a plain concat by (n−1)·xf, which _music_total accounts for.
            steps = []
            prev = "[a0]"
            for i in range(1, n):
                out = "[a]" if i == n - 1 else f"[x{i}]"
                steps.append(f"{prev}[a{i}]acrossfade=d={xf:.3f}{out}")
                prev = out
            filt = ";".join(parts + steps)
        else:
            # Plain back-to-back concatenation.
            filt = (
                ";".join(parts) + ";" + "".join(f"[a{i}]" for i in range(n))
                + f"concat=n={n}:v=0:a=1[a]"
            )
        try:
            cmd = [
                "ffmpeg", "-y", *inputs,
                "-filter_complex", filt,
                "-map", "[a]",
                # PCM: the final mix encodes to AAC, so encoding here as well
                # would only cost time and a generation of quality.
                *_INTERMEDIATE_AUDIO,
                audio_out,
            ]
            self.after(0, lambda: self._set_busy(True))
            self._run_tracked(cmd, None, "Failed to concatenate audio files.")
        except Exception:
            os.remove(audio_out)
            raise
        finally:
            self.after(0, lambda: self._set_busy(False))

        return audio_out, audio_out

    def _run_ffmpeg(
        self,
        cmd: list[str],
        total_dur: float,
        prog_start: float,
        prog_end: float,
        cwd: str | None = None,
    ) -> None:
        stderr_lines: list[str] = []
        with self._tracked_process(cmd, cwd) as proc:
            assert proc.stderr is not None
            for line in proc.stderr:
                stderr_lines.append(line)
                if not self._rendering:
                    break
                if "time=" in line:
                    try:
                        ts = line.split("time=")[1].split()[0]
                        h, m, s = ts.split(":")
                        cur = int(h) * 3600 + int(m) * 60 + float(s)
                        frac = min(1.0, cur / total_dur) if total_dur > 0 else 0
                        pct = prog_start + frac * (prog_end - prog_start)
                        self.after(0, lambda p=pct: self._prog_var.set(p))
                        self.after(0, lambda c=cur, t=total_dur: self._set_status(
                            f"Rendering… {c:.1f}s / {t:.1f}s  ({c/t*100:.0f}%)"
                            if t > 0 else "Rendering…"
                        ))
                    except (ValueError, IndexError):
                        pass
            rc = proc.wait()

        if rc != 0 and self._rendering:
            tail = "".join(stderr_lines[-40:])
            raise RuntimeError(f"ffmpeg exited with code {rc}.\n\nffmpeg output:\n{tail}")

    def _render_heic_still(self, path: str, vf: str, out: str, cwd: str, errmsg: str) -> None:
        """Decode and filter a HEIC photo, tiled (iPhone) or not, to one still."""
        rc, log = self._run_proc(_heic_still_cmd(path, vf, HEIC_GRID, out), cwd)
        if rc == 0 or not self._rendering:
            return
        if "Tile Grid" in log:
            # Falling back to the plain stream would silently show one tile.
            raise RuntimeError(
                f"{errmsg}\n\nThis HEIC photo is stored as tiles that this version of "
                "ffmpeg could not assemble. Update ffmpeg, or convert the photo to JPG."
                "\n\nffmpeg output:\n" + log[-800:])
        self._run_tracked(_heic_still_cmd(path, vf, "0:v:0", out), cwd, errmsg)

    def _write_hdr_luts(self, paths: list[str], folder: str) -> None:
        """Write the conversion table for each kind of HDR among the videos."""
        for p in paths:
            if Path(p).suffix.lower() in IMAGE_EXTS:
                continue
            kind = HDR_TRANSFERS.get(cached_video_color(p)[1])
            lut  = os.path.join(folder, f"{kind}.cube")
            if kind and not os.path.exists(lut):
                write_hdr_lut(lut, kind)

    def _video_color_filters(self, path: str, res: str) -> tuple[str, str]:
        """Filters to put before (empty, or with a trailing comma) and after a
        video's scaling so that it comes out as SDR BT.709."""
        matrix, transfer, color_range = cached_video_color(path)
        kind = HDR_TRANSFERS.get(transfer)
        if kind:
            # Shrink first: the table is applied to every pixel. ffmpeg runs in
            # the folder that holds it, so the name needs no escaping.
            return (f"scale={res}:force_original_aspect_ratio=decrease:in_color_matrix=bt2020,"
                    f"format=gbrp10le,lut3d=file={kind}.cube,", TO_BT709)
        # Players take unlabelled HD video as BT.709, so leave its values alone.
        if matrix in ("bt709", "unknown") and color_range != "pc":
            return "", AS_BT709
        return "", TO_BT709

    def _run_encode(self, make_cmd: Callable[[list[str]], list[str]], cwd: str,
                    errmsg: str, is_video: bool = False) -> None:
        """Run make_cmd(encoder args). Anything the GPU fails at is redone without
        it, so a driver problem or a busy encoder costs time, not the render.

        `is_video` marks a command whose first input is a video clip, which is
        then decoded on the GPU too. Choosing "Software" in the app skips both."""
        if self._encoder != "libx264":
            cmd = make_cmd(encoder_video_args(self._encoder, self._quality))
            attempts = [cmd]
            if is_video and HW_DECODE_ARGS:
                attempts.insert(0, [cmd[0], *HW_DECODE_ARGS, *cmd[1:]])
            for attempt in attempts:
                rc, _ = self._run_proc(attempt, cwd)
                if rc == 0 or not self._rendering:
                    return
        self._run_tracked(make_cmd(encoder_video_args("libx264", self._quality)), cwd, errmsg)

    @contextmanager
    def _tracked_process(self, cmd: list[str], cwd: str | None) -> Iterator[subprocess.Popen]:
        """Start an ffmpeg command with its stderr piped, registered for the
        duration of the block so _cancel_render can terminate it."""
        proc = subprocess.Popen(
            cmd, cwd=cwd,
            stderr=subprocess.PIPE, stdout=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace",
            creationflags=SUBPROCESS_FLAGS,
        )
        with self._procs_lock:
            self._ffmpeg_procs.append(proc)
            if not self._rendering:      # cancelled while this was starting
                proc.terminate()
        try:
            yield proc
        finally:
            with self._procs_lock:
                self._ffmpeg_procs.remove(proc)

    def _run_proc(self, cmd: list[str], cwd: str | None) -> tuple[int, str]:
        """Run an ffmpeg command to completion. Returns (exit code, stderr)."""
        with self._tracked_process(cmd, cwd) as proc:
            _, stderr = proc.communicate()
        return proc.returncode, stderr or ""

    def _run_tracked(self, cmd: list[str], cwd: str | None, errmsg: str) -> None:
        """_run_proc, raising RuntimeError with `errmsg` and the stderr tail on
        non-zero exit (while still rendering)."""
        rc, stderr = self._run_proc(cmd, cwd)
        if rc != 0 and self._rendering:
            raise RuntimeError(errmsg + "\n\nffmpeg output:\n" + stderr[-800:])

    def _on_render_complete(self, error: str | None) -> None:
        from tkinter import messagebox   # deferred: keeps this module tkinter-free

        was_rendering = self._rendering
        self._rendering = False
        self._set_busy(False)
        self._render_btn.config(state="normal")
        self._cancel_btn.config(state="disabled")
        self._set_editing_enabled(True)

        if error and was_rendering:
            self._set_status("Render failed.")
            messagebox.showerror("Render Failed", error)
        elif was_rendering:
            self._prog_var.set(100)
            self._set_status(f"Done!  Saved to: {self.output_path.get()}")
            messagebox.showinfo("Slideshow Created!",
                                f"Saved to:\n\n{self.output_path.get()}")
        else:
            self._set_status("Cancelled.")
