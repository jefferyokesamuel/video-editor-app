import os
import uuid
import json
import subprocess
import shutil
import asyncio
from pathlib import Path
from datetime import datetime
from typing import Optional

from fastapi import FastAPI, UploadFile, File, Form, HTTPException
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.requests import Request
import httpx

app = FastAPI(title="Video Editor AI")

UPLOAD_DIR = Path("/app/uploads")
RENDER_DIR = Path("/app/renders")
UPLOAD_DIR.mkdir(exist_ok=True)
RENDER_DIR.mkdir(exist_ok=True)

templates = Jinja2Templates(directory="templates")
app.mount("/static", StaticFiles(directory="static"), name="static")

# Track sessions: {session_id: {"clips": [...], "instructions": [], "history": []}}
sessions: dict = {}

DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
DEEPSEEK_MODEL = "deepseek-chat"

SYSTEM_PROMPT = """You are a video editing assistant. The user describes what they want to do with their video clips in natural language. Your job is to output ONLY a valid ffmpeg shell command that accomplishes what they asked.

Available clips are numbered 1, 2, 3... with their filenames shown.

Common ffmpeg operations:
- Cut clip: ffmpeg -i input.mp4 -ss 0:05 -t 0:15 -c copy output.mp4
- Join clips: Create a file list, use concat demuxer
- Add text: drawtext filter
- Fade transition: xfade filter
- Speed up/down: setpts filter
- Change audio: amix filter
- Trim + combine multiple clips: Use concat filter with trim
- Add background music: amix=inputs=2:duration=first
- Scale to 9:16 (TikTok): crop=iw*9/16:ih + scale
- Add image overlay: overlay filter

You MUST respond with ONLY the ffmpeg command. No explanations, no markdown formatting, no backticks. Just the raw command.

Example input: "cut clip 1 from 0:10 to 0:30 and speed it up 2x"
Example output: ffmpeg -i /app/uploads/session/clip1.mp4 -ss 0:10 -t 0:20 -filter:v "setpts=0.5*PTS" /app/renders/session/output.mp4 -y

IMPORTANT:
- Input paths are /app/uploads/{session_id}/{filename}
- Output path should be /app/renders/{session_id}/output.mp4
- Session ID will be provided
- Always add -y to overwrite output files
- Use -c copy only when no filters are needed
"""


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})


@app.post("/api/session")
async def create_session():
    session_id = str(uuid.uuid4())[:8]
    sessions[session_id] = {
        "clips": [],
        "instructions": [],
        "history": [],
        "created_at": datetime.now().isoformat(),
    }
    (UPLOAD_DIR / session_id).mkdir(exist_ok=True)
    (RENDER_DIR / session_id).mkdir(exist_ok=True)
    return {"session_id": session_id}


@app.post("/api/upload/{session_id}")
async def upload_clip(session_id: str, file: UploadFile = File(...)):
    if session_id not in sessions:
        raise HTTPException(404, "Session not found")

    # Validate extension
    ext = os.path.splitext(file.filename or "clip.mp4")[1].lower()
    if ext not in (".mp4", ".mov", ".avi", ".mkv", ".webm"):
        raise HTTPException(400, f"Unsupported format: {ext}. Use mp4, mov, avi, mkv, or webm.")

    clip_num = len(sessions[session_id]["clips"]) + 1
    safe_name = f"clip{clip_num}{ext}"
    filepath = UPLOAD_DIR / session_id / safe_name

    content = await file.read()
    filepath.write_bytes(content)
    size_mb = len(content) / (1024 * 1024)

    # Get duration via ffprobe
    duration = "unknown"
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(filepath)],
            capture_output=True, text=True, timeout=15
        )
        if result.stdout.strip():
            dur = float(result.stdout.strip())
            duration = f"{int(dur // 60)}:{int(dur % 60):02d}"
    except Exception:
        pass

    clip_info = {
        "num": clip_num,
        "filename": safe_name,
        "original_name": file.filename,
        "size_mb": round(size_mb, 1),
        "duration": duration,
        "path": str(filepath),
    }
    sessions[session_id]["clips"].append(clip_info)

    return {"clip": clip_info, "message": f"{file.filename} uploaded ({duration}, {size_mb:.1f}MB)"}


@app.get("/api/clips/{session_id}")
async def list_clips(session_id: str):
    if session_id not in sessions:
        raise HTTPException(404, "Session not found")
    return {"clips": sessions[session_id]["clips"]}


@app.post("/api/render/{session_id}")
async def render_video(session_id: str, instruction: str = Form(...)):
    if session_id not in sessions:
        raise HTTPException(404, "Session not found")

    clips = sessions[session_id]["clips"]
    if not clips:
        raise HTTPException(400, "No clips uploaded yet")

    session = sessions[session_id]

    # Step 1: Get ffmpeg command from DeepSeek
    clip_list = "\n".join([f"  Clip {c['num']}: {c['filename']} ({c['duration']})" for c in clips])
    user_prompt = f"""Session ID: {session_id}
Available clips:
{clip_list}

User instruction: {instruction}

Respond with ONLY the raw ffmpeg command."""

    try:
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(
                "https://api.deepseek.com/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": DEEPSEEK_MODEL,
                    "messages": [
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": user_prompt},
                    ],
                    "temperature": 0.1,
                },
            )
            data = resp.json()
            command = data["choices"][0]["message"]["content"].strip()
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={"error": f"AI failed: {str(e)}", "instruction": instruction},
        )

    # Clean command (remove markdown backticks if LLM included them)
    command = command.replace("```bash", "").replace("```sh", "").replace("```", "").strip()
    if not command.startswith("ffmpeg"):
        # Might have wrapped in backticks or explanation
        for line in command.split("\n"):
            if line.strip().startswith("ffmpeg"):
                command = line.strip()
                break

    # Ensure output path is correct and -y is present
    output_path = RENDER_DIR / session_id / "output.mp4"
    output_path.parent.mkdir(exist_ok=True)
    if "-y" not in command:
        command = command.replace("ffmpeg", "ffmpeg -y", 1)
    # Replace any output path in the command with ours
    command_parts = command.split()
    output_idx = None
    for i, part in enumerate(command_parts):
        if part == output_idx and i + 1 < len(command_parts):
            command_parts[i + 1] = str(output_path)
            break
    # If no explicit output, append it
    if str(output_path) not in command:
        command += f" {output_path}"

    # Log the command
    session["history"].append({
        "instruction": instruction,
        "command": command,
        "timestamp": datetime.now().isoformat(),
    })

    # Step 2: Execute ffmpeg
    try:
        process = await asyncio.create_subprocess_shell(
            command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=300)

        if process.returncode != 0:
            error_msg = stderr.decode()[-2000:] if stderr else "Unknown error"
            return JSONResponse(
                status_code=500,
                content={
                    "error": f"ffmpeg failed (code {process.returncode})",
                    "details": error_msg,
                    "command": command,
                },
            )

    except asyncio.TimeoutError:
        process.kill()
        return JSONResponse(
            status_code=408,
            content={"error": "Render timed out (5 min limit)", "command": command},
        )

    # Step 3: Check output
    if not output_path.exists():
        return JSONResponse(
            status_code=500,
            content={"error": "ffmpeg finished but no output file found", "command": command},
        )

    size_mb = output_path.stat().st_size / (1024 * 1024)

    return {
        "success": True,
        "video_url": f"/api/download/{session_id}/output.mp4",
        "size_mb": round(size_mb, 1),
        "command": command,
    }


@app.api_route("/api/download/{session_id}/{filename:path}", methods=["GET", "HEAD"])
async def download_video(session_id: str, filename: str):
    filepath = RENDER_DIR / session_id / filename
    safe_path = filepath.resolve()
    if not str(safe_path).startswith(str(RENDER_DIR.resolve())):
        raise HTTPException(403)
    if not safe_path.exists():
        raise HTTPException(404, "File not found")
    return FileResponse(str(safe_path), media_type="video/mp4",
                        filename="edited_video.mp4")


@app.get("/api/session/{session_id}")
async def get_session(session_id: str):
    if session_id not in sessions:
        raise HTTPException(404, "Session not found")
    return sessions[session_id]


@app.post("/api/cleanup/{session_id}")
async def cleanup_session(session_id: str):
    if session_id not in sessions:
        raise HTTPException(404)
    shutil.rmtree(UPLOAD_DIR / session_id, ignore_errors=True)
    shutil.rmtree(RENDER_DIR / session_id, ignore_errors=True)
    del sessions[session_id]
    return {"message": "Cleaned up"}


@app.get("/health")
async def health():
    return {"status": "ok"}
