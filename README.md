# AI Video Editor

A web-based AI video editor. Upload clips, describe edits in natural language, get a rendered video back.

## Deploy on Railway

1. Create Railway project from this repo
2. Add env var: `DEEPSEEK_API_KEY`
3. Deploy

## Local Development

```bash
pip install -r requirements.txt
DEEPSEEK_API_KEY=your_key uvicorn main:app --reload --port 8080
```

Then open http://localhost:8080

## How It Works

1. Upload video clips (MP4, MOV, WebM, AVI, MKV)
2. Describe what you want: "cut clip 1 from 0:10 to 0:30, fade to clip 2, add text"
3. AI generates the ffmpeg command
4. ffmpeg renders the video
5. Preview & download

## Architecture

- **FastAPI** — web server
- **ffmpeg** — video processing engine
- **DeepSeek** — natural language → ffmpeg command translation
- **Simple HTML/JS frontend** — drag-drop upload, text input, video preview
