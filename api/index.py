import os
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode
from fastapi import Request
from fastapi.responses import RedirectResponse

# Ensure project root is available on sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

# On Vercel serverless environment, setup writable storage in /tmp
if os.environ.get("VERCEL"):
    tmp_data = Path("/tmp/data")
    try:
        tmp_data.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    tmp_db = tmp_data / "testkart.db"
    # Override runtime environment for Vercel
    os.environ["TESTKART_DATA_DIR"] = str(tmp_data)
    os.environ["TESTKART_DOCUMENTS_DIR"] = str(tmp_data / "documents")
    os.environ["TESTKART_DATABASE_PATH"] = str(tmp_db)
    os.environ["TESTKART_ENABLE_BACKGROUND_SCHEDULER"] = "false"

from testkart_intelligence.api.app import app


# Middleware to normalize Vercel serverless function path prefixes
@app.middleware("http")
async def normalize_vercel_paths(request: Request, call_next):
    path = request.scope.get("path", "")
    # Vercel rewrites replace the ASGI path with the function destination.
    # Carry the original route explicitly rather than rendering '/' for every URL.
    query = parse_qsl(request.scope.get("query_string", b"").decode("utf-8"), keep_blank_values=True)
    route = next((value for key, value in query if key == "__route"), None)
    if path in ("/api/index.py", "/api/index") and route is not None:
        if not route.startswith("/") or route.startswith("//") or "\x00" in route:
            from fastapi.responses import JSONResponse
            return JSONResponse({"detail": "Invalid application route"}, status_code=400)
        request.scope["path"] = route
        request.scope["raw_path"] = route.encode("utf-8")
        request.scope["query_string"] = urlencode([(key, value) for key, value in query if key != "__route"]).encode("utf-8")
        return await call_next(request)
    for prefix in ("/api/index.py", "/api/index"):
        if path == prefix:
            request.scope["path"] = "/"
            break
        elif path.startswith(prefix + "/"):
            request.scope["path"] = path[len(prefix):]
            break
    return await call_next(request)


# Direct route fallbacks
@app.get("/api/index.py")
@app.get("/api/index")
@app.get("/api")
def handle_direct_api_index():
    return RedirectResponse(url="/editorial/articles")
