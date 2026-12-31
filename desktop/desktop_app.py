import ctypes
import os
import sys
import threading
import time
from pathlib import Path

import uvicorn


APP_TITLE = "PhotoSync"
WINDOW_SIZE = (1280, 820)
WINDOW_MIN_SIZE = (960, 640)


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


APP_DIR = app_dir()
LOCAL_APP_DATA = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
os.environ.setdefault("PHOTOSYNC_DATA_DIR", str(LOCAL_APP_DATA / "PhotoSync"))
os.environ.setdefault("PHOTOSYNC_CONFIG_FILE", str(APP_DIR / "config.json"))

from app_server import main as server_app


class DesktopServer:
    def __init__(self):
        self.server = None
        self.thread = None
        self.port = None
        self.scheme = "http"
        self.lock_acquired = False
        self._stop_lock = threading.Lock()
        self._stopped = False

    def start(self) -> str:
        server_app.instance_lock.acquire()
        self.lock_acquired = True

        requested_port = server_app.get_server_port()
        self.port = requested_port
        if not server_app.is_port_available("0.0.0.0", self.port):
            self.port = server_app.find_available_port(self.port + 1, max_tries=100)
            if self.port is None:
                raise RuntimeError("没有可用的服务端口")
            server_app.logger.warning(
                "Requested port %s is busy; desktop app is using %s",
                requested_port,
                self.port,
            )
            server_app.config.data["server_port"] = self.port

        server_app._verify_and_clean_db()
        if server_app.db.recovered and server_app.get_photos_dir().exists():
            server_app.scan_progress["running"] = True
            threading.Thread(
                target=server_app.scan_local_photos,
                name="PhotoSyncIndexScan",
                daemon=True,
            ).start()

        kwargs = {
            "app": server_app.app,
            "host": "0.0.0.0",
            "port": self.port,
            "log_level": "critical",
            "access_log": False,
            "log_config": None,
        }
        self.scheme = self._configure_tls(kwargs)
        self.server = uvicorn.Server(uvicorn.Config(**kwargs))
        self.thread = threading.Thread(
            target=self.server.run,
            name="PhotoSyncUvicorn",
            daemon=False,
        )
        self.thread.start()

        deadline = time.monotonic() + 20
        while self.thread.is_alive() and not self.server.started:
            if time.monotonic() >= deadline:
                self.stop()
                raise RuntimeError("PhotoSync 服务启动超时")
            time.sleep(0.05)
        if not self.server.started:
            self.stop()
            raise RuntimeError("PhotoSync 服务启动失败")

        threading.Thread(
            target=self._configure_adb,
            name="PhotoSyncADBSetup",
            daemon=True,
        ).start()
        return f"{self.scheme}://127.0.0.1:{self.port}/"

    def _configure_tls(self, kwargs: dict) -> str:
        if not bool(server_app.config.data.get("tls_enabled", False)):
            return "http"

        cert_text = str(server_app.config.data.get("tls_cert_file", "") or "").strip()
        key_text = str(server_app.config.data.get("tls_key_file", "") or "").strip()
        cert_path = server_app.resolve_config_path(cert_text) if cert_text else None
        key_path = server_app.resolve_config_path(key_text) if key_text else None
        if cert_path and key_path and cert_path.exists() and key_path.exists():
            kwargs["ssl_certfile"] = str(cert_path)
            kwargs["ssl_keyfile"] = str(key_path)
            return "https"

        server_app.config.data["enforce_https"] = False
        server_app.logger.warning("TLS files are invalid; desktop app is using HTTP")
        return "http"

    def _configure_adb(self):
        try:
            if server_app.check_adb():
                for device in server_app.get_adb_devices():
                    server_app.setup_adb_reverse(device["serial"])
        except Exception:
            server_app.logger.exception("Desktop ADB setup failed")

    def stop(self, *_args):
        with self._stop_lock:
            if self._stopped:
                return
            self._stopped = True
            if self.server is not None:
                self.server.should_exit = True

        if self.thread is not None and self.thread.is_alive():
            self.thread.join(timeout=20)
            if self.thread.is_alive():
                server_app.logger.error("Uvicorn thread did not stop within timeout")

        try:
            server_app.db.close()
        finally:
            if self.lock_acquired:
                server_app.instance_lock.release()
                self.lock_acquired = False


def show_error(message: str):
    try:
        ctypes.windll.user32.MessageBoxW(None, message, APP_TITLE, 0x10)
    except Exception:
        pass


def main():
    import webview

    controller = DesktopServer()
    try:
        url = controller.start()
    except RuntimeError as exc:
        if "already running" not in str(exc).lower():
            server_app.logger.exception("Desktop startup failed")
            show_error(str(exc))
        controller.stop()
        return 1
    except Exception as exc:
        server_app.logger.exception("Desktop startup failed")
        show_error(f"PhotoSync 启动失败：{exc}")
        controller.stop()
        return 1

    window = webview.create_window(
        APP_TITLE,
        url=url,
        width=WINDOW_SIZE[0],
        height=WINDOW_SIZE[1],
        min_size=WINDOW_MIN_SIZE,
        resizable=True,
        background_color="#F8F9FF",
        text_select=True,
        zoomable=True,
    )
    window.events.closed += controller.stop

    if os.environ.get("PHOTOSYNC_DESKTOP_TEST") == "1":
        def close_after_load():
            time.sleep(1.0)
            window.destroy()
        window.events.loaded += lambda: threading.Thread(
            target=close_after_load, daemon=True
        ).start()

    try:
        webview.start(
            gui="edgechromium",
            debug=False,
            private_mode=False,
            storage_path=str(LOCAL_APP_DATA / "PhotoSync" / "WebView"),
            icon=str(APP_DIR / "app.ico") if (APP_DIR / "app.ico").exists() else None,
        )
    finally:
        controller.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
