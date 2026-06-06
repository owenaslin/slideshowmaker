"""The ffmpeg render pipeline: clip encoding, transitions, audio mixing.

Coupled to the Tk app via self.after / self._set_status / self._set_busy /
self._prog_var / self._rendering, matching the rest of the GUI's threading model.
"""

import os
import shutil
import subprocess
import tempfile
import threading
import concurrent.futures
from pathlib import Path
from tkinter import messagebox

from .constants import RES_VALUES, IMAGE_EXTS, TRANSITION_CHUNK
from .ffmpeg_utils import (
    ffprobe_duration,
    cached_duration,
    cached_has_audio,
    detect_video_encoder,
    encoder_video_args,
    encoder_sessions,
)


class RenderMixin:
    """Drives the full render: validate inputs, encode clips in parallel, apply
    transitions (single graph or two-level chunked xfade), then mix audio."""

    def _start_render(self) -> None:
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
            names = "\n".join(f"  • {Path(p).name}" for p in invalid[:10])
            if len(invalid) > 10:
                names += f"\n  … and {len(invalid) - 10} more"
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
        self._prog_var.set(0)
        threading.Thread(
            target=self._render_thread,
            args=(files_to_render, title_image, title_dur),
            daemon=True,
        ).start()

    def _cancel_render(self) -> None:
        self._rendering = False
        # Terminate all parallel clip workers
        with self._procs_lock:
            for proc in self._ffmpeg_procs:
                try:
                    proc.terminate()
                except Exception:
                    pass
            self._ffmpeg_procs.clear()
        # Terminate concat / audio phase process
        if self._ffmpeg_proc:
            try:
                self._ffmpeg_proc.terminate()
            except Exception:
                pass
        self._set_busy(False)
        self._set_status("Cancelled.")
        self._render_btn.config(state="normal")
        self._cancel_btn.config(state="disabled")

    def _render_thread(self, files: list[str], title_image: str | None, title_dur: float) -> None:
        error: str | None = None
        try:
            self._do_render(files, title_image, title_dur)
        except Exception as exc:
            error = str(exc)
        self.after(0, lambda: self._on_render_complete(error))

    def _do_render(self, files: list[str], title_image: str | None = None, title_dur: float = 5.0) -> None:
        photo_dur  = max(0.5, self.photo_dur.get())
        output     = self.output_path.get()
        fps        = self.fps.get()
        res        = RES_VALUES.get(self.resolution.get(), "1920:1080")
        has_music  = bool(self.music_files)

        # Pick the video encoder once for the whole render. The smoke-test in
        # detect_video_encoder is cached, so this is cheap on repeat renders.
        pref_map = {"Auto": "auto", "Hardware": "hardware", "Software": "software"}
        preferred = pref_map.get(getattr(self, "video_encoder", None) and self.video_encoder.get(), "auto")
        self._encoder = detect_video_encoder(preferred)

        # Parallelism: run N ffmpeg workers simultaneously, each with T threads.
        # Target: fully occupy all logical processors without over-subscribing.
        cpu       = os.cpu_count() or 4
        workers   = max(2, cpu // 4)          # e.g. 4 workers on 16-core
        # Hardware encoders (QSV/NVENC/AMF) only support a few concurrent
        # sessions — extra parallel workers queue or fail rather than help. Cap
        # the worker count to the encoder's session limit and let each worker
        # take more CPU threads for the filter stages (zoompan/boxblur/scale),
        # which still run on the CPU regardless of the encoder.
        workers   = min(workers, encoder_sessions(self._encoder))
        tpt       = max(1, cpu // workers)    # threads per worker (e.g. 4)

        tmpdir:              str | None = None
        clips_concat_path:  str | None = None
        filter_script_path: str | None = None
        tmp_video:           str | None = None
        audio_tmp_to_delete: str | None = None

        try:
            # Build ordered list of (path, explicit_dur) for every clip.
            # explicit_dur=None means "use photo_dur for images / video length for videos".
            all_inputs: list[tuple[str, float | None]] = []
            if title_image:
                all_inputs.append((title_image, title_dur))
            for p in files:
                all_inputs.append((p, None))

            total_dur = (title_dur if title_image else 0.0) + sum(
                photo_dur if Path(p).suffix.lower() in IMAGE_EXTS
                else (cached_duration(p) or photo_dur)
                for p in files
            )

            # If transitions are enabled, reduce total_dur accordingly
            if self.transition_type.get() != "None (Cut)":
                num_clips = len(all_inputs)
                num_trans = max(0, num_clips - 1)

                durs = []
                if title_image:
                    durs.append(title_dur)
                for p in files:
                    if Path(p).suffix.lower() in IMAGE_EXTS:
                        # Use beat synced duration if checked
                        dur_val = photo_dur
                        if self.sync_to_beat.get() and self.music_files:
                            beat_len = 60.0 / getattr(self, "cached_bpm", 120.0)
                            multiples = round(dur_val / beat_len)
                            dur_val = max(1, multiples) * beat_len
                        durs.append(dur_val)
                    else:
                        durs.append(cached_duration(p) or photo_dur)

                t_dur = self.transition_dur.get()
                if durs:
                    min_dur = min(durs)
                    t_dur = min(t_dur, min_dur / 2.0)
                total_dur = sum(durs) - num_trans * t_dur

            # ----------------------------------------------------------
            # Phase 1 — convert each file to a numbered temp clip in
            # parallel.  User paths go directly to ffmpeg as argv.
            # Every clip is generated with video and audio streams.
            # ----------------------------------------------------------
            tmpdir = tempfile.mkdtemp()
            n      = len(all_inputs)
            clips  = [None] * n          # pre-allocated; workers fill by index
            done   = [0]                 # shared counter
            lock   = threading.Lock()

            self.after(0, lambda: self._set_status(
                f"Encoding {n} clips with {workers} parallel workers…"
            ))

            def encode_clip(i: int, path: str, clip_dur: float | None) -> None:
                if not self._rendering:
                    return
                clip = os.path.join(tmpdir, f"clip_{i:05d}.mp4")
                ext  = Path(path).suffix.lower()
                name = Path(path).name
                dur = clip_dur if clip_dur is not None else photo_dur
                # Sync photo duration to music BPM if checked (skip for title image which has explicit clip_dur)
                if ext in IMAGE_EXTS and clip_dur is None and self.sync_to_beat.get() and self.music_files:
                    beat_len = 60.0 / getattr(self, "cached_bpm", 120.0)
                    multiples = round(dur / beat_len)
                    dur = max(1, multiples) * beat_len

                d_frames = int(dur * float(fps))
                rw, rh = res.split(":")

                # Build the video filter pipeline dynamically for this clip
                if ext in IMAGE_EXTS:
                    if self.use_ken_burns.get():
                        # Ken Burns Zoom/Pan requires zoompan filter.
                        # Scale/pad first to target size to maintain aspect ratio, then zoompan
                        if self.use_blur_bg.get():
                            vf_prefix = (
                                f"split[s0][s1];"
                                f"[s0]scale={rw}:{rh}:force_original_aspect_ratio=increase,crop={rw}:{rh},boxblur=20[bg];"
                                f"[s1]scale={rw}:{rh}:force_original_aspect_ratio=decrease[fg];"
                                f"[bg][fg]overlay=(main_w-overlay_w)/2:(main_h-overlay_h)/2[composite];"
                                f"[composite]zoompan=z='min(zoom+0.001,1.3)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={d_frames}:s={rw}x{rh}:fps={fps}"
                            )
                        else:
                            vf_prefix = (
                                f"scale={rw}:{rh}:force_original_aspect_ratio=decrease,"
                                f"pad={res}:(ow-iw)/2:(oh-ih)/2:color=black,"
                                f"zoompan=z='min(zoom+0.001,1.3)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={d_frames}:s={rw}x{rh}:fps={fps}"
                            )
                    else:
                        # Plain image (No Ken Burns)
                        if self.use_blur_bg.get():
                            vf_prefix = (
                                f"split[s0][s1];"
                                f"[s0]scale={rw}:{rh}:force_original_aspect_ratio=increase,crop={rw}:{rh},boxblur=20[bg];"
                                f"[s1]scale={rw}:{rh}:force_original_aspect_ratio=decrease[fg];"
                                f"[bg][fg]overlay=(main_w-overlay_w)/2:(main_h-overlay_h)/2"
                            )
                        else:
                            vf_prefix = (
                                f"scale={res}:force_original_aspect_ratio=decrease,"
                                f"pad={res}:(ow-iw)/2:(oh-ih)/2:color=black"
                            )
                else:
                    # Video clip
                    if self.use_blur_bg.get():
                        vf_prefix = (
                            f"split[s0][s1];"
                            f"[s0]scale={rw}:{rh}:force_original_aspect_ratio=increase,crop={rw}:{rh},boxblur=20[bg];"
                            f"[s1]scale={rw}:{rh}:force_original_aspect_ratio=decrease[fg];"
                            f"[bg][fg]overlay=(main_w-overlay_w)/2:(main_h-overlay_h)/2"
                        )
                    else:
                        vf_prefix = (
                            f"scale={res}:force_original_aspect_ratio=decrease,"
                            f"pad={res}:(ow-iw)/2:(oh-ih)/2:color=black"
                        )

                # Add caption overlay if present
                caption = self.captions.get(path, "")
                if caption:
                    arial_font = "C:/Windows/Fonts/arial.ttf"
                    font_arg = f":fontfile='{arial_font}'" if os.path.exists(arial_font) else ""
                    caption_esc = caption.replace("'", "'\\''").replace(":", "\\:")
                    drawtext_filter = f"drawtext=text='{caption_esc}':x=(w-text_w)/2:y=h-100:fontsize=36:fontcolor=white{font_arg}:box=1:boxcolor=black@0.4:boxborderw=10"
                    vf = f"{vf_prefix},{drawtext_filter},fps={fps},format=yuv420p"
                else:
                    vf = f"{vf_prefix},fps={fps},format=yuv420p"

                # Set command inputs and mapping (adding silent audio where necessary)
                has_audio = (ext not in IMAGE_EXTS) and (not self.mute_videos.get()) and cached_has_audio(path)

                if ext in IMAGE_EXTS:
                    if self.use_ken_burns.get():
                        # For Ken Burns zoompan to function, pass a single frame input and let zoompan generate the frames
                        cmd = [
                            "ffmpeg", "-y",
                            "-i", path,
                            "-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                            "-vf", vf,
                            "-map", "0:v:0", "-map", "1:a:0",
                            *encoder_video_args(self._encoder, 23),
                            "-c:a", "aac", "-b:a", "192k",
                            "-threads", str(tpt), clip,
                        ]
                    else:
                        cmd = [
                            "ffmpeg", "-y",
                            "-loop", "1", "-t", f"{dur:.3f}",
                            "-i", path,
                            "-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                            "-vf", vf,
                            "-map", "0:v:0", "-map", "1:a:0",
                            *encoder_video_args(self._encoder, 23),
                            "-c:a", "aac", "-b:a", "192k",
                            "-threads", str(tpt), clip,
                        ]
                else:
                    # Video clip
                    if has_audio:
                        cmd = [
                            "ffmpeg", "-y",
                            "-i", path,
                            "-vf", vf,
                            "-map", "0:v:0", "-map", "0:a:0",
                            *encoder_video_args(self._encoder, 23),
                            "-c:a", "aac", "-b:a", "192k",
                            "-threads", str(tpt), clip,
                        ]
                    else:
                        cmd = [
                            "ffmpeg", "-y",
                            "-i", path,
                            "-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                            "-vf", vf,
                            "-map", "0:v:0", "-map", "1:a:0",
                            *encoder_video_args(self._encoder, 23),
                            "-c:a", "aac", "-b:a", "192k",
                            "-threads", str(tpt), clip,
                        ]

                proc = subprocess.Popen(
                    cmd,
                    stderr=subprocess.PIPE, stdout=subprocess.DEVNULL,
                    text=True, encoding="utf-8", errors="replace",
                )
                with self._procs_lock:
                    self._ffmpeg_procs.append(proc)
                _, stderr = proc.communicate()
                with self._procs_lock:
                    try:
                        self._ffmpeg_procs.remove(proc)
                    except ValueError:
                        pass

                if proc.returncode != 0 and self._rendering:
                    raise RuntimeError(
                        f"Failed to process '{name}'.\n\nffmpeg output:\n"
                        + stderr[-800:]
                    )

                clips[i] = clip
                with lock:
                    done[0] += 1
                    count = done[0]
                pct = count / n * (75 if has_music else 85)
                self.after(0, lambda p=pct: self._prog_var.set(p))
                self.after(0, lambda c=count, nm=name: self._set_status(
                    f"Encoded {c}/{n}: {nm}"
                ))

            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
                futs = [ex.submit(encode_clip, i, p, d) for i, (p, d) in enumerate(all_inputs)]
                for fut in concurrent.futures.as_completed(futs):
                    if not self._rendering:
                        break
                    fut.result()  # re-raises any exception from encode_clip

            if not self._rendering:
                return

            # ----------------------------------------------------------
            # Phase 2 — concatenate all clips.
            # If transition_type is None, stream-copy (instant, no re-encoding).
            # Otherwise, use xfade filter script and re-encode.
            # ----------------------------------------------------------
            ready_clips = [c for c in clips if c is not None]
            tmp_video = output + ".tmp_video.mp4"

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
                    for clip in ready_clips:
                        safe = clip.replace("\\", "/")
                        f.write(f"file '{safe}'\n")

                concat_cmd = [
                    "ffmpeg", "-y",
                    "-f", "concat", "-safe", "0", "-i", clips_concat_path,
                    "-map", "0",
                    "-c", "copy",
                    tmp_video,
                ]
                self._ffmpeg_proc = subprocess.Popen(
                    concat_cmd,
                    stderr=subprocess.PIPE, stdout=subprocess.DEVNULL,
                    text=True, encoding="utf-8", errors="replace",
                )
                _, stderr = self._ffmpeg_proc.communicate()
                self.after(0, lambda: self._set_busy(False))
                if self._ffmpeg_proc.returncode != 0 and self._rendering:
                    raise RuntimeError(
                        "Failed to concatenate clips.\n\nffmpeg output:\n" + stderr[-800:]
                    )
            else:
                # With transitions (Crossfade or Dip to Black)
                trans_name = "fade" if self.transition_type.get() == "Crossfade" else "fadeblack"

                # Get list of durations for all ready clips to compute offsets
                durs = []
                if title_image:
                    durs.append(title_dur)
                for p in files:
                    if Path(p).suffix.lower() in IMAGE_EXTS:
                        dur_val = photo_dur
                        if self.sync_to_beat.get() and self.music_files:
                            beat_len = 60.0 / getattr(self, "cached_bpm", 120.0)
                            multiples = round(dur_val / beat_len)
                            dur_val = max(1, multiples) * beat_len
                        durs.append(dur_val)
                    else:
                        durs.append(cached_duration(p) or photo_dur)

                # Cap transition duration to at most half of the duration of the shortest clip
                t_dur = self.transition_dur.get()
                if durs:
                    min_dur = min(durs)
                    t_dur = min(t_dur, min_dur / 2.0)

                n = len(ready_clips)
                ps = 75 if has_music else 85
                pe = 85 if has_music else 95

                if n <= 1:
                    # Only one clip — nothing to crossfade; pass it through.
                    self.after(0, lambda: self._set_status("Finalizing video…"))
                    self._encode_xfade_segment(
                        ["clip_00000.mp4"], durs[:1], t_dur, trans_name,
                        tmp_video.replace("\\", "/"), tmpdir,
                        threads=os.cpu_count() or 4,
                    )
                elif n <= TRANSITION_CHUNK:
                    # Small enough for a single xfade graph (smooth progress).
                    self.after(0, lambda k=n: self._set_status(
                        f"Concatenating {k} clips with transitions…"
                    ))
                    filt, out_v, out_a = self._build_xfade_filter(n, durs, t_dur, trans_name)
                    with tempfile.NamedTemporaryFile(
                        mode="w", suffix=".txt", delete=False,
                        encoding="utf-8", newline="\n",
                    ) as sf:
                        filter_script_path = sf.name
                        sf.write(filt)
                    inputs = []
                    for i in range(n):
                        inputs.extend(["-i", f"clip_{i:05d}.mp4"])
                    concat_cmd = [
                        "ffmpeg", "-y", *inputs,
                        "-filter_complex_script", filter_script_path.replace("\\", "/"),
                        "-map", out_v, "-map", out_a,
                        *encoder_video_args(self._encoder, 23),
                        "-c:a", "aac", "-b:a", "192k",
                        tmp_video.replace("\\", "/"),
                    ]
                    self._run_ffmpeg(concat_cmd, total_dur=total_dur,
                                     prog_start=ps, prog_end=pe, cwd=tmpdir)
                else:
                    # Two-level crossfade for large slideshows: a single xfade
                    # graph over hundreds of clips is impractically slow/heavy, so
                    # crossfade within evenly-sized chunks (in parallel), then
                    # crossfade the chunk-segments together. Every boundary stays
                    # a crossfade and no graph is deeper than ~chunk size.
                    # Balance the two levels so neither xfade graph is deep:
                    # ~sqrt(n) segments of ~sqrt(n) clips each. A deep xfade chain
                    # buffers many decoded inputs in RAM, so we also build the
                    # segments sequentially (not in parallel) to cap memory use —
                    # parallel deep chains can exhaust system RAM.
                    J = max(2, round(n ** 0.5))
                    base, rem = divmod(n, J)
                    sizes = [base + 1] * rem + [base] * (J - rem)
                    bounds, start = [], 0
                    for s in sizes:
                        bounds.append((start, start + s))
                        start += s

                    seg_files = [f"seg_{j:03d}.mp4" for j in range(J)]

                    # ---- Level 1: encode each chunk-segment (sequentially) ----
                    # Each segment encode is opaque (no per-frame progress), so
                    # animate a 'working' bar and show a discrete N/J counter.
                    # Probe each segment's ACTUAL duration afterward — the level-2
                    # crossfades are placed from these offsets, and even sub-frame
                    # drift from the computed estimate makes the seams stutter.
                    pmid = ps + 0.5 * (pe - ps)
                    cpu_threads = os.cpu_count() or 4
                    seg_durs: list[float] = []
                    self.after(0, lambda: self._set_busy(True))
                    for j in range(J):
                        if not self._rendering:
                            self.after(0, lambda: self._set_busy(False))
                            return
                        a, b = bounds[j]
                        self.after(0, lambda c=j + 1, jj=J: self._set_status(
                            f"Building transition segment {c}/{jj}…"
                        ))
                        self._encode_xfade_segment(
                            [f"clip_{i:05d}.mp4" for i in range(a, b)],
                            durs[a:b], t_dur, trans_name,
                            seg_files[j], tmpdir, threads=cpu_threads,
                        )
                        actual = ffprobe_duration(os.path.join(tmpdir, seg_files[j]))
                        seg_durs.append(actual or (sum(durs[a:b]) - (b - a - 1) * t_dur))
                    self.after(0, lambda: self._set_busy(False))

                    if not self._rendering:
                        return

                    # ---- Level 2: crossfade the segments together ----
                    self.after(0, lambda jj=J: self._set_status(
                        f"Joining {jj} segments with transitions…"
                    ))
                    filt, out_v, out_a = self._build_xfade_filter(J, seg_durs, t_dur, trans_name)
                    with tempfile.NamedTemporaryFile(
                        mode="w", suffix=".txt", delete=False,
                        encoding="utf-8", newline="\n",
                    ) as sf:
                        filter_script_path = sf.name
                        sf.write(filt)
                    inputs = []
                    for seg in seg_files:
                        inputs.extend(["-i", seg])
                    concat_cmd = [
                        "ffmpeg", "-y", *inputs,
                        "-filter_complex_script", filter_script_path.replace("\\", "/"),
                        "-map", out_v, "-map", out_a,
                        *encoder_video_args(self._encoder, 23),
                        "-c:a", "aac", "-b:a", "192k",
                        tmp_video.replace("\\", "/"),
                    ]
                    self._run_ffmpeg(concat_cmd, total_dur=total_dur,
                                     prog_start=pmid, prog_end=pe, cwd=tmpdir)

            self.after(0, lambda: self._prog_var.set(85 if has_music else 95))

            # ----------------------------------------------------------
            # Phase 3 — mix in audio (only when music files are present)
            # ----------------------------------------------------------
            if has_music:
                audio_path, audio_tmp_to_delete = self._prepare_audio(self.music_files)
                self.after(0, lambda: self._set_status("Mixing audio…"))
                loop_args = ["-stream_loop", "-1"] if self.loop_music.get() else []

                # Check if we should apply ducking
                if self.use_ducking.get() and not self.mute_videos.get():
                    # Duck music [0:a] when video audio [1:a] has sound, then mix them
                    filter_str = "[0:a][1:a]sidechaincompress=threshold=0.05:ratio=20:attack=15:release=1000[music_ducked]; [music_ducked][1:a]amix=inputs=2:duration=first:dropout_transition=2[a]"
                else:
                    # Plain mix
                    filter_str = "[0:a][1:a]amix=inputs=2:duration=first:dropout_transition=2[a]"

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
                if os.path.exists(output):
                    os.remove(output)
                os.rename(tmp_video, output)
                tmp_video = None

        finally:
            if tmpdir:
                shutil.rmtree(tmpdir, ignore_errors=True)
            for p in (clips_concat_path, filter_script_path, audio_tmp_to_delete, tmp_video):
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

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".txt", delete=False,
            encoding="utf-8", newline="\n",
        ) as f:
            alist_path = f.name
            for path in music_files:
                safe = path.replace("\\", "/").replace("'", "'\\''")
                f.write(f"file '{safe}'\n")

        with tempfile.NamedTemporaryFile(suffix=".m4a", delete=False) as _f:
            audio_out = _f.name
        try:
            cmd = [
                "ffmpeg", "-y",
                "-f", "concat", "-safe", "0", "-i", alist_path,
                "-vn", "-c:a", "aac", "-b:a", "192k",
                audio_out,
            ]
            self.after(0, lambda: self._set_busy(True))
            result = subprocess.run(cmd, capture_output=True, timeout=300)
            if result.returncode != 0:
                raise RuntimeError(
                    "Failed to concatenate audio files.\n\n"
                    + result.stderr.decode("utf-8", errors="replace")[-1000:]
                )
        finally:
            self.after(0, lambda: self._set_busy(False))
            if os.path.exists(alist_path):
                os.remove(alist_path)

        return audio_out, audio_out

    def _run_ffmpeg(
        self,
        cmd: list[str],
        total_dur: float,
        prog_start: float,
        prog_end: float,
        cwd: str | None = None,
    ) -> None:
        self._ffmpeg_proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stderr=subprocess.PIPE, stdout=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace",
        )
        stderr_lines: list[str] = []
        assert self._ffmpeg_proc.stderr is not None

        for line in self._ffmpeg_proc.stderr:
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

        self._ffmpeg_proc.wait()
        rc = self._ffmpeg_proc.returncode
        if rc != 0 and self._rendering:
            tail = "".join(stderr_lines[-40:])
            raise RuntimeError(f"ffmpeg exited with code {rc}.\n\nffmpeg output:\n{tail}")

    def _build_xfade_filter(self, n: int, durs: list[float], t_dur: float,
                            trans_name: str) -> tuple[str, str, str]:
        """Build an n-input xfade + acrossfade chain. Returns
        (filter_text, out_video_label, out_audio_label). Input i is referenced as
        [i:v]/[i:a]; offsets accumulate from the per-input durations."""
        lines: list[str] = []
        last_v, last_a = "[0:v]", "[0:a]"
        offset = durs[0] - t_dur
        for i in range(1, n):
            nv, na = f"[v{i-1}]", f"[a{i-1}]"
            lines.append(
                f"{last_v}[{i}:v]xfade=transition={trans_name}:"
                f"duration={t_dur:.3f}:offset={offset:.3f}{nv};"
            )
            lines.append(f"{last_a}[{i}:a]acrossfade=duration={t_dur:.3f}{na};")
            last_v, last_a = nv, na
            offset += durs[i] - t_dur
        return "\n".join(lines), last_v, last_a

    def _encode_xfade_segment(self, input_files: list[str], durs: list[float],
                              t_dur: float, trans_name: str, out_file: str,
                              cwd: str, threads: int) -> None:
        """Crossfade input_files (relative to cwd) into out_file with one bounded
        xfade graph. Runs synchronously, tracks the process for cancellation, and
        raises RuntimeError on ffmpeg failure. A lone input is copied through."""
        n = len(input_files)
        script_path: str | None = None
        if n <= 1:
            cmd = ["ffmpeg", "-y", "-i", input_files[0], "-c", "copy", out_file]
        else:
            filt, out_v, out_a = self._build_xfade_filter(n, durs, t_dur, trans_name)
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".txt", delete=False,
                encoding="utf-8", newline="\n",
            ) as sf:
                script_path = sf.name
                sf.write(filt)
            inputs: list[str] = []
            for f in input_files:
                inputs.extend(["-i", f])
            cmd = [
                "ffmpeg", "-y", *inputs,
                "-filter_complex_script", script_path.replace("\\", "/"),
                "-map", out_v, "-map", out_a,
                # Near-lossless intermediate: these segments are re-encoded again
                # at the level-2 join, so keep this generation visually lossless
                # to avoid softening the final picture.
                *encoder_video_args(self._encoder, 18),
                "-c:a", "aac", "-b:a", "192k",
                "-threads", str(threads), out_file,
            ]
        try:
            proc = subprocess.Popen(
                cmd, cwd=cwd,
                stderr=subprocess.PIPE, stdout=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace",
            )
            with self._procs_lock:
                self._ffmpeg_procs.append(proc)
            _, stderr = proc.communicate()
            with self._procs_lock:
                try:
                    self._ffmpeg_procs.remove(proc)
                except ValueError:
                    pass
            if proc.returncode != 0 and self._rendering:
                raise RuntimeError(
                    "Failed to build transition segment.\n\nffmpeg output:\n"
                    + (stderr or "")[-800:]
                )
        finally:
            if script_path and os.path.exists(script_path):
                try:
                    os.remove(script_path)
                except OSError:
                    pass

    def _on_render_complete(self, error: str | None) -> None:
        was_rendering = self._rendering
        self._rendering = False
        self._set_busy(False)
        self._render_btn.config(state="normal")
        self._cancel_btn.config(state="disabled")

        if error and was_rendering:
            self._set_status("Render failed.")
            messagebox.showerror("Render Failed", error)
        elif was_rendering:
            self._prog_var.set(100)
            self._set_status(f"Done!  Saved to: {self.output_path.get()}")
            messagebox.showinfo("Slideshow Created!",
                                f"Saved to:\n\n{self.output_path.get()}")
