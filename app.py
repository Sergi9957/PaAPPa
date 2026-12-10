import os, re, shutil, tempfile, time, secrets, threading
from flask import Flask, request, jsonify, abort, send_file, after_this_request
from werkzeug.middleware.proxy_fix import ProxyFix
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
import yt_dlp

app = Flask(__name__, static_folder="static", static_url_path="")
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)
limiter = Limiter(get_remote_address, app=app, storage_uri="memory://")

# Acepta APP_KEYS (varias, separadas por comas) o, si no existe, APP_KEY (una sola)
_raw = os.environ.get("APP_KEYS") or os.environ.get("APP_KEY", "")
KEYS = {k.strip() for k in _raw.split(",") if k.strip()}

# Límites configurables desde Render (Environment Variables)
MAX_MB = int(os.environ.get("MAX_MB", "500"))    # tamaño máximo en MB
MAX_MIN = int(os.environ.get("MAX_MIN", "30"))   # duración máxima en minutos
TTL = 15 * 60                                    # los archivos se borran a los 15 min

FB_RE = re.compile(
    r"https?://([\w-]+\.)*(facebook\.com|fb\.watch|fb\.com|instagram\.com|instagr\.am)/", re.I
)

BASE = tempfile.mkdtemp(prefix="paappa-")
JOBS = {}  # token -> (carpeta, ruta, caducidad)
LOCK = threading.Lock()


def limpiar():
    ahora = time.time()
    with LOCK:
        for token, (carpeta, _, caduca) in list(JOBS.items()):
            if caduca < ahora:
                shutil.rmtree(carpeta, ignore_errors=True)
                del JOBS[token]


@app.get("/")
def home():
    return app.send_static_file("index.html")


@app.post("/api/prepare")
@limiter.limit("10 per hour")
def prepare():
    if KEYS and request.headers.get("X-Key") not in KEYS:
        abort(401)
    url = (request.get_json(silent=True) or {}).get("url", "")
    if not FB_RE.match(url):
        return jsonify(error="Ese enlace no parece de Facebook ni de Instagram"), 400

    limpiar()
    carpeta = tempfile.mkdtemp(dir=BASE)
    try:
        opts = {
            "outtmpl": f"{carpeta}/video.%(ext)s",
            "format": "best[ext=mp4]/best",
            "noplaylist": True,
            "quiet": True,
            "max_filesize": MAX_MB * 1024 * 1024,
            "match_filter": yt_dlp.utils.match_filter_func(f"duration < {MAX_MIN * 60}"),
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            ruta = ydl.prepare_filename(info)
        if not os.path.exists(ruta):
            raise FileNotFoundError(ruta)
    except Exception:
        shutil.rmtree(carpeta, ignore_errors=True)
        return jsonify(error=f"No se pudo descargar (¿privado, de más de {MAX_MB} MB, "
                             f"de más de {MAX_MIN} min o bloqueado?)"), 500

    token = secrets.token_urlsafe(24)
    with LOCK:
        JOBS[token] = (carpeta, ruta, time.time() + TTL)
    return jsonify(token=token)


@app.get("/api/file/<token>")
def file(token):
    with LOCK:
        job = JOBS.pop(token, None)
    if not job:
        abort(404)
    carpeta, ruta, caduca = job
    if caduca < time.time():
        shutil.rmtree(carpeta, ignore_errors=True)
        abort(404)

    @after_this_request
    def borrar(resp):
        # En Linux el archivo ya está abierto, así que se puede borrar mientras se envía
        shutil.rmtree(carpeta, ignore_errors=True)
        return resp

    return send_file(ruta, mimetype="video/mp4", as_attachment=True, download_name="video.mp4")
