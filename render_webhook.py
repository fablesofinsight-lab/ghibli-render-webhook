"""
render_webhook.py — Creatomate replacement, exposed as a webhook.

POST /render
Body (JSON): { "video_url": "https://...", "title": "..." }
Response: the finished MP4 (video/mp4 bytes), title burned in, 1080x1920.

This is what Make calls instead of Creatomate's RenderJSON step — and since
it returns the video bytes directly, it also replaces the separate
http:ActionGetFile fetch step. One HTTP call in, one video out.
"""

import os
import subprocess
import tempfile
import uuid

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

app = FastAPI()


class RenderRequest(BaseModel):
    video_url: str
    title: str
    width: int = 1080
    height: int = 1920
    duration: int = 20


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
    job_id = uuid.uuid4().hex
    output_path = os.path.join(tempfile.gettempdir(), f"{job_id}.mp4")

    drawtext = build_drawtext_filter(req.title)
    vf = (
        f"scale={req.width}:{req.height}:force_original_aspect_ratio=increase,"
        f"crop={req.width}:{req.height},"
        f"{drawtext}"
    )

    cmd = [
        "ffmpeg", "-y",
        "-i", req.video_url,          # ffmpeg reads directly from the https URL
        "-t", str(req.duration),
        "-vf", vf,
        "-c:v", "libx264", "-preset", "medium", "-crf", "20",
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        output_path,
    ]

    result = subprocess.run(cmd, capture_output=True, text=True, timeout=280)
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
