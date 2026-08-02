"""
render_webhook.py — Creatomate replacement, exposed as a webhook.

POST /render
Body (JSON): either
  { "video_url": "https://...", "title": "..." }                          # single clip (legacy, still works)
  { "video_urls": ["https://...", "https://...", ...], "title": "..." }   # multiple clips, concatenated in order
Response: the finished MP4 (video/mp4 bytes), title burned in throughout, 1080x1920.

WHY filter_complex CONCAT INSTEAD OF THE CONCAT DEMUXER:
The concat demuxer (`-f concat`) requires every input to already share identical
codecs/resolution/framerate, or it silently produces broken output. Clips from
separate Higgsfield generations aren't guaranteed to match exactly, so each clip
is explicitly scaled/cropped/reframed to the same width/height/fps and its audio
resampled to the same format BEFORE concatenation. This is slower but reliable.

DURATION CHANGE FROM THE OLD VERSION:
The old version always trimmed to 20s by default, whether that was wanted or not.
"duration" is now optional and only trims the FINAL (post-concatenation) video —
omit it to keep the full stitched length. This does not change behavior for
existing single-clip callers: the old default of 20s was already a no-op for any
clip shorter than 20s (which all Higgsfield clips are), since -t never extends a
video, only caps it.

A NOTE ON RENDER'S PLATFORM TIMEOUT:
Stitching many clips (e.g. 18 for a 3-minute video) can take several minutes.
Render.com may enforce its own request timeout ahead of anything configured here,
independent of this code — reports on this vary by plan and aren't consistently
documented. If /render starts failing (timeout, 502, 504) on multi-clip jobs even
though ffmpeg would have finished given more time, that's the platform timeout,
not a bug here. The fix at that point is to convert this into an async job:
return a job id immediately from /render, do the ffmpeg work in the background,
and add a GET /render/{job_id} status endpoint the caller polls — the same
request/poll shape already used for Higgsfield generation status elsewhere in
the pipeline. Ping me if this happens and I'll build that version.
"""

import os
import subprocess
import tempfile
import uuid
from typing import List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, model_validator

app = FastAPI()


class RenderRequest(BaseModel):
    video_url: Optional[str] = None
    video_urls: Optional[List[str]] = None
    title: str
    width: int = 1080
    height: int = 1920
    duration: Optional[int] = None  # optional cap on the FINAL (post-concat) length; omit to keep full length

    @model_validator(mode="after")
    def _check_urls(self):
        if not self.video_urls and not self.video_url:
            raise ValueError("Provide either 'video_url' (single clip) or 'video_urls' (list of clips)")
        return self

    @property
    def urls(self) -> List[str]:
        return self.video_urls if self.video_urls else [self.video_url]


def build_drawtext_filter(title: str, font_size: int = 54) -> str:
    escaped = (
        title.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\u2019")
        .replace("%", "\\%")
    )
    return (
        f"drawtext="
        f"text='{escaped}':"
        f"fontcolor=white:"
        f"fontsize={font_size}:"
        f"borderw=4:"
        f"bordercolor=black@0.7:"
        f"x=(w-text_w)/2:"
        f"y=h*0.88-text_h:"
        f"box=0"
    )


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/render")
def render(req: RenderRequest):
    urls = req.urls
    n = len(urls)

    job_id = uuid.uuid4().hex
    output_path = os.path.join(tempfile.gettempdir(), f"{job_id}.mp4")

    drawtext = build_drawtext_filter(req.title)

    cmd = ["ffmpeg", "-y"]
    for url in urls:
        cmd += ["-i", url]  # ffmpeg reads directly from each https URL

    if n == 1:
        # Same normalize-then-overlay chain as the original single-clip version.
        filter_complex = (
            f"[0:v]scale={req.width}:{req.height}:force_original_aspect_ratio=increase,"
            f"crop={req.width}:{req.height},setsar=1,{drawtext}[vout]"
        )
        maps = ["-map", "[vout]", "-map", "0:a"]
    else:
        # Normalize every clip to the same video/audio format, concat in order,
        # then burn the title over the single joined result.
        parts = []
        concat_refs = []
        for i in range(n):
            parts.append(
                f"[{i}:v]scale={req.width}:{req.height}:force_original_aspect_ratio=increase,"
                f"crop={req.width}:{req.height},fps=30,setsar=1[v{i}]"
            )
            parts.append(f"[{i}:a]aformat=sample_rates=44100:channel_layouts=stereo[a{i}]")
            concat_refs.append(f"[v{i}][a{i}]")
        parts.append("".join(concat_refs) + f"concat=n={n}:v=1:a=1[vcat][acat]")
        parts.append(f"[vcat]{drawtext}[vout]")
        filter_complex = ";".join(parts)
        maps = ["-map", "[vout]", "-map", "[acat]"]

    cmd += ["-filter_complex", filter_complex, *maps]

    if req.duration:
        cmd += ["-t", str(req.duration)]

    cmd += [
        "-c:v", "libx264", "-preset", "medium", "-crf", "20",
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        output_path,
    ]

    # Longer than the old 280s — stitching many clips takes longer than one.
    # See the module docstring re: Render's own platform-level timeout.
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    if result.returncode != 0 or not os.path.exists(output_path):
        raise HTTPException(status_code=500, detail=f"ffmpeg failed: {result.stderr[-2000:]}")

    with open(output_path, "rb") as f:
        data = f.read()
    os.remove(output_path)

    return Response(
        content=data,
        media_type="video/mp4",
        headers={"Content-Disposition": f'attachment; filename="{job_id}.mp4"'},
    )
