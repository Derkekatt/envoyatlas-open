"""EnvoyAtlas Kartverksted on the PC (9 December 2026).

The same map workshop as on envoyatlas.site, run on this PC in its own window.
Maps are kept in their own folder on the PC (never in the project's
db.sqlite3), heavy calculations run here with the PC's own power, and maps go
to the site as map packages («Last ned kartpakke» → «Last opp kartpakke»).

    pythonw.exe scripts\\desktop_workshop.py              start the program (the shortcut does this)
    python.exe  scripts\\desktop_workshop.py shortcut     put «EnvoyAtlas Kartverksted» on the desktop
    python.exe  scripts\\desktop_workshop.py manage ...   a manage.py command on the PC's maps,
                                                         for example: manage map_tools list
    python.exe  scripts\\desktop_workshop.py folder       print the data folder

Data folder: %LOCALAPPDATA%\\EnvoyAtlas\\Kartverksted (database, helper images,
secret key, the program window's own Edge profile and a log). It is outside
OneDrive on purpose: syncing a database file while it is open can damage it.
Only addresses on this PC are served; the program sends no e-mail.
"""
from pathlib import Path
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(os.environ.get("ENVOYATLAS_DESKTOP_DATA") or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "EnvoyAtlas" / "Kartverksted")
PORT = int(os.environ.get("ENVOYATLAS_DESKTOP_PORT", "8765"))
EDGE_PATHS = (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")
TITLE = "EnvoyAtlas Kartverksted"


def secret_key():
    path = DATA / "secret.key"
    if not path.exists():
        path.write_text(secrets.token_urlsafe(64), encoding="utf-8")
    return path.read_text(encoding="utf-8").strip()


def configure(port=PORT):
    """The environment for the PC's own site. Must run before Django starts."""
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / "media").mkdir(exist_ok=True)
    os.environ.update({
        "DJANGO_SETTINGS_MODULE": "config.settings",
        "DJANGO_DEBUG": "1",
        "DJANGO_SECRET_KEY": secret_key(),
        "DJANGO_DATABASE_ENGINE": "sqlite",
        "DJANGO_SQLITE_PATH": str(DATA / "kartverksted.sqlite3"),
        "DJANGO_MEDIA_ROOT": str(DATA / "media"),
        "DJANGO_ALLOWED_HOSTS": "127.0.0.1,localhost",
        "DJANGO_ACCOUNT_SITE_URL": f"http://127.0.0.1:{port}",
        "DJANGO_CSRF_TRUSTED_ORIGINS": "",
        # Its own cookie names: other local EnvoyAtlas servers use the same host.
        "DJANGO_SESSION_COOKIE_NAME": "envoyatlas_pc_session",
        "DJANGO_CSRF_COOKIE_NAME": "envoyatlas_pc_csrf",
        "DJANGO_LANGUAGE_COOKIE_NAME": "envoyatlas_pc_language",
        "DJANGO_DESKTOP_WORKSHOP": "1",
        # Saved versions of each map (round 2, 16 December 2026).
        "DJANGO_DESKTOP_VERSIONS_DIR": str(DATA / "versjoner"),
        "DJANGO_MAP_JOBS_ENABLED": "0",
        "DJANGO_LOCAL_ADMIN_2FA_BYPASS": "0",
    })
    for name in ("DJANGO_PGHOST", "DJANGO_PGDATABASE", "DJANGO_PGUSER", "DJANGO_PGPASSWORD", "DJANGO_DISCORD_BOT_TOKEN",
                 "DJANGO_DISCORD_PUBLIC_KEY", "DJANGO_DISCORD_APPLICATION_ID", "DJANGO_WEBPUSH_PRIVATE_KEY",
                 "DJANGO_TRUSTED_PROXY_CIDRS"):
        os.environ.pop(name, None)
    sys.path.insert(0, str(ROOT))
    os.chdir(ROOT)


def setup_django():
    import django
    django.setup()
    from django.core.management import call_command
    call_command("migrate", verbosity=0, interactive=False)
    from home.desktop_mode import desktop_user
    desktop_user()


def running(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz/", timeout=2) as response:
            return response.status == 200
    except OSError:
        return False


def free(port):
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) != 0


def serve(port):
    """Serve the site on this PC only, with static files, in a background thread."""
    from socketserver import ThreadingMixIn
    from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server
    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.core.wsgi import get_wsgi_application

    class Quiet(WSGIRequestHandler):
        def log_message(self, *args):
            pass

    class Server(ThreadingMixIn, WSGIServer):
        daemon_threads = True

    from django.conf import settings
    files = StaticFilesHandler(get_wsgi_application())
    static = "/" + settings.STATIC_URL.lstrip("/")

    def application(environ, start_response):
        # The program runs the code in the project folder. After an update the
        # window must check scripts and styles again, not keep an old copy.
        if not environ.get("PATH_INFO", "").startswith(static):
            return files(environ, start_response)

        def revalidate(status, headers, exc_info=None):
            headers = [item for item in headers if item[0].lower() != "cache-control"] + [("Cache-Control", "no-cache")]
            return start_response(status, headers, exc_info)
        return files(environ, revalidate)

    server = make_server("127.0.0.1", port, application, handler_class=Quiet, server_class=Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def edge():
    return next((path for path in EDGE_PATHS if Path(path).exists()), None)


def open_window(port, *, wait):
    browser = edge()
    url = f"http://127.0.0.1:{port}/workshop/"
    if browser is None:
        import webbrowser
        webbrowser.open(url)
        return None
    # Its own Edge profile: the program window never touches the user's normal browser.
    process = subprocess.Popen([browser, f"--app={url}", f"--user-data-dir={DATA / 'edge-profile'}", "--no-first-run",
                                "--no-default-browser-check", "--window-size=1500,950"])
    if wait:
        process.wait()
    return process


def edge_profile_in_use():
    # Edge keeps this lock file while a window with the profile is open.
    return (DATA / "edge-profile" / "lockfile").exists()


def start():
    DATA.mkdir(parents=True, exist_ok=True)
    log = open(DATA / "kartverksted.log", "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = log
    print(time.strftime("%Y-%m-%d %H:%M:%S"), "start")
    if running(PORT):
        # Already open: just show another window.
        open_window(PORT, wait=False)
        return 0
    if not free(PORT):
        print("port", PORT, "is used by another program")
        return 1
    configure(PORT)
    setup_django()
    server = serve(PORT)
    deadline = time.monotonic() + 20
    while not running(PORT) and time.monotonic() < deadline:
        time.sleep(.2)
    open_window(PORT, wait=True)
    # Edge can hand the window to an already running process for the same
    # profile; keep serving until no window uses the profile any more.
    time.sleep(2)
    while edge_profile_in_use():
        time.sleep(2)
    server.shutdown()
    print(time.strftime("%Y-%m-%d %H:%M:%S"), "stop")
    return 0


def shortcut():
    """«EnvoyAtlas Kartverksted» on the desktop, with the site's icon."""
    configure()
    icon = DATA / "kartverksted.ico"
    from PIL import Image
    Image.open(ROOT / "home" / "static" / "home" / "app-icon-512.png").save(icon, sizes=[(256, 256), (64, 64), (48, 48), (32, 32), (16, 16)])
    pythonw = Path(sys.executable).with_name("pythonw.exe")

    def quoted(value):
        # A literal PowerShell string: only ' needs doubling, backslashes stay as they are.
        return "'" + str(value).replace("'", "''") + "'"

    script = (
        "$desktop = [Environment]::GetFolderPath('Desktop');"
        "$link = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $desktop 'EnvoyAtlas Kartverksted.lnk'));"
        f"$link.TargetPath = {quoted(pythonw)};"
        f"$link.Arguments = {quoted(chr(34) + str(Path(__file__).resolve()) + chr(34))};"
        f"$link.WorkingDirectory = {quoted(ROOT)};"
        f"$link.IconLocation = {quoted(icon)};"
        "$link.Description = 'Kartverkstedet til EnvoyAtlas på denne PC-en';"
        "$link.Save(); Write-Output (Join-Path $desktop 'EnvoyAtlas Kartverksted.lnk')"
    )
    result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, text=True)
    if result.returncode:
        print(result.stderr.strip())
        return 1
    print(result.stdout.strip())
    return 0


def manage(arguments):
    # JSON with æ, ø and å must reach the terminal (and Claude) intact.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    configure()
    import django
    django.setup()
    from django.core.management import call_command, execute_from_command_line
    call_command("migrate", verbosity=0, interactive=False)
    execute_from_command_line(["manage.py", *arguments])
    return 0


def main(arguments):
    if not arguments:
        return start()
    command, rest = arguments[0], arguments[1:]
    if command == "shortcut":
        return shortcut()
    if command == "manage":
        return manage(rest)
    if command == "folder":
        print(DATA)
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
