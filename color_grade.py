"""Measure a representative SDR frame, bake deterministic creative adjustments into a 3D LUT."""
from __future__ import annotations

import json
import math
import shutil
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

import video

LIBRARY = Path(video.user_folder("Videos")) / "Nimbus" / "LUTs"  # winfix-r2:onedrive
LOOKS = ("teal-orange", "warm", "cool", "film fade", "bleach bypass", "b&w", "matte")
CAMERAS = {"s-log3": "Sony", "apple log": "Apple", "d-log": "DJI", "v-log": "Panasonic",
           "f-log": "Fuji", "blackmagic": "Blackmagic"}
GUIDE = """You are a colorist reviewing the same shot before and after the proposed grade.
Correct exposure and neutral balance first. Then judge the look. Preserve skin hues and textured
whites and blacks. Return a JSON object containing only numeric adjustments to the current grade:
exposure (stops -0.4..0.4), temperature (-0.2..0.2), tint (-0.2..0.2), contrast and saturation
(additive -0.15..0.15). Return {} if satisfied. Never issue tools or desktop actions."""
Y = np.array([.2126, .7152, .0722])


def bounded(value, low, high):
    n = float(value)
    if not math.isfinite(n):
        raise video.VideoError("Invalid grade value")
    return max(low, min(high, n))


def pixels(path):
    with Image.open(path) as im:
        return np.asarray(im.convert("RGB"), dtype=float) / 255


def measure(rgb):
    luma = rgb @ Y
    chroma = np.ptp(rgb, axis=-1)
    gray = rgb[(chroma < .105) & (luma > .14) & (luma < .9)]
    cast = gray.mean(0) if len(gray) > 50 else np.zeros(3)
    skin = ((rgb[..., 0] > rgb[..., 1]) & (rgb[..., 1] > rgb[..., 2]) &
            (chroma > .08) & (chroma < .48) & (luma > .18) & (luma < .9))
    # Treat channel peaks as a possible white point only when they occur together.
    # Otherwise a single saturated object (e.g. a red sign) can tint the whole scene.
    peaks = np.percentile(rgb, 99.8, axis=(0,1))
    bright = rgb[luma >= np.percentile(luma,98)]
    white = np.median(bright,axis=0)
    plausible = (peaks.min() > .25 and peaks.max() < 1.85 * peaks.min()
                 and np.all(white > .9 * peaks) and chroma.std() > .025)
    return dict(range=np.percentile(luma, [1, 50, 99]).round(4).tolist(),
                white_point=peaks.round(4).tolist() if plausible else None,
                shadows=round(100*float((luma < .012).mean()), 2),
                highlights=round(100*float((luma > .988).mean()), 2),
                clipped=round(100*float((rgb.max(-1) >= .999).mean()), 2),
                saturation=round(float(chroma.mean()), 4),
                cast=(cast-cast.mean()).round(4).tolist(),
                skin_like=round(100*float(skin.mean()), 2))


def scopes(rgb, path):
    h, w = rgb.shape[:2]
    luma = rgb @ Y
    def density(x, y):
        bins = np.histogram2d(y.ravel(), x.ravel(), bins=384, range=[[0,1],[0,1]])[0]
        v = np.clip(np.log1p(bins)/4, 0, 1)[::-1]
        return Image.fromarray((v[..., None]*[94,225,205]+[12,16,26]).astype("uint8"))
    im = Image.new("RGB", (824,448), "#101421")
    im.paste(density(np.broadcast_to(np.linspace(0,1,w), (h,w)), luma), (16,44))
    im.paste(density(.5+(rgb[...,2]-luma)/1.8556, .5+(rgb[...,0]-luma)/1.5748), (424,44))
    d = ImageDraw.Draw(im)
    d.text((16,16), "LUMA WAVEFORM", fill="white")
    d.text((424,16), "Cb / Cr VECTOR SCOPE", fill="white")
    for i in range(5):
        d.line((16,44+96*i,400,44+96*i), fill="#465370")
    d.ellipse((424,44,808,428), outline="#526080")
    d.line((616,44,616,428), fill="#526080")
    d.line((424,236,808,236), fill="#526080")
    im.save(path)


def transform(rgb, args, stats, reference=None):
    lo, mid, hi = stats["range"]
    auto = args.get("auto", True)
    correction = np.ones(3)
    contrast = 1.
    if auto:
        white = stats.get("white_point")
        if white and hi-lo > .32:
            # Preserve near-neutral whites. Limit compensation in genuinely low-key scenes.
            peaks = np.array(white)
            balanced = peaks.mean()/peaks if np.ptp(peaks) > .035 else np.ones(3)
            gain = min(1.8, .99/max(peaks*balanced), max(1., .49/max(mid,.12)))
            correction = balanced * gain
        else:
            correction *= np.clip(.46/max(mid, .12), .76, min(1.5, .99/max(hi, .4)))
            correction *= np.clip(1-np.array(stats["cast"])*1.2, .91, 1.09)
            if lo > .04:
                contrast = np.clip(.78/max(.25, hi-lo), 1., 1.16)
    temp = bounded(args.get("temperature",0),-1,1)
    tint = bounded(args.get("tint",0),-1,1)
    x = rgb * correction * [1+.18*temp+.05*tint, 1-.15*tint, 1-.18*temp+.05*tint]
    x *= 2**bounded(args.get("exposure",0),-3,3)
    x = (x-.45)*contrast*bounded(args.get("contrast",1),0,3)+.45
    y = (x @ Y)[...,None]
    x = y+(x-y)*bounded(args.get("saturation",1),0,3)
    if args.get("curve"):
        curve = np.array(args["curve"], dtype=float)
        if curve.ndim != 1 or not 2 <= len(curve) <= 64 or not np.isfinite(curve).all():
            raise video.VideoError("Curve needs 2 to 64 evenly spaced output levels")
        x = np.interp(x, np.linspace(0,1,len(curve)), np.clip(curve,0,1))
    if reference is not None:
        src, ref = reference
        for i in range(3):
            a, b = np.percentile(src[...,i],[5,50,95]), np.percentile(ref[...,i],[5,50,95])
            x[...,i] = .25*x[...,i] + .75*np.interp(x[...,i], [0,*np.clip(a,.001,.999),1], [0,*b,1])
    return np.clip(x,0,1)


def look(rgb, name):
    y = (rgb @ Y)[...,None]
    if name == "teal-orange":
        return rgb + np.maximum(0,.55-y)*[-.19,.09,.16] + np.maximum(0,y-.38)*[.17,.04,-.14]
    if name in ("warm","cool"):
        return rgb + y*(1-y)*np.array([.28,.045,-.27])*(1 if name=="warm" else -1)
    if name == "film fade":
        return rgb*[.91,.88,.84]+[.07,.06,.08]
    if name == "bleach bypass":
        return (rgb*.45 + y*.55 - .5)*1.34+.5
    if name == "b&w":
        return np.broadcast_to(y,rgb.shape)
    if name == "matte":
        return rgb*.77+.115
    if name:
        raise video.VideoError("Unknown look. Choose " + ", ".join(LOOKS))
    return rgb


def lattice(n):
    return np.indices((n,n,n))[::-1].reshape(3,-1).T.astype(float)/(n-1)


def cube(path, values, n):
    with open(path,"w",encoding="ascii") as f:
        f.write(f'LUT_3D_SIZE {n}\n')
        np.savetxt(f,np.clip(values,0,1),fmt="%.6f")


def lut_filter(path):
    return "lut3d=file=" + video._filter_path(str(path)) + ":interp=tetrahedral"


def apply_external(values, path, folder):
    source = Path(path).expanduser()
    if not source.is_absolute():
        source = LIBRARY/source
        if not source.resolve().is_relative_to(LIBRARY.resolve()):
            raise video.VideoError("Choose a LUT inside the library")
    if source.suffix.lower() not in (".cube",".3dl") or not source.is_file():
        raise video.VideoError("Select a .cube or .3dl file")
    local = folder/("external"+source.suffix.lower())
    shutil.copyfile(source, local)
    data = np.rint(np.clip(values,0,1)*65535).astype("<u2").tobytes()
    n = round(len(values)**(1/3))
    p = subprocess.run([video.ffmpeg_path(), "-v","error","-f","rawvideo","-pix_fmt","rgb48le",
                        "-s",f"{n*n}x{n}","-i","pipe:0","-vf",lut_filter(local),"-pix_fmt","rgb48le",
                        "-f","rawvideo","pipe:1"],input=data,capture_output=True,timeout=20,creationflags=video.NO_WINDOW)
    if p.returncode or len(p.stdout)!=len(data):
        raise video.VideoError("Invalid LUT: "+p.stderr.decode(errors="replace")[-180:])
    return np.frombuffer(p.stdout,"<u2").reshape(-1,3)/65535


def metadata(src, stopped=None):
    exe = shutil.which("ffprobe")
    if exe:
        r = video._run([exe,"-v","error","-select_streams","v:0","-show_entries",
                        "stream=color_transfer,color_primaries,color_space:stream_tags:format_tags","-of","json",src],10,stopped=stopped)
        if r.returncode == 0:
            return r.stdout.lower()
    return video._run([video.ffmpeg_path(),"-hide_banner","-i",src],10,stopped=stopped).stderr.lower()


def prepare(job):
    folder, args = job.folder, dict(job.args)
    job.update(stages=["Analysing","Correcting","Preview","Rendering","Saved"],stage="Analysing")
    if video.is_photo(job.src):
        with Image.open(job.src) as image:
            if getattr(image,"is_animated",False):
                raise video.VideoError("Choose a single still photo")
            info = dict(has_video=True,duration=0)
    else:
        info = video.probe(job.src)
    if not info["has_video"]:
        raise video.VideoError("Select a video clip to grade")
    tags = metadata(job.src)
    transfer = str(args.get("input","auto")).lower()
    if transfer == "auto":
        transfer = "pq" if "smpte2084" in tags else "hlg" if "arib-std-b67" in tags else next(
            (k for k in CAMERAS if k in tags), "sdr")
    if transfer not in ("sdr","hlg","pq",*CAMERAS):
        raise video.VideoError("Unsupported input color profile")
    pre = gpu = ""
    if transfer in ("pq","hlg"):
        if args.get("premiere") or args.get("export_lut"):
            raise video.VideoError("Tone-map to SDR first. A creative LUT alone cannot reproduce HDR tone mapping.")
        tr = "smpte2084" if transfer=="pq" else "arib-std-b67"
        tags = f"setparams=color_primaries=bt2020:color_trc={tr}:colorspace=bt2020nc,"
        pre = tags + ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
                      "tonemap=tonemap=mobius:desat=2,zscale=t=bt709:m=bt709:r=tv,format=yuv420p,")
        gpu = tags + ("format=p010,hwupload,tonemap_opencl=tonemap=mobius:t=bt709:m=bt709:p=bt709:"
                      "format=nv12,hwdownload,format=nv12,format=yuv420p,")
    if transfer in CAMERAS and not args.get("input_lut"):
        LIBRARY.mkdir(parents=True,exist_ok=True)
        raise video.VideoError(f"Choose the official {CAMERAS[transfer]} {transfer} conversion LUT for this camera in {LIBRARY}")
    at = min(info["duration"]*.45, max(0,info["duration"]-.2))
    if hasattr(job, "clip"):
        at = (job.clip["inPoint"]+job.clip["outPoint"])/2
    before = folder/"before.png"
    after = folder/"after.png"
    dest = folder/"grade.cube"
    if gpu:
        try:
            video.still(job.src,folder/"gpu.png",at,gpu.rstrip(","))
            pre = gpu
        except (video.VideoError,subprocess.TimeoutExpired):
            pass
    normalized = pre
    base = lattice(33)
    if args.get("input_lut"):
        base = apply_external(base, args["input_lut"], folder)
        cube(folder/"input.cube",base,33)
        pre += lut_filter(folder/"input.cube")+","
    video.still(job.src,before,at,normalized.rstrip(","))
    if args.get("input_lut"):
        video.still(job.src,folder/"corrected.png",at,pre.rstrip(","))
        rgb = pixels(folder/"corrected.png")
    else:
        rgb = pixels(before)
    stats = measure(rgb)
    target = None
    if args.get("match"):
        ref = Path(args["match"]).expanduser()
        if not ref.is_file() or ref.suffix.lower() not in (*video.VIDEO_EXT,".jpg",".jpeg",".png",".webp"):
            raise video.VideoError("Choose a local reference image or clip")
        when = video.probe(str(ref))["duration"]*.45 if video.is_media(str(ref)) else 0
        video.still(ref,folder/"reference.png",when)
        target = (rgb, pixels(folder/"reference.png"))
    job.check()
    job.update(index=1,stage="Correcting",thumb=before.as_uri(),percent=0)
    n = 33
    strength = bounded(args.get("strength",100),0,100)/100
    review_failed = False
    for iteration in range(3):
        job.check()
        corrected = transform(base,args,stats,target)
        style = look(corrected,str(args.get("look","")).lower())
        if args.get("lut"):
            style = apply_external(style,args["lut"],folder)
        cube(dest,corrected+(style-corrected)*strength,n)
        vf = normalized+lut_filter(dest)
        video.still(job.src,after,at,vf)
        result = pixels(after)
        output = measure(result)
        if iteration==2 or not job.owner.review or not job.ai_review:
            break
        job.update(stage="Reviewing with AI", percent=0)
        try:
            adjustment = job.owner.review(before,after,stats,output,job.text)
            if not isinstance(adjustment,dict):
                raise ValueError("Invalid AI response")
        except Exception:
            # The local grade remains available even if a provider times out or is offline.
            job.check()
            review_failed = True
            break
        changed = False
        for key, limit in [("exposure",.4),("temperature",.2),("tint",.2),("contrast",.15),("saturation",.15)]:
            if adjustment.get(key):
                args[key] = float(args.get(key,1 if key in ("contrast","saturation") else 0))+bounded(adjustment[key],-limit,limit)
                changed = True
        if not changed:
            break
    scopes(result,folder/"scopes.png")
    (folder/"measurements.json").write_text(json.dumps(dict(before=stats,after=output),indent=2),encoding="utf-8")
    desc = ("AI review unavailable · " if review_failed else "") + transfer.upper()
    if transfer=="sdr" and stats["range"][2]-stats["range"][0]<.42:
        desc += " · flat, check log profile"
    job.update(before=before.as_uri(),thumb=after.as_uri(),
               detail=f"{desc}   ·   Shadows {output['shadows']}%   ·   Highlights {output['highlights']}%   ·   Skin-like {output['skin_like']}%")
    return dict(vf=vf,info=info,cube=dest,can_export=transfer not in ("pq","hlg"))


def render(job):
    src, plan = job.src, job.plan
    if job.args.get("export_lut"):
        out = video.out_path(src,"grade",".cube")
        with open(out,"xb") as f:
            f.write(plan["cube"].read_bytes())
        return {"out":out}
    if job.args.get("premiere"):
        import premiere
        LIBRARY.mkdir(parents=True,exist_ok=True)
        path = LIBRARY / ("Nimbus-"+job.id+".cube")
        shutil.copyfile(plan["cube"],path)
        premiere.apply_grade(job.clip,path)
        return {"what":"Applied to Lumetri · Undo in Premiere"}
    if video.is_photo(src):
        out = video.out_path(src,"corrected",".png")
        path = job.folder/"render.png"
        video.still(src,path,0,plan["vf"],width=None)
        job.check()
        video._publish(path,out)
        return {"out":out}
    out = video.out_path(src,"graded",".mp4")
    device = ["-init_hw_device","opencl=ocl:0.0","-filter_hw_device","ocl"] if "tonemap_opencl=" in plan["vf"] else []
    video.ffmpeg([*device,"-i",src,"-map","0:v:0","-map","0:a:0?","-vf",plan["vf"],*video.video_codec(),
                  *video.COMMON_OUT,*video.AUDIO_OUT,"-color_primaries","bt709","-color_trc","bt709","-colorspace","bt709",out],
                 plan["info"]["duration"],job,job.cancel.is_set,"Grading")
    return video._finish(out,src,"Graded")
