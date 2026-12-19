"""Background media jobs. Only the UI can approve a grade or undo a completed file."""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

import video


def _tmpdir(**kw):
    try:  # Windows can hold a just-written frame open; cleanup must not raise.
        return tempfile.TemporaryDirectory(ignore_cleanup_errors=True, **kw)
    except TypeError:
        return tempfile.TemporaryDirectory(**kw)


def fingerprint(path):
    stat = os.stat(path)
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


class Job:
    def __init__(self, owner, op, args, text, title):
        self.owner, self.op, self.args = owner, op, dict(args)
        self.ai_review = False
        self.text, self.title = text, title
        self.id = uuid.uuid4().hex
        self.cancel = threading.Event()
        self.lock = threading.RLock()
        self.work = _tmpdir(prefix="nimbus-media-")
        self.folder = Path(self.work.name)
        self.src = self.out = self.plan = None
        self.last_frame = 0
        self.data = dict(type="job", id=self.id, label=video.LABELS.get(op, op.title()),
                         state="queued", stage="Queued", stages=["Preparing", "Rendering", "Saved"],
                         index=0, percent=0, detail="", thumb="", before="", speed="", eta="")

    def update(self, **changes):
        with self.lock:
            self.data.update(changes)
            self.owner.emit("job", self.data.copy())

    def check(self):
        if self.cancel.is_set():
            raise video.VideoError("Cancelled")

    def __call__(self, text):
        self.check()
        m = re.search(r"(\d+)%$", text)
        self.update(stage=text.split("…")[0], percent=int(m[1]) if m else 0)

    def install_model(self):
        import media_tools
        original = self.data.copy()
        media_tools.ensure("whisper-small", self)
        self.check()
        self.update(**original)

    def frame(self, seconds, duration, speed):
        self.check()
        pct = min(99, max(0, int(seconds * 100 / duration)))
        self.update(stage="Rendering", index=len(self.data["stages"]) - 2, percent=pct,
                    speed=f"{speed:.1f}× realtime" if speed > 0 else "",
                    eta=video.fmt_time(max(0, (duration-seconds)/speed)) + " left" if speed > 0 else "")
        path = self.folder / "frame.jpg"
        if path.exists() and path.stat().st_mtime_ns != self.last_frame:
            self.last_frame = path.stat().st_mtime_ns
            self.update(thumb=path.as_uri() + "?t=" + str(self.last_frame))

    def execute(self, resume=False):
        try:
            with self.owner.slot:
                with self.lock:
                    if self.cancel.is_set():
                        return
                    if self.op == "sequence_grade":
                        self.update(state="running", stage="Saving grades" if resume else "Reading Premiere",
                                    detail="Preparing grade files" if resume else "Waiting for the active timeline")
                    else:
                        self.update(state="running", stage="Preparing")
                import media_tools
                if self.op == "premiere_sync":
                    import premiere_sync
                    if resume:
                        premiere_sync.apply(self)
                    else:
                        premiere_sync.prepare(self)
                    return
                if self.op == "premiere_proxies":
                    import premiere_proxies
                    if resume:
                        premiere_proxies.generate(self)
                    else:
                        premiere_proxies.prepare(self)
                    return
                if self.op == "install_tool":
                    self.update(label=str(self.args["name"]),stages=["Download","Checking","Installed"])
                    media_tools.ensure(self.args["name"], self)
                    if self.args["name"] == "ffmpeg":
                        video._enc.clear()
                    self.update(state="done", stage="Installed", percent=100, index=2, speed="", eta="")
                    return
                if self.ai_review and fingerprint(self.src) != self.source_id:
                    raise video.VideoError("Source changed. Make a new preview.")
                multi = self.op in ("scene_grade","sequence_grade")
                if not resume and not self.ai_review and not multi:
                    if self.op == "grade" and (self.args.get("photo") or video.is_photo(self.args.get("file"))):
                        self.src = video.photo_source(self.args.get("file"), self.title)
                        self.args.pop("premiere",None)
                        self.update(label="Photo correction")
                    elif self.args.get("premiere"):
                        import premiere
                        self.clip = premiere.selected_video()
                        self.src = self.clip["mediaPath"]
                    else:
                        self.src = video.source(self.args.get("file"), self.text, self.title)
                    self.source_id = fingerprint(self.src)
                    self.update(detail=os.path.basename(self.src))
                    media_tools.require_ffmpeg(self, color=self.op == "grade")
                    if self.op == "captions" and str(self.args.get("font","")).lower() == "anton":
                        media_tools.ensure("anton", self)
                    self.check()
                    self.update(label="Photo correction" if video.is_photo(self.src) else video.LABELS.get(self.op,self.op.title()), stages=["Preparing", "Rendering", "Saved"], stage="Preparing",
                                detail=os.path.basename(self.src), index=0, speed="", percent=0)
                if multi:
                    import scene_grade
                    if not resume:
                        self.plan = scene_grade.prepare(self)
                        with self.lock:
                            self.check()
                            scene_grade.preview(self,0)
                            self.update(state="preview", stage="Preview", index=2, percent=0,
                                        approve="Grade copy" if self.op == "sequence_grade" else "Render")
                        return
                    result = scene_grade.render(self)
                elif self.op == "grade":
                    import color_grade
                    if not resume:
                        self.plan = color_grade.prepare(self)
                        with self.lock:
                            self.check()
                            self.update(state="preview", stage="Preview", index=2, percent=0,
                                    canExport=self.plan["can_export"] and not self.args.get("export_lut"),
                                    review=bool(self.owner.review) and not self.ai_review,
                                    approve="Export LUT" if self.args.get("export_lut") else
                                            "Apply Lumetri" if self.args.get("premiere") else
                                            "Save PNG" if video.is_photo(self.src) else "Render")
                        return
                    if fingerprint(self.src) != self.source_id:
                        raise video.VideoError("Source changed. Make a new preview.")
                    result = color_grade.render(self)
                elif self.op == "recipe":
                    import edit_recipes
                    result = edit_recipes.run(self)
                else:
                    result = video.run(self.op, dict(self.args, file=self.src), self, self.cancel.is_set)
                with self.lock:
                    self.out = result.get("out") or None
                    detail = result.get("text") or result.get("what", "")
                    if self.out:
                        self.output_id = fingerprint(self.out)
                        self.sidecar = result.get("srt")
                        if self.sidecar:
                            self.sidecar_id = fingerprint(self.sidecar)
                        detail = os.path.basename(self.out) + "  ·  %.1f MB" % (os.path.getsize(self.out)/1e6)
                    self.update(state="done", stage="Saved" if self.out else "Done",
                                detail=detail, output=bool(self.out), sidecar=bool(result.get("srt")), index=len(self.data["stages"])-1,
                                percent=100, speed="", eta="", before="")
        except Exception as e:
            stopped = self.cancel.is_set()
            reason = str(e)[:350]
            if isinstance(e, subprocess.TimeoutExpired):
                reason = f"{self.data['stage']} timed out after {e.timeout:g}s · {self.data['detail']}"
            self.update(state="cancelled" if stopped else "failed", stage="Cancelled" if stopped else "Failed",
                        detail="Original unchanged" if stopped else reason, speed="", eta="")

    @staticmethod
    def unlink(path):
        try:
            os.unlink(path)
        except PermissionError:
            raise video.VideoError("That file is open in another program. Close it and try again.")

    def action(self, what):
        with self.lock:
            state = self.data["state"]
            if what in ("next","previous") and state == "preview" and self.data.get("count"):
                import scene_grade
                scene_grade.preview(self, self.data["shot"]+(1 if what == "next" else -1))
            elif what == "cancel" and not self.data.get("committing") and state in ("queued", "running", "preview"):
                self.cancel.set()
                if state != "running":
                    self.update(state="cancelled", stage="Cancelled", detail="Original unchanged")
                else:
                    self.update(stage="Cancelling…")
            elif what == "review" and state == "preview" and self.data.get("review"):
                self.update(state="queued", stage="Queued", before="", thumb="", review=False)
                self.ai_review = True
                self.args["file"] = self.src
                threading.Thread(target=self.execute, daemon=True).start()
            elif what in ("render", "export") and state == "preview":
                if what == "export":
                    if not self.plan["can_export"]:
                        raise video.VideoError("Render to SDR first before exporting a LUT")
                    self.args["export_lut"] = True
                self.update(state="queued", stage="Queued", before="", index=3)
                threading.Thread(target=self.execute, args=(True,), daemon=True).start()
            elif what == "dismiss" and state in ("done", "failed", "cancelled"):
                self.owner.forget(self)
            elif what in ("open", "folder", "undo") and state == "done" and self.out:
                if fingerprint(self.out) != self.output_id or os.path.islink(self.out):
                    raise video.VideoError("Output changed. Leaving the file untouched.")
                if what == "undo":
                    if os.path.normcase(os.path.realpath(self.out)) == os.path.normcase(os.path.realpath(self.src)):
                        raise video.VideoError("Cannot remove a source file")
                    if self.sidecar and os.path.lexists(self.sidecar):
                        if os.path.islink(self.sidecar) or fingerprint(self.sidecar) != self.sidecar_id:
                            raise video.VideoError("Subtitle file changed. Leaving both files untouched.")
                        self.unlink(self.sidecar)
                    self.unlink(self.out)
                    if video.state["last"] == self.out:
                        video.remember(self.src)
                    self.out = None
                    self.update(stage="Undone", detail="Output deleted · Original unchanged", output=False)
                else:
                    import quick
                    quick.open_path(self.out if what == "open" else os.path.dirname(self.out))
            elif what in ("scopes","stats") and self.plan:
                import quick
                if what == "scopes" and self.data.get("count"):
                    import color_grade
                    folder = self.folder/str(self.data["shot"])
                    color_grade.scopes(color_grade.pixels(folder/"after.png"),folder/"scopes.png")
                    quick.open_path(str(folder/"scopes.png"))
                else:
                    quick.open_path(str(self.folder / ("scopes.png" if what == "scopes" else "measurements.json")))


class Jobs:
    def __init__(self, emit, review=None):
        self.emit, self.review = emit, review
        self.items = {}
        self.lock = threading.Lock()
        self.slot = threading.Semaphore(1)

    def maintenance(self):
        """Only revisit packages the user already has in Nimbus storage."""
        import media_tools
        while True:
            for name in media_tools.TOOLS:
                pointer = media_tools.ROOT/name/"current"
                try:
                    if media_tools.installed(name) and time.time()-pointer.stat().st_mtime >= media_tools.MONTH:
                        self.submit("install_tool", {"name":name})
                except OSError:
                    continue
            time.sleep(86400)

    def submit(self, op, args, text="", title=""):
        with self.lock:
            active = [j for j in self.items.values() if not j.cancel.is_set()
                      and j.data["state"] in ("queued", "running")]
            existing = next((j for j in active if op == j.op and op in ("sequence_grade","premiere_proxies","premiere_sync")
                             and j.plan is None and j.args == args and j.title == title), None)
            if existing is None:
                job = Job(self, op, args, text, title)
                if active:
                    job.data["detail"] = "Waiting for " + active[0].data["label"]
                if op == "sequence_grade":
                    job.data["stages"] = ["Read clips", "Correct", "Preview", "Apply", "Done"]
                self.items[job.id] = job
        # Never hold the collection lock while emitting an update.
        if existing is not None:
            existing.update()
            return existing
        job.update()
        threading.Thread(target=job.execute, daemon=True, name="media-"+job.id[:6]).start()
        return job

    def forget(self, job):
        with self.lock:
            self.items.pop(job.id, None)
        self.emit("job", {"id": job.id, "state": "removed"})
        job.work.cleanup()

    def action(self, what, key):
        with self.lock:
            job = self.items.get(key)
        if job:
            try:
                job.action(what)
            except (OSError, video.VideoError) as e:
                job.update(detail=str(e))

    def active(self):
        with self.lock:
            return any(j.data["state"] in ("preview","queued","running") for j in self.items.values())

    def waiting(self):
        with self.lock:
            return any(j.data["state"] == "preview" for j in self.items.values())

    def approve_only(self, what="render"):
        with self.lock:
            waiting = [j for j in self.items.values() if j.data["state"] == "preview"]
            if any(j.op in ("sequence_grade","premiere_proxies","premiere_sync") for j in waiting):
                return False  # A spoken "go" must never modify a Premiere project.
        if len(waiting) == 1:
            self.action(what, waiting[0].id)
            return True
        return False
