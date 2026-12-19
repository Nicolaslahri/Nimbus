"""Single-source edit decisions shared by the encoder, speech check and XML writer."""
from pathlib import Path
from xml.etree import ElementTree as ET

import video


def ranges(args, info):
    duration = info["duration"]
    if not any(k in args for k in ("start", "end", "cut_type")):
        return [(0, duration)], [(0, duration)]
    start, end = (video.seconds(args.get(k)) for k in ("start", "end"))
    kind = str(args.get("cut_type", "straight")).upper()
    if kind not in ("J", "L", "STRAIGHT"):
        raise video.VideoError("Choose a straight, J or L cut")
    shift = {"J": -1, "L": 1, "STRAIGHT": 0}[kind] * abs(float(args.get("offset", .35)))
    if shift and not info["has_audio"]:
        raise video.VideoError("A split edit needs an audio track")
    if not (0 < start < end < duration and 0 < start+shift < end+shift < duration):
        raise video.VideoError("Choose a cut inside the clip with room for the audio offset")
    return [(0, start), (end, duration)], [(0, start+shift), (end+shift, duration)]


def project(src, info, tracks):
    """FCP 7 interchange XML. Source references stay linked to the original file."""
    root = ET.Element("xmeml", version="5")
    seq = ET.SubElement(root, "sequence", id="sequence-1")
    fps = info["fps"] or 30
    def add(parent, tag, value):
        ET.SubElement(parent, tag).text = str(value)
    def rate(node):
        r = ET.SubElement(node, "rate")
        add(r, "timebase", round(fps))
        add(r, "ntsc", "TRUE" if abs(fps-round(fps)*1000/1001) < .01 else "FALSE")
    path = Path(src).resolve()
    add(seq, "name", path.stem + " · Nimbus")
    add(seq, "duration", sum(round(e*fps)-round(s*fps) for s,e in tracks["video"]))
    rate(seq)
    media = ET.SubElement(seq, "media")
    for kind, sections in tracks.items():
        stream = ET.SubElement(media, kind)
        if kind == "video":
            sample = ET.SubElement(ET.SubElement(stream, "format"), "samplecharacteristics")
            rate(sample)
            for k in ("width", "height"):
                add(sample, k, info[k])
        track = ET.SubElement(stream, "track")
        head = 0
        for i, (s,e) in enumerate(sections):
            clip = ET.SubElement(track, "clipitem", id=f"{kind}-{i}")
            add(clip, "name", path.name)
            rate(clip)
            start, end = round(s*fps), round(e*fps)
            for k,v in (("start",head),("end",head+end-start),("in",start),("out",end)):
                add(clip, k, v)
            head += end-start
            file = ET.SubElement(clip, "file", id="file-1")
            if kind == "video" and i == 0:
                add(file, "name", path.name)
                add(file, "pathurl", path.as_uri())
                rate(file)
                add(file, "duration", round(info["duration"]*fps))
                source = ET.SubElement(file, "media")
                for channel in tracks:
                    ET.SubElement(source, channel)
            ref = ET.SubElement(clip, "sourcetrack")
            add(ref, "mediatype", kind)
            add(ref, "trackindex", 1)
    out = video.out_path(src, "timeline", ".xml")
    ET.indent(root)
    with open(out, "xb") as f:
        ET.ElementTree(root).write(f, encoding="utf-8", xml_declaration=True)
    return {"out": out}


def effects(job, info, duration):
    args = job.args
    w,h = info["width"], info["height"]
    filters = []
    if args.get("zoom"):
        fps = info["fps"] or 30
        phase = f"min(on/{max(1,duration*fps-1)},1)"
        z = {"push-in": "1+0.15*"+phase, "pull-out": "1.15-0.15*"+phase,
             "punch-in": "1.24"}.get(args["zoom"])
        if not z:
            raise video.VideoError("Choose push-in, pull-out or punch-in")
        filters.append(f"zoompan=z='{z}':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d=1:s={w}x{h}:fps={fps}")
    end = duration * .75 if duration < 8 else duration-2
    if args.get("end_card"):
        filters.append(f"drawbox=color=black@0.72:t=fill:enable='gte(t,{end})'")
    events = []
    for key,align,start,stop in (("hook",8,0,min(2.5,end)), ("name",1,.25,min(4,end)), ("end_card",5,end,duration)):
        if args.get(key):
            text = video._ass_text(" ".join(str(args[key]).splitlines()))
            size = round(min(w,h)*(.065 if key == "name" else .09))
            style = fr"{'{'}\an{align}\fs{size}\fad(140,180){'}'}"
            events.append(f"Dialogue: 0,{video._ass_time(start)},{video._ass_time(stop)},Cap,,0,0,0,,{style}{text}")
    if events:
        path = job.folder/"titles.ass"
        path.write_text(video.build_ass([],w,h,"white")+"\n".join(events)+"\n", encoding="utf-8")
        filters.append("ass="+video._filter_path(str(path)))
    return ",".join(filters)


def run(job):
    src, args = job.src, job.args
    info = video.probe(src)
    if not info["has_video"]:
        raise video.VideoError("Select a video for this recipe")
    picture, sound = ranges(args, info)
    tracks = {"video": picture}
    if info["has_audio"]:
        tracks["audio"] = sound
    if args.get("cut_check"):
        if len(sound) != 2:
            raise video.VideoError("Specify the start and end of the section to check")
        words = video.transcribe(src,job,job.cancel.is_set)
        hits = [f"{t:.2f}s · {word['w']}" for t in (sound[0][1],sound[1][0])
                for word in words if word["s"] < t < word["e"]]
        return {"text": "Possible clipped words · "+", ".join(hits) if hits else
                "No words cross the audio cuts" if words else "No speech detected"}
    if args.get("project"):
        if any(args.get(k) for k in ("zoom","hook","name","end_card")):
            raise video.VideoError("XML carries cuts only. Render titles and zooms separately.")
        return project(src, info, tracks)
    duration = sum(e-s for s,e in picture)
    vf = effects(job, info, duration)
    graph, maps = [], []
    for kind, sections in tracks.items():
        ch = kind[0]
        prefix = "a" if ch == "a" else ""
        for i,(s,e) in enumerate(sections):
            graph.append(f"[0:{ch}:0]{prefix}trim=start={s}:end={e},{prefix}setpts=PTS-STARTPTS[{ch}{i}]")
        inputs = "".join(f"[{ch}{i}]" for i in range(len(sections)))
        concat = f"concat=n={len(sections)}:v={int(ch=='v')}:a={int(ch=='a')}"
        graph.append(inputs+concat+(","+vf if vf and ch=="v" else "")+f"[{ch}out]")
        maps.extend(["-map",f"[{ch}out]"])
    out = video.out_path(src, "edited", ".mp4")
    video.ffmpeg(["-i",src,"-filter_complex",";".join(graph),*maps,*video.video_codec(),
                  *video.COMMON_OUT,*video.AUDIO_OUT,out],duration,job,job.cancel.is_set,"Editing")
    return video._finish(out,src,"Edited")
