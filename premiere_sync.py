"""Waveform sync adapted from hetpatel-11's audio-sync.ts (MIT, integrations/premiere/NOTICE)."""
import math
from pathlib import Path

import numpy as np

import premiere
import video
from media_jobs import fingerprint

RATE = 4000


def decode(row, start, duration, job):
    cmd = [video.ffmpeg_path(), "-v", "error", "-nostdin", "-ss", str(row["inPoint"]+start),
           "-t", str(duration), "-i", row["path"], "-map", "0:a:0", "-vn", "-ac", "1",
           "-ar", str(RATE), "-f", "f32le", "pipe:1"]
    with video._child(cmd, job.cancel.is_set, binary=True) as (proc, _):
        buf, _ = proc.communicate(timeout=max(30, duration/5))
        job.check()
        if proc.returncode or len(buf) < 4*RATE*(duration-.1):
            raise video.VideoError("Cannot read the selected audio range in " + Path(row["path"]).name)
    return np.frombuffer(buf,dtype="<f4")


def alignment(reference, probe, check=lambda: None):
    """Overlap-save normalized correlation. Bound FFT working memory by the probe length."""
    m = len(probe)
    lags = len(reference)-m+1
    if m < RATE//2 or lags < 1:
        raise video.VideoError("Select at least half a second of overlapping audio.")
    probe = probe.astype(np.float64)
    probe -= probe.mean()
    energy = np.dot(probe,probe)
    if not np.isfinite(energy) or energy < 1e-9:
        raise video.VideoError("The selected audio is silent.")
    size = max(65536, 1 << (4*m-1).bit_length())
    step = size-m+1
    kernel = np.fft.rfft(probe,size).conj()
    scores = np.empty(lags,dtype=np.float32)
    for i in range(0,lags,step):
        check()
        chunk = reference[i:i+size].astype(np.float64)
        n = min(step,lags-i)
        power = np.concatenate(([0.],np.cumsum(chunk*chunk)))
        denom = np.sqrt(np.maximum(0,power[m:m+n]-power[:n])*energy)
        corr = np.fft.irfft(np.fft.rfft(chunk,size)*kernel,size)[:n]
        scores[i:i+n] = np.divide(np.abs(corr),denom,out=np.zeros(n),where=denom>1e-9)
    best = int(np.argmax(scores))
    peak = float(scores[best])
    guard = RATE//2
    other = max(scores[:max(0,best-guard)].max(initial=0),scores[best+guard+1:].max(initial=0))
    ratio = peak/max(float(other),1e-6)
    confidence = min(1.,peak/.5)*max(0.,min(1.,(ratio-1)/.5))
    if not math.isfinite(confidence) or confidence < .65:
        raise video.VideoError("No unique waveform match. Select a clearer section with shared audio.")
    return best/RATE,confidence


def prepare(job):
    job.update(stage="Reading Premiere", stages=["Read", "Match", "Review", "Sync", "Done"],
               detail="Checking selected camera clip and external audio")
    snap = premiere.call("nimbusSyncSelection",timeout=8,stopped=job.cancel.is_set)
    camera, audio = snap["camera"],snap["audio"]
    sources = {row["path"]:fingerprint(row["path"]) for row in (camera,audio)}
    ref,short = sorted((camera,audio),key=lambda r:r["duration"],reverse=True)
    if ref["duration"] > 7200 or short["duration"] < .5:
        raise video.VideoError("Select trims between half a second and two hours.")
    job.update(index=1,stage="Matching",detail="Decoding camera and recorder audio",percent=5)
    # Leave room on either side to match clips of similar length with different start times.
    length = min(30.,max(.5,short["duration"]*.6))
    start = (short["duration"]-length)/2
    probe = decode(short,start,length,job)
    reference = decode(ref,0,ref["duration"],job)
    job.update(percent=50,detail="Comparing waveforms and checking for repeated sounds")
    offset,confidence = alignment(reference,probe,job.check)
    delta = (offset-start) * (1 if ref is camera else -1)
    fps = 254016000000 / float(snap["timebase"])
    target = round((camera["start"]+delta)*fps)/fps
    if target < 0:
        raise video.VideoError("The audio would start before zero. Move the camera clip later and try again.")
    shift = target-audio["start"]
    with job.lock:
        job.check()
        if abs(shift) < .5/fps:
            job.update(state="done",stage="Aligned",index=4,percent=100,detail="Already within half a frame")
            return
        job.plan = dict(snapshot=snap,target=target,sources=sources,can_export=False)
        job.update(state="preview",stage="Review",index=2,percent=0,approve="Sync copy",
                   reviewHint="Original stays intact",label=f"Waveform match · {confidence:.0%} confidence",
                   detail=f"A{audio['track']+1} · Move {Path(audio['path']).name} {abs(shift):.3f} s "
                          + ("later" if shift>0 else "earlier"))


def apply(job):
    plan = job.plan
    for path,identity in plan["sources"].items():
        if fingerprint(path) != identity:
            raise video.VideoError("Media changed. Check sync again.")
    with job.lock:
        job.check()
        job.update(stage="Syncing copy",index=3,committing=True)
    result = premiere.call("nimbusSyncCopy",dict(snapshot=plan["snapshot"],target=plan["target"]),timeout=30)
    if not result or not result.get("verified"):
        raise video.VideoError("Premiere did not verify the sync. Inspect the duplicate.")
    job.update(state="done",index=4,stage="Synced",percent=100,detail=result["name"])
