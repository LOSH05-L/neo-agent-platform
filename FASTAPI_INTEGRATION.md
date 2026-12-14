# N.E.O. Frontend Integration Guide

1. Copy `static/index.html` into your `C:\Users\arelo\Desktop\Projects\neo-agent\static\index.html` folder.
2. In your FastAPI `main.py` (or `api.py`), serve it at `/` so `window.location.origin` matches your API automatically:

```python
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

app.mount("/static", StaticFiles(directory="static"), name="static")

@app.get("/", include_in_schema=False)
async def serve_ui():
    return FileResponse("static/index.html")
```

3. Start your FastAPI server (`uvicorn main:app --host 0.0.0.0 --port 8000`) and open `http://127.0.0.1:8000` (or your Cloudflare Tunnel URL).
