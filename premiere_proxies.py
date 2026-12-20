"""Background proxy generation for distinct Premiere timeline sources."""
import hashlib
from pathlib import Path
import shutil

import premiere
import video
from media_jobs import fingerprint

ROOT = Path(video.user_folder("Videos")) / "Nimbus" / "Nimbus Proxies"  # winfix-r2:onedrive
STAGES = ["Check", "Review", "Encode", "Attach", "Done"]


def inventory(job):
    scope = job.args.get("scope", "selected")
    if scope not in ("selected", "one", "all"):
        raise video.VideoError("Choose one clip, selected clips or the full sequence.")
    return premiere.call("nimbusProxyInventory", {"scope":scope}, timeout=15, stopped=job.cancel.is_set)


def prepare(job):
    job.update(stage="Checking sources", stages=STAGES, detail="Reading Premiere proxy links")
    data = inventory(job)
    paths = {}
    links = []
    for row in data["items"]:
        job.check()
        if row["status"] != "missing" or not row["path"].lower().endswith(video.VIDEO_EXT + (".mxf",)):
            continue
        path = row["path"]
        if path not in paths:
            paths[path] = fingerprint(path)
        links.append(dict(id=row["id"],path=path))
    with job.lock:
        job.check()
        if not links:
            job.update(state="done",stage="No eligible sources",detail=premiere._proxy_summary(data),
                       percent=100,index=4)
            return
        job.plan = dict(snapshot=data,paths=paths,links=links,can_export=False)
        skipped = len(data["items"])-len(links)
        first = Path(next(iter(paths))).name
        job.update(state="preview",stage="Review",index=1,reviewHint="Originals stay in place",approve="Create & attach",
                   label=f"ProRes Proxy · {len(paths)} files · {skipped} skipped",
                   detail=f"Up to 1280 px · Links affect every use in this project · {first}")


def _probe(path, job):
    info = video.probe(path,stopped=job.cancel.is_set,stream_details=True)
    if not info["has_video"] or not info["fps"] or info["video_streams"] != 1 or not info["audio_known"]:
        raise video.VideoError("Cannot verify streams for " + Path(path).name)
    return info


def _verify(src, out):
    if (src["fps"] != out["fps"] or abs(src["duration"]-out["duration"]) > 1/src["fps"]+.011
            or src["audio_layouts"] != out["audio_layouts"] or out["video_codec"] != "prores"
            or max(out["width"],out["height"]) > 1280):
        raise video.VideoError("Proxy timing, video or audio mismatch for " + Path(src["path"]).name)


class _Progress:
    def __init__(self,job,index,total):
        self.job, self.index, self.total = job,index,total

    def frame(self,seconds,duration,speed):
        pct = min(99,int(100*(self.index+min(1,seconds/duration))/self.total))
        self.job.update(percent=pct,speed=f"{speed:.1f}× realtime" if speed else "")


def generate(job):
    generated = {}
    try:
        _encode_and_attach(job,generated)
    finally:
        # A lost reply can mean Premiere has already linked the files. Once
        # dispatch starts, leave them in place even if readback fails.
        if not job.data.get("committing"):
            for path,identity in generated.values():
                try:
                    if fingerprint(path) == identity:
                        Path(path).unlink()
                except OSError:
                    pass


def _encode_and_attach(job,outputs):
    plan = job.plan
    current = inventory(job)
    if any(current[key] != plan["snapshot"][key] for key in ("id","project","items")):
        raise video.VideoError("Premiere state changed. Review the proxy request again.")
    ROOT.mkdir(parents=True,exist_ok=True)
    for index,(path,identity) in enumerate(plan["paths"].items()):
        job.check()
        if fingerprint(path) != identity:
            raise video.VideoError("Source changed. Review proxies again.")
        name = hashlib.sha256((job.id + path).encode()).hexdigest()[:24] + "_Proxy.mov"
        dest = ROOT/name
        total = len(plan["paths"])
        job.update(stage="Encoding", index=2, detail=f"{index+1}/{total} · {Path(path).name}")
        src = _probe(path,job)
        # Allow headroom for ProRes Proxy and PCM. Never replace a previous encode.
        if shutil.disk_usage(ROOT).free < src["duration"]*8_000_000 + 100_000_000:
            raise video.VideoError("Insufficient free space in " + str(ROOT))
        scale = "scale=w='min(1280,iw)':h='min(1280,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2"
        video.ffmpeg(["-i",path,"-map","0:v:0","-map","0:a?","-vf",scale,
                      "-fps_mode","passthrough","-c:v","prores_ks","-profile:v","0",
                      "-pix_fmt","yuv422p10le","-threads:v","4","-c:a","pcm_s24le",str(dest)],
                     src["duration"],_Progress(job,index,total),job.cancel.is_set)
        outputs[path] = str(dest),fingerprint(dest)
        _verify(src,_probe(str(dest),job))
    links = []
    for row in plan["links"]:
        path = row["path"]
        dest,identity = outputs[path]
        if fingerprint(path) != plan["paths"][path] or fingerprint(dest) != identity:
            raise video.VideoError("Source or proxy changed during encoding. No links made.")
        links.append(dict(row,proxy=dest))
    with job.lock:
        job.check()
        job.update(stage="Attaching",index=3,committing=True,speed="",detail="Verifying Premiere links")
    data = plan["snapshot"]
    result = premiere.call("nimbusAttachGenerated",dict(id=data["id"],project=data["project"],
                           scope=job.args.get("scope","selected"),links=links),timeout=60)
    if not result or result.get("attached") != len(links):
        raise video.VideoError("Premiere did not confirm all links. Check proxy status.")
    job.update(state="done",stage="Attached",index=4,percent=100,
               detail=f"{len(links)} links verified · Say “enable proxies” for playback")
