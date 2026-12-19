"""Preview a fixed transform for each edited shot, then render or grade a Premiere copy."""
from __future__ import annotations

import json
import math
import os
import re
import shutil
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from PIL import Image, ImageFilter

import numpy as np

import color_grade as color
import premiere
import video
from media_jobs import fingerprint


def boundaries(job, path, start, end):
    """Find hard cuts in the used range. FFmpeg resets timestamps after input seeking."""
    job.check()
    result = video._run([video.ffmpeg_path(), "-hide_banner", "-nostdin", "-nostats",
                         "-threads","2","-filter_threads","1","-ss", str(start), "-t", str(end-start), "-i", path, "-an",
                         "-vf", "scale=160:-2,scdet=t=11", "-f", "null", "-"],
                        timeout=max(120, (end-start)*2), stopped=job.cancel.is_set)
    if result.returncode:
        raise video.VideoError("Scene detection failed: " + result.stderr[-240:])
    cuts = [start]
    for stamp in re.findall(r"lavfi\.scd\.time:\s*([\d.]+)", result.stderr):
        t = start + float(stamp)
        if cuts[-1]+.35 <= t <= end-.35:
            cuts.append(t)
    return cuts + [end]


WORKERS = min(4,max(1,(os.cpu_count() or 2)//4))


def needs_monitor(tags):
    return any(key in tags.lower() for key in ("smpte2084", "arib-std-b67", "slog3", "hlg", "rec. 2100", *color.CAMERAS))


def inspect_source(job, path):
    job.check()
    identity = fingerprint(path)
    info = video.probe(path, stopped=job.cancel.is_set)
    tags = color.metadata(path, stopped=job.cancel.is_set)
    if not info["has_video"]:
        raise video.VideoError("No video stream in " + os.path.basename(path))
    info["managed"] = needs_monitor(tags)
    if info["managed"] and job.op != "sequence_grade":
        raise video.VideoError("Convert HDR or log footage to SDR first: " + os.path.basename(path))
    return identity, info


def collect(job):
    import media_tools
    snapshot = None
    if job.op == "sequence_grade":
        job.update(stage="Reading Premiere", detail="Waiting for the active timeline")
        snapshot = premiere.call("nimbusGradeTimeline", timeout=10, stopped=job.cancel.is_set)
        clips = premiere.grade_targets(snapshot, job.args)
    else:
        job.src = video.source(job.args.get("file"), job.text, job.title)
        clips = [dict(mediaPath=job.src, start=0, inPoint=0, trackIndex=0, index=0)]
    scan = not snapshot or job.args.get("detect_cuts", False)
    # If Premiere supplies every frame, even machines without a full FFmpeg
    # build can preview camera footage. Only request tools after reading scope.
    monitor_only = not scan and all(needs_monitor(c.get("colorSpace","")) for c in clips if not c.get("skip"))
    if not monitor_only:
        job.update(stage="Checking FFmpeg", detail="Checking video filters")
        media_tools.require_ffmpeg(job,color=not snapshot)
    job.update(label=video.LABELS[job.op], index=0, percent=0, speed="", stage="Checking clips",
               stages=["Find cuts" if scan else "Read clips","Correct","Preview","Apply" if snapshot else "Render","Done"])
    skipped, shots, sources = [], [], {}
    # Inspect each source once. Reused trims share the same cut detection pass.
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        metadata, scans, ranges = {}, {}, []
        for clip in clips:
            job.check()
            path = clip.get("mediaPath") or ""
            reason = clip.get("skip")
            if not reason and (not os.path.isfile(path) or (not monitor_only and not path.lower().endswith(video.VIDEO_EXT))):
                reason = "offline or unsupported source"
            if reason:
                skipped.append(dict(clip=clip, reason=reason))
                continue
            if monitor_only:
                if path not in sources:
                    sources[path] = fingerprint(path), dict(managed=True, duration=clip["outPoint"])
                else:
                    info = sources[path][1]
                    info["duration"] = max(info["duration"],clip["outPoint"])
            elif path not in metadata:
                metadata[path] = pool.submit(inspect_source,job,path)
            ranges.append((clip,path))

        for i,(clip,path) in enumerate(ranges):
            job.check()
            job.update(stage="Checking clips", detail=f"{i+1}/{len(ranges)} · {Path(path).name}")
            if not monitor_only:
                sources[path] = metadata[path].result()
            info = sources[path][1]
            start, end = clip["inPoint"], clip.get("outPoint",info["duration"])
            if not 0 <= start < end <= info["duration"]+.1:
                raise video.VideoError("Source trim outside media duration: " + os.path.basename(path))
            key = path,start,end
            if key not in scans:
                scans[key] = pool.submit(boundaries,job,*key) if scan and end-start > .7 else None

        for i,(clip,path) in enumerate(ranges):
            job.check()
            start = clip["inPoint"]
            end = clip.get("outPoint",sources[path][1]["duration"])
            future = scans[path,start,end]
            if future:
                job.update(stage="Finding cuts", percent=int(100*i/len(ranges)),
                           detail=f"{i+1}/{len(ranges)} · {Path(path).name}")
            cuts = future.result() if future else [start,end]
            for a,b in zip(cuts,cuts[1:]):
                shots.append(dict(path=path,track=clip["trackIndex"],index=clip["index"],
                                  managed=sources[path][1]["managed"] or needs_monitor(clip.get("colorSpace","")),
                                  offset=clip["start"]+(a-start),begin=a,end=b,split=a!=start))
    if not shots:
        reason = skipped[0]["reason"] if skipped else "empty sequence"
        raise video.VideoError(f"No eligible video clips in that scope ({reason}).")
    shots.sort(key=lambda s: (s["offset"],s["track"]))
    return dict(snapshot=snapshot, shots=shots, skipped=skipped, sources=sources, can_export=False)


def sample(job, shot, info):
    """One bounded raw pipe per shot. Seek instead of decoding across long takes."""
    duration = shot["end"]-shot["begin"]
    count = 3 if duration >= .5 else 1
    first = shot["begin"] + (.2*duration if count == 3 else 0.)
    width = min(480,info["width"])
    height = max(2,round(width*info["height"]/info["width"]/2)*2)
    if height > 640:
        width, height = max(2,round(width*640/height)),640
    scale = f"scale={width}:{height}"
    cmd = [video.ffmpeg_path(),"-v","error","-nostdin","-filter_threads","1","-filter_complex_threads","1"]
    if duration <= 6:
        cmd += ["-threads","2","-ss",str(first),"-t",str(shot["end"]-first),"-i",shot["path"],
                "-vf",f"select='gte(t,selected_n*{duration*.3:.8f})',{scale}"]
    else:
        graph = []
        for i in range(3):
            cmd += ["-threads","2","-ss",str(first+i*.3*duration),"-i",shot["path"]]
            graph.append(f"[{i}:v:0]trim=end_frame=1,setpts=PTS-STARTPTS,{scale}[v{i}]")
        cmd += ["-filter_complex",";".join(graph)+";[v0][v1][v2]vstack=inputs=3[out]","-map","[out]"]
    cmd += ["-frames:v",str(count if duration<=6 else 1),"-an","-fps_mode","passthrough",
            "-threads","1","-pix_fmt","rgb24","-f","rawvideo","pipe:1"]
    with video._child(cmd,job.cancel.is_set,binary=True) as (child,err):
        data,_ = child.communicate(timeout=45)
        job.check()
        if child.returncode or not data or len(data) % (width*height*3):
            err.seek(0)
            raise video.VideoError("Cannot sample "+Path(shot["path"]).name+" "+err.read()[-160:])
    frames = np.frombuffer(data,dtype=np.uint8).reshape(-1,height,width,3)
    middle = Image.fromarray(frames[len(frames)//2])
    # Limit statistics to ~100k pixels irrespective of source resolution.
    stride = max(1,math.ceil(math.sqrt(height*width*len(frames)/110000)))
    rgb = np.concatenate(frames[:,::stride,::stride]).astype(np.float32)/255.
    stats = color.measure(rgb)
    # A cast can make every neutral object look saturated. Check whether the
    # brightest regions share the same chromaticity as the near-peak pixels.
    peaks = np.percentile(rgb,99.8,axis=(0,1))
    y = rgb @ color.Y
    whites = np.median(rgb[y >= np.percentile(y,97)],axis=0)
    ratios = whites / np.maximum(peaks,.01)
    if (peaks.min() > .25 and peaks.max() < 1.85*peaks.min() and ratios.min() > .72
            and np.ptp(ratios) < .09 and np.ptp(rgb,axis=2).std() > .025):
        stats["white_point"] = peaks.round(4).tolist()
    return stats,middle


def grade(job, shot, folder, middle):
    stats = shot["before"]
    args = dict(job.args)
    lo, mid, hi = stats["range"]
    # Keep low-key scenes dark. Use a common midtone target for hot, clipped shots.
    if args.get("auto",True) and hi-lo < .16:
        args["auto"] = False
    if args.get("auto",True) and mid > .54 and stats["clipped"] > 1:
        args["exposure"] = float(args.get("exposure",0)) + max(-.55, math.log2(.48/mid))
    n = 33 if args.get("look") or args.get("curve") else 17
    base = color.lattice(n)
    corrected = color.transform(base,args,stats)
    styled = color.look(corrected,str(args.get("look","")).lower())
    strength = color.bounded(args.get("strength",100),0,100)/100
    cube = folder/"grade.cube"
    values = np.clip(corrected+strength*(styled-corrected),0,1)
    color.cube(cube,values,n)
    image = middle.filter(ImageFilter.Color3DLUT(n,values.astype(np.float32).ravel()))
    middle.save(folder/"before.png",compress_level=1)
    image.save(folder/"after.png",compress_level=1)
    shot["after"] = color.measure(np.asarray(image,dtype=np.float32)[::2,::2]/255)
    shot["warning"] = ("Clipped source" if stats["clipped"] > 2 else
                       "Check highlights" if shot["after"]["clipped"] > stats["clipped"]+1 else "")
    # A few Premiere builds expose only numeric Lumetri controls. Fit the
    # neutral midpoint of our transform for a conservative basic correction.
    r,g,b = color.transform(np.array([[.38,.38,.38]]),args,stats)[0]
    shot["controls"] = {
        "Exposure": round(float(np.clip(2*math.log2(max(.01,(r+g+b)/3)/.38),-2,2)),3),
        "Temperature": round(float(np.clip((r-b)*160,-80,80)),2),
        "Tint": round(float(np.clip(((r+b)/2-g)*160,-80,80)),2),
    }


def monitor_frames(job, plan, indices):
    """Sample Premiere's output for log media instead of grading flat camera pixels."""
    for start in range(0,len(indices),4):
        job.check()
        batch = indices[start:start+4]
        frames = []
        for i in batch:
            shot = plan["shots"][i]
            frames.append(dict(track=shot["track"], index=shot["index"],
                               time=shot["offset"]+(shot["end"]-shot["begin"])/2,
                               path=str(job.folder/f"monitor-{i}.png")))
        job.update(stage="Reading Program Monitor", detail=f"{start+1}–{start+len(batch)} of {len(indices)} · Log/HDR")
        premiere.call("nimbusGradeFrames", dict(snapshot=plan["snapshot"], frames=frames),
                      timeout=20, stopped=job.cancel.is_set)
        for frame in frames:
            for attempt in range(21):
                job.check()
                try:
                    with Image.open(frame["path"]) as image:
                        image.verify()
                    break
                except (OSError, SyntaxError):
                    if attempt == 20:
                        raise video.VideoError("No Premiere preview frame. Check the Program Monitor and Rec.709 output.")
                    job.cancel.wait(.1)


def prepare(job):
    sequence = job.op == "sequence_grade"
    if any(job.args.get(k) for k in ("match","lut","input_lut","export_lut")):
        raise video.VideoError("Use a built-in look for multi-shot grades")
    plan = collect(job)
    if sequence:
        count = len({(s["track"], s["index"]) for s in plan["shots"]})
        scope = job.args.get("scope","all")
        label = {"all":"All clips","selected":"Selected clips","selected_one":"Selected clip",
                 "one":"Single clip","playhead":"At playhead","number":"Numbered clip"}[scope]
        if "track" in job.args:
            label += f" · V{job.args['track']}"
        if scope == "number":
            label = "Last clip" if job.args["number"] == -1 else f"Clip {job.args['number']}"
        job.update(label=f"{label} · {count} to grade")
    plan["basic"] = not any(job.args.get(k) for k in ("look","curve","contrast","saturation"))
    shots = plan["shots"]
    managed = [i for i,shot in enumerate(shots) if shot["managed"]]
    if managed:
        if not plan["basic"]:
            raise video.VideoError("Use basic color correction for log/HDR clips on a Rec.709 timeline.")
        monitor_frames(job, plan, managed)
    job.update(stage="Sampling", detail=f"{len(shots)} shots · {Path(shots[0]['path']).name}", percent=0)
    def work(i):
        job.check()
        shot = shots[i]
        folder = job.folder/str(i)
        folder.mkdir()
        if shot["managed"]:
            with Image.open(job.folder/f"monitor-{i}.png") as image:
                image.thumbnail((480,640))
                middle = image.convert("RGB")
            shot["before"] = color.measure(np.asarray(middle,dtype=np.float32)/255)
        else:
            shot["before"],middle = sample(job,shot,plan["sources"][shot["path"]][1])
        grade(job,shot,folder,middle)
        return i

    # Limit parallel decoders so voice and desktop jobs keep CPU time.
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        pending = [pool.submit(work,i) for i in range(len(shots))]
        try:
            for done,future in enumerate(as_completed(pending),1):
                i = future.result()
                job.update(stage="Correcting", index=1, percent=int(done*100/len(shots)),
                           detail=f"{done} of {len(shots)} shots · {Path(shots[i]['path']).name}",
                           thumb=(job.folder/str(i)/"after.png").as_uri())
        finally:
            for future in pending:
                future.cancel()
    (job.folder/"measurements.json").write_text(json.dumps(
        dict(shots=shots,skipped=plan["skipped"]),indent=2),encoding="utf-8")
    return plan


def preview(job, index):
    shots = job.plan["shots"]
    index %= len(shots)
    shot = shots[index]
    folder = job.folder/str(index)
    skipped = len(job.plan["skipped"])
    location = f"V{shot['track']+1} · {shot['offset']:.2f}s"
    detail = f"{location} · {Path(shot['path']).name}"
    if shot["managed"]:
        detail = "Program Monitor · Basic Lumetri · " + detail
    if shot["warning"]:
        detail = shot["warning"] + " · " + detail
    if skipped:
        detail = f"{skipped} skipped · " + detail
    job.update(shot=index, count=len(shots), basic=job.plan["basic"], before=(folder/"before.png").as_uri(),
               thumb=(folder/"after.png").as_uri(), detail=detail)


def render(job):
    plan = job.plan
    for path,(identity,_) in plan["sources"].items():
        if fingerprint(path) != identity:
            raise video.VideoError("Media changed. Preview the sequence again.")
    shots = plan["shots"]
    if plan["snapshot"]:
        # The panel checks the snapshot in the same call that creates the copy.
        library = color.LIBRARY/("Sequence-"+job.id)
        library.mkdir(parents=True)
        actions = []
        for i,shot in enumerate(shots):
            job.check()
            dest = library/f"Shot-{i+1:04}.cube"
            shutil.copyfile(job.folder/str(i)/"grade.cube",dest)
            actions.append(dict(track=shot["track"], index=shot["index"], offset=shot["offset"],
                                split=shot["split"], managed=shot["managed"], lut=str(dest), controls=shot["controls"]))
        shutil.copyfile(job.folder/"measurements.json",library/"measurements.json")
        with job.lock:
            job.check()
            job.update(stage="Applying to copy", committing=True, index=3)
        result = premiere.call("nimbusGradeCopy", dict(snapshot=plan["snapshot"], actions=actions, scope=job.args.get("scope","all"),
                               basicOnlyAllowed=plan["basic"]), timeout=180)
        if not result or result.get("applied") != len(shots):
            raise video.VideoError("Premiere did not confirm every shot. Inspect the copy.")
        return {"what": f"{result['name']} · {len(shots)} shots · {result['basic']} using basic controls · {len(plan['skipped'])} skipped"}
    job.check()
    duration = plan["sources"][job.src][1]["duration"]
    filters = []
    for i,shot in enumerate(shots):
        enable = f"gte(t,{shot['begin']})"
        if i < len(shots)-1:
            enable += f"*lt(t,{shot['end']})"
        filters.append(color.lut_filter(job.folder/str(i)/"grade.cube").replace("tetrahedral","trilinear")+":enable='"+enable+"'")
    script = job.folder/"shots.txt"
    script.write_text("[0:v:0]"+",".join(filters)+"[graded]",encoding="utf-8")
    out = video.out_path(job.src,"scene graded",".mp4")
    video.ffmpeg(["-i",job.src,"-filter_complex_script",str(script),"-map","[graded]","-map","0:a:0?",
                  *video.video_codec(),*video.COMMON_OUT,*video.AUDIO_OUT,out],
                 duration,job,job.cancel.is_set,"Grading scenes")
    return video._finish(out,job.src,"Graded scenes")
