# 全局累计同步照片列表（重启服务器才清零，最多保留 2000 条）
import time
import asyncio
import json
import os
import io
import sys
import hashlib
import logging
import shutil
import sqlite3
import subprocess
import threading
import webbrowser
from pathlib import Path
from datetime import datetime
from contextlib import asynccontextmanager, contextmanager
from typing import Optional
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Request, Body
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse, StreamingResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
import uvicorn
import qrcode
import socket
recent_photos_list = []
recent_photos_lock = threading.Lock()
# 全局累计跳过照片列表（重启服务器才清零，最多保留 2000 条）
skipped_photos_list = []
skipped_photos_lock = threading.Lock()

# 修复 NameError: name 'socket' is not defined
# 上传 adb.exe 文件接口

# 全局累计同步照片列表（重启服务器才清零，最多保留 2000 条）
recent_photos_list = []
recent_photos_lock = threading.Lock()
# 全局累计跳过照片列表（重启服务器才清零，最多保留 2000 条）
skipped_photos_list = []
skipped_photos_lock = threading.Lock()

"""
PhotoSync PC Server
局域网/USB 手机相册同步到电脑的接收端服务器
使用本地 SQLite 数据库进行快速索引，同步时与实际文件交叉验证
使用 SHA-256 替代 MD5，提高安全性和碰撞抗性
"""


def _confirm_startup():
    while True:
        try:
            answer = input("是否启动 PhotoSync？[y/n]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return False

        if answer in {"y", "yes"}:
            return True
        if answer in {"n", "no"}:
            return False
        print("请输入 y 启动，或输入 n 退出。")


if __name__ == "__main__" and not _confirm_startup():
    print("已取消启动。")
    raise SystemExit(0)


# ─── 配置 ───────────────────────────────────────────────
# 支持 PyInstaller 打包后的路径
if getattr(sys, 'frozen', False):
    BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
    EXE_DIR = Path(sys.executable).parent
    DEFAULT_STORAGE = Path.home() / "Pictures" / "PhotoSync"
    LEGACY_DATA_DIRS = (EXE_DIR, EXE_DIR / "PhotoSyncServer")
else:
    BASE_DIR = Path(__file__).parent
    EXE_DIR = BASE_DIR
    DEFAULT_STORAGE = BASE_DIR / "photos"
    LEGACY_DATA_DIRS = (BASE_DIR,)

local_app_data = os.environ.get("LOCALAPPDATA")
default_data_dir = (
    Path(local_app_data) / "PhotoSync"
    if getattr(sys, 'frozen', False) and local_app_data
    else LEGACY_DATA_DIRS[0]
)
DATA_DIR = Path(os.environ.get("PHOTOSYNC_DATA_DIR", default_data_dir)).expanduser()
DATA_DIR.mkdir(parents=True, exist_ok=True)
default_config_file = EXE_DIR / "config.json" if getattr(sys, 'frozen', False) else DATA_DIR / "config.json"
CONFIG_FILE = Path(os.environ.get("PHOTOSYNC_CONFIG_FILE", default_config_file)).expanduser()
INVALID_CONFIG_FILE = CONFIG_FILE.with_name("config.invalid.json")
DB_FILE = DATA_DIR / "sync_db.sqlite"
DB_JSON_FILE = DATA_DIR / "sync_db.json"
LOG_DIR = DATA_DIR / "logs"
INSTANCE_LOCK_FILE = DATA_DIR / "photosync.lock"

DEFAULT_SERVER_PORT = 8920


# ─── 配置管理 ────────────────────────────────────────────


def _configure_logging():
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    app_logger = logging.getLogger("photosync")
    app_logger.setLevel(logging.INFO)
    if not app_logger.handlers:
        handler = logging.FileHandler(
            LOG_DIR / "startup.log", mode="w", encoding="utf-8"
        )
        handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s %(message)s"
        ))
        app_logger.addHandler(handler)
    return app_logger


logger = _configure_logging()


def _log_unhandled_exception(exc_type, exc_value, exc_traceback):
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return
    logger.critical(
        "Unhandled startup error",
        exc_info=(exc_type, exc_value, exc_traceback),
    )
    sys.__excepthook__(exc_type, exc_value, exc_traceback)


sys.excepthook = _log_unhandled_exception


def _remove_runtime_file(path: Path):
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.exception("Failed to remove runtime file: %s", path)


def _cleanup_runtime_artifacts():
    """清理旧版本和异常退出留下的可重建运行文件。"""
    for path in (
        CONFIG_FILE.with_name(f"{CONFIG_FILE.name}.tmp"),
        Path(f"{DB_FILE}-wal"),
        Path(f"{DB_FILE}-shm"),
        Path(f"{DB_FILE}-journal"),
        DB_JSON_FILE.with_suffix(".json.bak"),
    ):
        _remove_runtime_file(path)

    old_backup_dir = DATA_DIR / "backups"
    if old_backup_dir.exists():
        try:
            shutil.rmtree(old_backup_dir)
            logger.info("Removed obsolete backup directory: %s", old_backup_dir)
        except OSError:
            logger.exception("Failed to remove obsolete backup directory: %s", old_backup_dir)

def _migrate_legacy_runtime_files():
    if os.environ.get("PHOTOSYNC_SKIP_MIGRATION") == "1":
        return
    for legacy_dir in LEGACY_DATA_DIRS:
        try:
            if legacy_dir.resolve() == DATA_DIR.resolve():
                continue
        except OSError:
            pass

        for name in ("sync_db.sqlite", "sync_db.json"):
            source = legacy_dir / name
            target = DATA_DIR / name
            if source.exists() and not target.exists():
                try:
                    shutil.copy2(source, target)
                    logger.info("Migrated runtime file: %s -> %s", source, target)
                except OSError:
                    logger.exception("Failed to migrate runtime file: %s", source)

    if getattr(sys, 'frozen', False) and not CONFIG_FILE.exists():
        old_config = DATA_DIR / "config.json"
        if old_config.exists() and old_config != CONFIG_FILE:
            try:
                shutil.copy2(old_config, CONFIG_FILE)
                logger.info("Migrated config file: %s -> %s", old_config, CONFIG_FILE)
            except OSError:
                logger.exception("Failed to migrate config file: %s", old_config)


def _open_running_server():
    port = DEFAULT_SERVER_PORT
    scheme = "http"
    try:
        if CONFIG_FILE.exists():
            saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            port = int(saved.get("server_port", DEFAULT_SERVER_PORT))
            if bool(saved.get("tls_enabled", False)):
                scheme = "https"
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError):
        pass
    try:
        webbrowser.open(f"{scheme}://127.0.0.1:{port}")
    except Exception:
        logger.exception("Failed to open the running PhotoSync server")


class SingleInstanceLock:
    def __init__(self, path: Path):
        self.path = path
        self.handle = None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = open(self.path, "a+b")
        if self.handle.tell() == 0:
            self.handle.write(b"0")
            self.handle.flush()
        self.handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, IOError) as exc:
            self.handle.close()
            self.handle = None
            raise RuntimeError("PhotoSync is already running") from exc

    def release(self):
        if self.handle is None:
            return
        try:
            self.handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        except (OSError, IOError):
            logger.exception("Failed to release the single-instance lock")
        finally:
            self.handle.close()
            self.handle = None
            _remove_runtime_file(self.path)


_migrate_legacy_runtime_files()
instance_lock = SingleInstanceLock(INSTANCE_LOCK_FILE)
if __name__ == "__main__":
    try:
        instance_lock.acquire()
    except RuntimeError as exc:
        logger.warning("Blocked duplicate startup: %s", exc)
        _open_running_server()
        print("PhotoSync 已在运行，正在打开现有页面")
        raise SystemExit(0)

_cleanup_runtime_artifacts()


class Config:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        self.data = {
            "storage_path": str(DEFAULT_STORAGE),
            "connection_type": "wifi",  # "wifi" 或 "adb"
            "server_port": DEFAULT_SERVER_PORT,
            "upload_rate_limit_kbps": 0,  # 0 表示不限速
            "ui_theme": "",  # "dark" | "light" | ""(follow system)
            "tls_enabled": False,
            "tls_cert_file": "",
            "tls_key_file": "",
            "enforce_https": False,
            "adb_path": "",  # 新增 adb.exe 路径
        }
        existed = self.path.exists()
        self.load()
        if not existed or self._normalize():
            self.save()

    def _normalize(self) -> bool:
        changed = False
        storage_path = self.data.get("storage_path")
        if not isinstance(storage_path, str) or not storage_path.strip():
            self.data["storage_path"] = str(DEFAULT_STORAGE)
            changed = True
        elif getattr(sys, 'frozen', False):
            try:
                configured = Path(storage_path).resolve()
                legacy_defaults = {
                    (legacy_dir / "photos").resolve()
                    for legacy_dir in LEGACY_DATA_DIRS
                }
                if configured in legacy_defaults:
                    self.data["storage_path"] = str(DEFAULT_STORAGE)
                    changed = True
            except OSError:
                self.data["storage_path"] = str(DEFAULT_STORAGE)
                changed = True

        if self.data.get("connection_type") not in {"wifi", "adb"}:
            self.data["connection_type"] = "wifi"
            changed = True
        for key in ("ui_theme", "tls_cert_file", "tls_key_file", "adb_path"):
            if not isinstance(self.data.get(key), str):
                self.data[key] = ""
                changed = True
        for key in ("tls_enabled", "enforce_https"):
            normalized = bool(self.data.get(key, False))
            if self.data.get(key) is not normalized:
                self.data[key] = normalized
                changed = True
        return changed

    def load(self):
        if not self.path.exists():
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if not isinstance(saved, dict):
                raise ValueError("配置文件根节点必须是 JSON 对象")
            self.data.update(saved)
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError):
            logger.exception("配置文件损坏，已另存并重置为默认配置: %s", self.path)
            try:
                INVALID_CONFIG_FILE.unlink(missing_ok=True)
                os.replace(self.path, INVALID_CONFIG_FILE)
            except OSError:
                logger.exception("保留损坏配置失败: %s", self.path)
                _remove_runtime_file(self.path)
            self.save()

    def save(self):
        """完整写入临时文件后原子替换，避免留下半截 JSON。"""
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp_path = self.path.with_name(f"{self.path.name}.tmp")
            try:
                with open(temp_path, "w", encoding="utf-8", newline="\n") as f:
                    json.dump(self.data, f, ensure_ascii=False, indent=2)
                    f.write("\n")
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(temp_path, self.path)
            finally:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    logger.exception("清理配置临时文件失败: %s", temp_path)

    @property
    def storage_path(self) -> Path:
        return Path(self.data["storage_path"])

    @property
    def server_port(self) -> int:
        try:
            port = int(self.data.get("server_port", DEFAULT_SERVER_PORT))
        except (TypeError, ValueError):
            return DEFAULT_SERVER_PORT
        return port if 1024 <= port <= 65535 else DEFAULT_SERVER_PORT

    @property
    def adb_executable(self) -> str:
        """优先使用有效的外置 ADB，否则回退到打包内置 ADB。"""
        configured = str(self.data.get("adb_path", "") or "").strip()
        if configured:
            configured_path = Path(configured).expanduser()
            if configured_path.is_dir():
                configured_path = configured_path / "adb.exe"
            if configured_path.is_file() and configured_path.name.lower() == "adb.exe":
                return str(configured_path)

        # PyInstaller 会把内置 ADB 解压到应用资源目录。
        builtin_adb = Path(__file__).resolve().parent.parent / "ADB" / "adb.exe"
        if builtin_adb.is_file():
            return str(builtin_adb)

        # 仅用于开发环境：最后尝试系统 PATH。
        return "adb"
# 文件选择器：选择adb.exe
adb_exe_select_result: Optional[str] = None
adb_exe_select_event = threading.Event()

def _open_adb_exe_dialog():
    global adb_exe_select_result
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askopenfilename(
            title="选择 adb.exe 文件", filetypes=[
                ("ADB 可执行文件", "adb.exe"), ("所有文件", "*")])
        adb_exe_select_result = path if path else None
        root.destroy()
    except Exception as e:
        logger.exception("File selection dialog failed")
        adb_exe_select_result = None
    finally:
        adb_exe_select_event.set()



config = Config(CONFIG_FILE)


def get_server_port() -> int:
    """统一从配置读取当前端口（运行中展示/逻辑使用）。"""
    return config.server_port


def resolve_config_path(path_text: str) -> Path:
    """将配置中的路径解析为绝对路径。"""
    p = Path(path_text)
    if p.is_absolute():
        return p
    base = EXE_DIR if getattr(sys, 'frozen', False) else BASE_DIR
    return (base / p).resolve()


def get_server_scheme() -> str:
    """根据配置判断对外展示协议。"""
    if bool(config.data.get("tls_enabled", False)):
        return "https"
    return "http"


def get_upload_rate_limit_bps() -> int:
    """获取上传限速（字节/秒），0 表示不限速。"""
    try:
        kbps = int(config.data.get("upload_rate_limit_kbps", 0) or 0)
    except (TypeError, ValueError):
        kbps = 0
    return max(0, kbps) * 1024


def is_port_available(host: str, port: int) -> bool:
    """检查端口是否可用。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def find_available_port(start_port: int, max_tries: int = 30) -> Optional[int]:
    """从起始端口向后寻找可用端口。"""
    for p in range(start_port, start_port + max_tries):
        if 1024 <= p <= 65535 and is_port_available("0.0.0.0", p):
            return p
    return None

# 启动时验证存储路径，无效则回退到默认路径
try:
    PHOTOS_DIR = config.storage_path
except (OSError, FileNotFoundError):
    logger.warning("Invalid storage path; using default: %s", config.storage_path)
    config.data["storage_path"] = str(DEFAULT_STORAGE)
    config.save()
    PHOTOS_DIR = config.storage_path


# ─── 哈希工具（使用 SHA-256 替代 MD5）─────────────────────
def compute_file_hash(file_path: Path) -> str:
    """计算文件的 SHA-256 哈希值"""
    sha256 = hashlib.sha256()
    try:
        with open(file_path, 'rb') as f:
            for chunk in iter(lambda: f.read(65536), b''):
                sha256.update(chunk)
        return sha256.hexdigest()
    except Exception as e:
        logger.warning("Hash calculation failed: %s - %s", file_path, e)
        return ""


# ─── 数据库（SQLite 版本）──────────────────────────────────
class SyncDB:
    """SQLite 数据库，用于高效索引和并发安全"""

    def __init__(self, db_path: Path, json_backup_path: Optional[Path] = None):
        self.db_path = db_path
        self.json_backup_path = json_backup_path
        self.lock = threading.RLock()
        self.recovered = False
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

        self._initialize_with_recovery()

        if json_backup_path and json_backup_path.exists():
            self._migrate_from_json(json_backup_path)

    def _initialize_with_recovery(self):
        last_error = None
        for attempt in range(3):
            try:
                self._init_db()
                self._check_integrity()
                return
            except sqlite3.OperationalError as exc:
                last_error = exc
                if "locked" in str(exc).lower() and attempt < 2:
                    time.sleep(1 + attempt)
                    continue
                break
            except (sqlite3.DatabaseError, OSError) as exc:
                last_error = exc
                break

        logger.error(
            "数据库初始化失败，将删除损坏索引并重建: %s (%s)",
            self.db_path,
            last_error,
        )
        if not self._discard_database_files():
            raise RuntimeError(f"数据库无法重建: {last_error}") from last_error
        self.recovered = True
        self._init_db()
        self._check_integrity()

    def _discard_database_files(self) -> bool:
        """删除可重建的索引库及 SQLite 旁路文件，不影响照片文件。"""
        success = True
        for suffix in ("", "-wal", "-shm", "-journal"):
            path = Path(f"{self.db_path}{suffix}")
            try:
                path.unlink(missing_ok=True)
            except OSError:
                success = False
                logger.exception("删除损坏数据库文件失败: %s", path)
        return success and not self.db_path.exists()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        try:
            conn.execute("PRAGMA busy_timeout=15000")
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("PRAGMA synchronous=FULL")
            return conn
        except Exception:
            conn.close()
            raise

    def _check_integrity(self):
        conn = self._connect()
        try:
            result = conn.execute("PRAGMA quick_check").fetchone()
            if not result or str(result[0]).lower() != "ok":
                detail = result[0] if result else "no result"
                raise sqlite3.DatabaseError(f"quick_check failed: {detail}")
        finally:
            conn.close()

    def close(self):
        try:
            conn = self._connect()
            try:
                conn.execute("PRAGMA optimize")
            finally:
                conn.close()
        except sqlite3.Error:
            logger.exception("数据库关闭清理失败")

    def _init_db(self):
        """初始化数据库表"""
        with self.lock:
            conn = self._connect()
            try:
                cursor = conn.cursor()

                # 文件表：存储相册内的文件索引
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS files (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        album TEXT NOT NULL,
                        sha256 TEXT NOT NULL,
                        filename TEXT NOT NULL,
                        size INTEGER DEFAULT 0,
                        mtime REAL DEFAULT 0,
                        added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE(album, sha256)
                    )
                """)

                # 创建索引，加速查询
                cursor.execute(
                    "CREATE INDEX IF NOT EXISTS idx_album_sha256 ON files(album, sha256)"
                )
                cursor.execute(
                    "CREATE INDEX IF NOT EXISTS idx_sha256 ON files(sha256)"
                )

                # 统计表
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS stats (
                        key TEXT PRIMARY KEY,
                        value TEXT
                    )
                """)

                # 初始化统计
                cursor.execute("INSERT OR IGNORE INTO stats VALUES ('total', '0')")
                cursor.execute("INSERT OR IGNORE INTO stats VALUES ('last_scan', NULL)")

                conn.commit()
            finally:
                conn.close()


    def _migrate_from_json(self, json_path: Path):
        """从旧的 JSON 格式迁移数据"""
        try:
            logger.info("Migrating data from JSON: %s", json_path)
            with open(json_path, 'r', encoding='utf-8') as f:
                old_data = json.load(f)

            albums = old_data.get("albums", {})
            if not albums:
                return

            with self.lock:
                conn = self._connect()
                try:
                    cursor = conn.cursor()
                    migrated_count = 0

                    for album, md5_dict in albums.items():
                        for md5_hash, info in md5_dict.items():
                            # MD5 -> SHA-256 迁移：使用原有的 MD5 作为占位符
                            # 生成一个虚拟的 "md5:" 前缀以便识别
                            sha256 = f"md5:{md5_hash}"

                            cursor.execute(
                                """INSERT OR REPLACE INTO files
                                   (album, sha256, filename, size, mtime)
                                   VALUES (?, ?, ?, ?, ?)""",
                                (album, sha256, info.get("filename", ""),
                                 info.get("size", 0), info.get("mtime", 0))
                            )
                            migrated_count += 1

                    conn.commit()
                    logger.info("Migrated %s records", migrated_count)

                    json_path.unlink(missing_ok=True)
                    logger.info("Removed legacy JSON index")

                finally:
                    conn.close()
        except Exception as e:
            logger.exception("JSON migration failed")

    @contextmanager
    def _get_connection(self):
        """获取数据库连接（上下文管理器）"""
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    def has_in_album(self, album: str, sha256: str) -> bool:
        """检查相册内是否有该 SHA-256"""
        if not sha256:
            return False
        with self.lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT 1 FROM files WHERE album = ? AND sha256 = ? LIMIT 1",
                    (album, sha256)
                )
                return cursor.fetchone() is not None

    def add_to_album(self, album: str, sha256: str, filename: str,
                     size: int = 0, mtime: float = 0) -> bool:
        """添加到相册（原子操作）"""
        with self.lock:
            with self._get_connection() as conn:
                try:
                    cursor = conn.cursor()
                    cursor.execute(
                        """INSERT OR REPLACE INTO files
                           (album, sha256, filename, size, mtime)
                           VALUES (?, ?, ?, ?, ?)""",
                        (album, sha256, filename, size, mtime)
                    )
                    cursor.execute("SELECT COUNT(*) FROM files")
                    total = cursor.fetchone()[0]
                    cursor.execute(
                        "INSERT OR REPLACE INTO stats VALUES ('total', ?)",
                        (str(total),)
                    )
                    conn.commit()
                    return True
                except Exception as e:
                    logger.error("Database insert failed: %s", e)
                    return False

    def remove_from_album(self, album: str, sha256: str) -> bool:
        """从相册删除"""
        with self.lock:
            with self._get_connection() as conn:
                try:
                    cursor = conn.cursor()
                    cursor.execute(
                        "DELETE FROM files WHERE album = ? AND sha256 = ?",
                        (album, sha256)
                    )
                    cursor.execute("SELECT COUNT(*) FROM files")
                    total = cursor.fetchone()[0]
                    cursor.execute(
                        "INSERT OR REPLACE INTO stats VALUES ('total', ?)",
                        (str(total),)
                    )
                    conn.commit()
                    return True
                except Exception as e:
                    logger.error("Database delete failed: %s", e)
                    return False

    def get_all_paths(self) -> set:
        """获取所有路径"""
        with self.lock:
            paths = set()
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT album, filename FROM files ORDER BY album, filename"
                )
                for album, filename in cursor.fetchall():
                    paths.add(f"{album}/{filename}")
            return paths

    def get_count(self) -> int:
        """获取文件总数"""
        with self.lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT COUNT(*) FROM files")
                return cursor.fetchone()[0]

    def set_last_scan(self, timestamp: str):
        """设置最后扫描时间"""
        with self.lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "INSERT OR REPLACE INTO stats VALUES ('last_scan', ?)",
                    (timestamp,)
                )
                conn.commit()

    def get_stats(self) -> dict:
        """获取统计信息"""
        with self.lock:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT key, value FROM stats")
                stats = dict(cursor.fetchall())
            return {
                "total": int(stats.get("total", 0)),
                "last_scan": stats.get("last_scan")
            }

db = SyncDB(DB_FILE, DB_JSON_FILE)

def _verify_and_clean_db():
    """验证数据库记录，并在同一个事务中清理失效索引。"""
    photos_dir = get_photos_dir()
    removed = 0

    with db.lock:
        with db._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT album, sha256, filename FROM files")
            rows = cursor.fetchall()

            for album, sha256, filename in rows:
                file_path = photos_dir / album / filename
                if not file_path.exists():
                    cursor.execute(
                        "DELETE FROM files WHERE album = ? AND sha256 = ?",
                        (album, sha256),
                    )
                    removed += 1

            if removed:
                cursor.execute("SELECT COUNT(*) FROM files")
                total = cursor.fetchone()[0]
                cursor.execute(
                    "INSERT OR REPLACE INTO stats VALUES ('total', ?)",
                    (str(total),),
                )
                conn.commit()

    if removed > 0:
        logger.info("启动清理了 %s 个不存在的文件记录", removed)
        logger.info("Removed %s missing-file database records", removed)

    return removed


# ─── 工具函数 ─────────────────────────────────────────────
PHOTO_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp",
    ".mp4", ".mov", ".avi", ".mkv", ".heic", ".heif",
}


def add_to_album_index(album: str, sha256: str, filename: str, size: int = 0):
    """上传新文件后，将其加入数据库（原子操作）"""
    mtime = datetime.now().timestamp()
    db.add_to_album(album, sha256, filename, size, mtime)


def get_pc_hash_count() -> int:
    """获取数据库中的文件数量"""
    return db.get_count()


# ─── 工具函数 ─────────────────────────────────────────────
def get_local_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def get_all_local_ips() -> list[str]:
    """获取本机可用的 IPv4 地址列表（去重，优先展示非回环地址）。"""
    ips = set()

    # 优先加入默认出口 IP
    primary_ip = get_local_ip()
    if primary_ip:
        ips.add(primary_ip)

    # 再从主机名解析补充可用地址
    try:
        hostname = socket.gethostname()
        for item in socket.getaddrinfo(hostname, None, socket.AF_INET, socket.SOCK_STREAM):
            ip = item[4][0]
            if ip and ip != "0.0.0.0":
                ips.add(ip)
    except OSError:
        pass

    # 确保至少有一个可返回地址
    if not ips:
        ips.add("127.0.0.1")

    # 非回环地址优先，回环地址放最后
    return sorted(ips, key=lambda ip: (ip.startswith("127."), ip))


def get_photos_dir() -> Path:
    # 仅返回当前配置路径，不在读取状态时隐式创建目录。
    # 目录创建应由“保存并确认”或实际写入流程触发。
    return config.storage_path


def normalize_album_subdir(album: str) -> str:
    """将客户端/ADB 推断的相册名规范化为相对目录。

    说明：
    - 统一 WiFi 上传与 ADB 拉取的相册命名口径
    - 防止路径穿越（".."、绝对路径等）
    """
    raw = (album or "").replace("\\", "/").strip()
    sub_dir = raw.strip("/")
    if not sub_dir:
        return "unsorted"
    if ".." in sub_dir or sub_dir.startswith("/"):
        return "unsorted"
    return sub_dir


def get_existing_filename_in_album(album: str, hash_value: str) -> Optional[str]:
    """若该相册内已存在该哈希且磁盘文件真实存在，返回电脑端已存在的文件名；否则返回 None。

    注意：
    - 若数据库有记录但磁盘文件已丢失，会自动清理该索引，避免后续误判“已存在”。
    """
    if not hash_value or not db.has_in_album(album, hash_value):
        return None

    with db.lock:
        with db._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT filename FROM files WHERE album = ? AND sha256 = ?",
                (album, hash_value),
            )
            row = cursor.fetchone()
            if not row:
                return None

            filename = row[0]
            file_path = get_photos_dir() / album / filename
            if file_path.exists():
                return filename

            db.remove_from_album(album, hash_value)
            logger.info("Removed missing-file index: %s/%s", album, filename)
            return None


def is_in_album_synced(album: str, hash_value: str) -> bool:
    """检查相册内是否已有该哈希，并验证文件真实存在。"""
    return get_existing_filename_in_album(album, hash_value) is not None


def format_skip_entry(album: str, incoming_filename: str, existing_filename: Optional[str]) -> str:
    album_part = (album or "unsorted").strip() or "unsorted"
    incoming = (incoming_filename or "").strip()
    existing = (existing_filename or "").strip()
    if not incoming:
        return album_part
    if not existing or existing == incoming:
        return f"{album_part}/{incoming}"
    return f"{album_part}/{incoming} (已存在: {existing})"


def normalize_client_hashes(raw_hash: str) -> list[str]:
    """将客户端上报哈希规范化为可在电脑端数据库查询的候选值。"""
    if not raw_hash:
        return []

    value = raw_hash.strip().lower()
    if not value:
        return []

    # 兼容三种存储格式：sha256(64)、md5(32)、md5:xxxx
    if value.startswith("md5:") and len(value) == 36:
        return [value, value[4:]]
    if len(value) == 64:
        return [value]
    if len(value) == 32:
        return [f"md5:{value}", value]
    return [value]


def sanitize_filename(name: str) -> str:
    """清理客户端上传文件名，禁止路径穿越。"""
    if not name:
        return ""
    normalized = name.replace("\\", "/")
    base = normalized.split("/")[-1].strip()
    if base in ("", ".", ".."):
        return ""
    return base


# ─── ADB 工具 ────────────────────────────────────────────
def _run_adb(*args, timeout=10) -> subprocess.CompletedProcess:
    cmd = [config.adb_executable] + list(args)
    # GUI 版本必须阻止 adb.exe 为每次轮询创建瞬时控制台窗口。
    creationflags = 0
    startupinfo = None
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0

    # Windows 默认控制台编码可能是 GBK，adb 输出常为 UTF-8，直接 text=True 会导致解码异常崩线程。
    # 这里强制 UTF-8 并允许替换非法字节，避免同步线程因为日志输出而中断。
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=creationflags,
        startupinfo=startupinfo,
    )


def check_adb() -> bool:
    try:
        return _run_adb("version", timeout=5).returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return False


def get_adb_devices(include_emulators: bool = False) -> list[dict]:
    """返回 [{"serial": "xxx", "model": "Pixel 7", "is_emulator": False}]"""
    try:
        result = _run_adb("devices", "-l", timeout=5)
        devices = []
        stdout = (result.stdout or "")
        for line in stdout.strip().split("\n")[1:]:
            if "\tdevice" not in line and " device " not in line:
                continue
            parts = line.split()
            serial = parts[0]
            model = ""
            for p in parts:
                if p.startswith("model:"):
                    model = p.split(":", 1)[1].replace("_", " ")
            if not model:
                try:
                    r = _run_adb("-s", serial, "shell", "getprop", "ro.product.model", timeout=5)
                    model = (r.stdout or "").strip()
                except Exception:
                    model = serial
            is_emulator = (
                serial.startswith("emulator-")
                or "emulator" in model.lower()
                or "sdk_gphone" in model.lower()
                or "gphone" in model.lower()
            )
            if not include_emulators and is_emulator:
                continue
            devices.append({
                "serial": serial,
                "model": model or serial,
                "is_emulator": is_emulator,
            })
        return devices
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return []


def setup_adb_reverse(serial: Optional[str] = None) -> bool:
    """为指定设备设置 ADB reverse 端口转发，返回是否成功"""
    try:
        host_port = int(get_server_port())

        # Android 端 USB/ADB 模式历史默认使用 localhost:8920。
        # 为了兼容“服务器实际运行端口 != 8920”的情况，增加 8920 -> host_port 的跨端口 reverse。
        legacy_device_port = 8920

        mappings: list[tuple[int, int]] = []
        if host_port != legacy_device_port:
            mappings.append((legacy_device_port, host_port))
        # 同端口映射也保留：当手机端配置为与服务端一致的端口时仍可用。
        mappings.append((host_port, host_port))

        adb_prefix = ["-s", serial] if serial else []

        all_ok = True
        for device_port, target_port in mappings:
            # 先尝试移除旧映射，避免重复/冲突（移除失败不影响后续设置）
            try:
                _run_adb(*adb_prefix, "reverse", "--remove", f"tcp:{device_port}", timeout=5)
            except Exception:
                pass

            result = _run_adb(
                *adb_prefix,
                "reverse",
                f"tcp:{device_port}",
                f"tcp:{target_port}",
                timeout=5,
            )
            if result.returncode == 0:
                logger.info("ADB reverse configured: tcp:%s -> tcp:%s", device_port, target_port)
            else:
                all_ok = False
                logger.warning("ADB reverse failed (tcp:%s -> tcp:%s): %s", device_port, target_port, result.stderr)

        return all_ok
    except Exception as e:
        logger.exception("ADB reverse raised an exception")
        return False


# ─── ADB 直接拉取照片 ────────────────────────────────────
# 说明：这条链路用于“PC 端直接通过 ADB 扫描/拉取手机照片”。
# Web UI 默认可走手机端同步（/api/wifi/*）；但该链路保留用于无需手机 App 的场景。
adb_sync_status = {
    "running": False,
    "phase": "",
    "pc_total": 0,
    "phone_total": 0,
    "need_sync": 0,
    "synced": 0,
    "skipped": 0,
    "failed": 0,
    "current": "",
    "device": "",
    "start_time": None,
    "speed": 0.0,      # MB/s
    "bytes_sent": 0,   # 已传输字节数
    "eta": 0,
    "log": [],
}
adb_status_lock = threading.Lock()

PHONE_PHOTO_DIRS = [
    "/sdcard/DCIM/Camera",
    "/sdcard/DCIM",
    "/sdcard/Pictures",
    "/sdcard/Pictures/Screenshots",
]


def _adb_sync_log(msg: str):
    with adb_status_lock:
        adb_sync_status["log"].append(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")
        if len(adb_sync_status["log"]) > 500:
            adb_sync_status["log"] = adb_sync_status["log"][-300:]


def _adb_list_files(serial: str, remote_dir: str) -> list[str]:
    """列出手机目录中的文件"""
    try:
        result = _run_adb(
            "-s", serial, "shell",
            f"find {remote_dir} -maxdepth 3 -type f 2>/dev/null",
            timeout=30)
        files = []
        stdout = (result.stdout or "")
        for line in stdout.splitlines():
            line = (line or "").strip()
            if not line:
                continue
            ext = Path(line).suffix.lower()
            if ext in PHOTO_EXTS:
                files.append(line)
        return files
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return []


def _adb_get_hash(serial: str, remote_path: str) -> str:
    """获取手机文件的 SHA-256（使用 busybox sha256sum）

    如果设备不支持 sha256sum，回退到 md5sum
    在计算后自动转换为统一格式
    """
    try:
        # 尝试使用 SHA-256
        result = _run_adb("-s", serial, "shell", f"sha256sum '{remote_path}'", timeout=30)
        stdout = (result.stdout or "").strip()
        if result.returncode == 0 and stdout:
            return stdout.split()[0]

        # 回退到 MD5（兼容旧设备）
        result = _run_adb("-s", serial, "shell", f"md5sum '{remote_path}'", timeout=30)
        md5_stdout = (result.stdout or "").strip()
        if result.returncode == 0 and md5_stdout:
            md5_hash = md5_stdout.split()[0]
            return f"md5:{md5_hash}"

        return ""
    except Exception:
        return ""


def _adb_pull_file(serial: str, remote_path: str, local_path: str) -> bool:
    """从手机拉取文件到 PC"""
    try:
        Path(local_path).parent.mkdir(parents=True, exist_ok=True)
        result = _run_adb("-s", serial, "pull", remote_path, local_path, timeout=120)
        return result.returncode == 0
    except Exception:
        return False


def _run_adb_sync(serial: str, device_name: str):
    """在后台线程执行 ADB 同步（先扫描再同步）"""
    global adb_sync_status

    with adb_status_lock:
        adb_sync_status.update({
            "running": True,
            "phase": "scanning",
            "pc_total": 0,
            "phone_total": 0,
            "need_sync": 0,
            "synced": 0,
            "skipped": 0,
            "failed": 0,
            "current": "正在扫描手机...",
            "device": device_name,
            "start_time": None,
            "speed": 0.0,
            "bytes_sent": 0,
            "eta": 0,
            "log": [],
        })

    _adb_sync_log(f"开始同步设备: {device_name} ({serial})")
    _adb_sync_log("正在扫描电脑端文件索引...")
    photos_dir = get_photos_dir()
    # 不再清空全局 skipped_photos_list，仅保留历史
    pass


    # ─── 阶段1: 扫描手机照片 ───
    all_files: list[str] = []
    for dir_path in PHONE_PHOTO_DIRS:
        if not adb_sync_status["running"]:
            break
        _adb_sync_log(f"扫描: {dir_path}")
        files = _adb_list_files(serial, dir_path)
        all_files.extend(files)
        _adb_sync_log(f"  发现 {len(files)} 个文件")

    all_files = list(dict.fromkeys(all_files))  # 去重
    adb_sync_status["phone_total"] = len(all_files)
    _adb_sync_log(f"手机总数: {len(all_files)} 张，正在校验...")

    if not all_files:
        _adb_sync_log("未发现照片文件")
        adb_sync_status["running"] = False
        return

    # 等待 PC 索引就绪
    _adb_sync_log("等待电脑端文件索引就绪...")
    pc_total = get_pc_hash_count()
    adb_sync_status["pc_total"] = pc_total
    _adb_sync_log(f"电脑端已有照片: {pc_total} 张")

    # ─── 阶段2: 校验哪些需要同步（相册内去重） ───
    need_sync_files: list[tuple[str, str]] = []
    need_sync_hash: dict[str, str] = {}
    skipped = 0

    for i, remote_path in enumerate(all_files):
        if not adb_sync_status["running"]:
            _adb_sync_log("同步已取消")
            return

        filename = Path(remote_path).name
        adb_sync_status["current"] = f"校验 ({i + 1}/{len(all_files)}): {filename}"

        file_hash = _adb_get_hash(serial, remote_path)
        if not file_hash:
            continue

        # 从路径提取相册名（并统一规范化口径）
        parts = remote_path.split("/")
        album = "unsorted"
        for j, part in enumerate(parts):
            if part in ("DCIM", "Pictures") and j + 1 < len(parts):
                album = parts[j + 1]
                break
        album = normalize_album_subdir(album)

        # 相册内去重检查（必须磁盘真实存在）
        existing_name = get_existing_filename_in_album(album, file_hash)
        if existing_name:
            skipped += 1
            adb_sync_status["skipped"] = skipped
            _add_current_sync_skipped(format_skip_entry(album, filename, existing_name))
        else:
            need_sync_files.append((remote_path, album))
            need_sync_hash[remote_path] = file_hash

    adb_sync_status["need_sync"] = len(need_sync_files)
    _adb_sync_log(f"校验完成！需同步: {len(need_sync_files)}，已存在: {skipped}")

    if not need_sync_files:
        _adb_sync_log("所有照片已同步完成，无需更新")
        adb_sync_status["phase"] = "done"
        adb_sync_status["current"] = "同步完成"
        adb_sync_status["running"] = False
        return

    # ─── 阶段3: 同步文件 ───
    adb_sync_status["phase"] = "syncing"
    adb_sync_status["start_time"] = datetime.now().timestamp()
    adb_sync_status["bytes_sent"] = 0
    _adb_sync_log(f"开始同步 {len(need_sync_files)} 个文件...")

    for remote_path, album in need_sync_files:
        if not adb_sync_status["running"]:
            _adb_sync_log("同步已取消")
            break

        filename = Path(remote_path).name
        adb_sync_status["current"] = filename

        file_hash = need_sync_hash.get(remote_path, "")
        if not file_hash:
            file_hash = _adb_get_hash(serial, remote_path)
            if not file_hash:
                adb_sync_status["failed"] += 1
                _adb_sync_log(f"哈希计算失败: {filename}")
                continue

        # 相册内去重再次检查（必须磁盘真实存在）
        existing_name = get_existing_filename_in_album(album, file_hash)
        if existing_name:
            with adb_status_lock:
                adb_sync_status["skipped"] = adb_sync_status.get("skipped", 0) + 1
            _add_current_sync_skipped(format_skip_entry(album, filename, existing_name))
            continue

        save_dir = photos_dir / album
        save_path = save_dir / filename
        if save_path.exists():
            stem = save_path.stem
            suffix = save_path.suffix
            counter = 1
            while save_path.exists():
                save_path = save_dir / f"{stem}_{counter}{suffix}"
                counter += 1

        if _adb_pull_file(serial, remote_path, str(save_path)):
            file_size = save_path.stat().st_size if save_path.exists() else 0
            adb_sync_status["bytes_sent"] += file_size
            add_to_album_index(album, file_hash, save_path.name, file_size)
            adb_sync_status["synced"] += 1
            adb_sync_status["pc_total"] = db.get_count()
            _adb_sync_log(f"已同步: {album}/{filename}")
        else:
            adb_sync_status["failed"] += 1
            _adb_sync_log(f"失败: {filename}")

        # 计算速度和 ETA (MB/s)
        start_time = adb_sync_status.get("start_time")
        bytes_sent = adb_sync_status["bytes_sent"]
        if start_time and bytes_sent > 0:
            elapsed = datetime.now().timestamp() - start_time
            if elapsed > 0:
                speed_mb = (bytes_sent / 1024 / 1024) / elapsed
                adb_sync_status["speed"] = round(speed_mb, 2)
                remaining = len(need_sync_files) - \
                    adb_sync_status["synced"] - adb_sync_status["failed"]
                if speed_mb > 0:
                    avg_bytes = bytes_sent / \
                        adb_sync_status["synced"] if adb_sync_status["synced"] > 0 else 0
                    remaining_bytes = avg_bytes * remaining
                    adb_sync_status["eta"] = int(remaining_bytes / 1024 / 1024 / speed_mb)

    db.set_last_scan(datetime.now().isoformat())
    adb_sync_status["phase"] = "done"
    adb_sync_status["current"] = "同步完成"
    _adb_sync_log(
        f"同步完成！电脑端: {adb_sync_status['pc_total']}，"
        f"本次同步: {adb_sync_status['synced']}，"
        f"失败: {adb_sync_status['failed']}"
    )
    adb_sync_status["running"] = False

# ─── WiFi 同步状态（手机端上传时更新）─────────────────────
wifi_sync_status = {
    "running": False,
    "phase": "",
    "connected": False,        # 手机是否已连接
    "connection_type": "",    # "wifi" 或 "adb"
    # 控制权：谁发起同步，谁拥有“请求/模式切换”等控制权。
    # phone 仍会持续上报进度，但不应在 pc 发起时覆盖关键控制字段。
    "control_owner": "",      # "pc" | "phone" | ""
    "pc_request_sync": False,  # PC 端请求手机开始同步
    "pc_request_stop": False,  # PC 端请求手机停止同步
    "stop_requested_at": None,  # 记录停止请求时间，避免长期卡在 stopping
    "requested_sync_mode": "incremental",  # PC 请求的同步模式
    "sync_mode": "incremental",  # 当前进行中的同步模式
    "pc_total": 0,
    "device": "",
    "phone_total": 0,
    "need_sync": 0,
    "synced": 0,
    "skipped": 0,
    "failed": 0,
    "current": "",
    "start_time": None,
    "speed": 0.0,          # MB/s
    "bytes_sent": 0,       # 已传输字节数
    "eta": 0,
    "log": [],
    "phone_log": [],
}
wifi_status_lock = threading.RLock()
full_prepare_token = 0


def _wifi_is_active_locked(status: dict) -> bool:
    """判断 WiFi 同步状态机是否处于活跃/占用态（需要控制权）。"""
    phase = (status.get("phase") or "").strip().lower()
    running = bool(status.get("running", False))
    if running:
        return True
    return phase in {"requested", "preparing_full", "scanning", "syncing", "stopping"}

# 本次同步的照片列表（最多保留 50 条）
recent_synced_photos = []
recent_photos_lock = threading.Lock()

# 本次同步跳过的照片列表（用于前端展示，最多保留 2000 条）
current_sync_skipped_photos = []
current_sync_skipped_lock = threading.Lock()


def _reset_current_sync_skipped():
    # 不再清空累计 skipped_photos_list
    pass


def _add_current_sync_skipped(photo_path: str):
    p = (photo_path or "").strip()
    if not p:
        return
    with current_sync_skipped_lock:
        current_sync_skipped_photos.append(p)
        if len(current_sync_skipped_photos) > 2000:
            current_sync_skipped_photos.pop(0)

def _wifi_sync_log(msg: str):
    with wifi_status_lock:
        log_list = wifi_sync_status.setdefault("log", [])
        log_list.append(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")
        if len(log_list) > 500:
            wifi_sync_status["log"] = log_list[-300:]


def _wifi_phone_log(msg: str):
    with wifi_status_lock:
        log_list = wifi_sync_status.setdefault("phone_log", [])
        log_list.append(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")
        if len(log_list) > 500:
            wifi_sync_status["phone_log"] = log_list[-300:]


# ─── 文件夹选择器 ────────────────────────────────────────
folder_select_result: Optional[str] = None
folder_select_event = threading.Event()


def _open_folder_dialog():
    global folder_select_result
    try:
        import tkinter as tk
        from tkinter import filedialog
        # 创建隐藏的 Tk 窗口
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        # 打开文件夹选择对话框
        path = filedialog.askdirectory(title="选择文件夹")
        folder_select_result = path if path else None
        root.destroy()
    except Exception as e:
        logger.exception("Folder selection dialog failed")
        folder_select_result = None
    finally:
        folder_select_event.set()


# ─── FastAPI 应用 ────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        yield
    finally:
        db.close()




app = FastAPI(title="PhotoSync Server", version="1.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

# --- 路由定义区 ---

@app.post("/api/settings/upload_adb")
async def upload_adb_exe(adb_exe: UploadFile = File(...)):
    # 只允许 adb.exe
    if not adb_exe.filename or not hasattr(
            adb_exe.filename, 'lower') or not adb_exe.filename.lower().endswith("adb.exe"):
        return {"status": "error", "message": "必须上传 adb.exe 文件"}
    save_dir = DATA_DIR / "adb"
    save_dir.mkdir(parents=True, exist_ok=True)
    save_path = save_dir / "adb.exe"
    try:
        with open(save_path, "wb") as f:
            while True:
                chunk = await adb_exe.read(1024 * 1024)
                if not chunk:
                    break
                f.write(chunk)
        config.data["adb_path"] = str(save_path.resolve())
        config.save()
        return {"status": "ok", "message": "adb.exe 已保存"}
    except Exception as e:
        return {"status": "error", "message": f"保存失败: {e}"}

# 选择 adb.exe 文件对话框
@app.post("/api/settings/browse_adb_exe")
async def browse_adb_exe():
    def run_dialog():
        _open_adb_exe_dialog()
    adb_exe_select_event.clear()
    t = threading.Thread(target=run_dialog)
    t.start()
    adb_exe_select_event.wait(timeout=60)
    if adb_exe_select_result:
        return {"status": "ok", "path": adb_exe_select_result}
    return {"status": "cancelled"}

# 保存 adb.exe 路径
@app.post("/api/settings/adb_path")
async def set_adb_path(path: str = Form("")):
    """保存外置 ADB 文件或目录；运行时始终保留内置 ADB 兜底。"""
    raw_path = str(path or "").strip().replace("\\", "/")
    if not raw_path:
        config.data["adb_path"] = ""
        config.save()
        return {"status": "ok", "message": "已清除外置 ADB，将使用内置 ADB"}

    candidate = Path(raw_path).expanduser()
    if candidate.is_dir():
        candidate = candidate / "adb.exe"
    if candidate.name.lower() != "adb.exe":
        return {"status": "error", "message": "路径必须是 adb.exe 或其所在文件夹"}
    if not candidate.is_file():
        return {"status": "error", "message": f"未找到外置 adb.exe，将继续使用内置 ADB: {candidate}"}

    norm_path = str(candidate.resolve())
    config.data["adb_path"] = norm_path
    config.save()
    return {"status": "ok", "message": f"已保存外置 adb.exe: {norm_path}"}


def _request_is_https(request: Request) -> bool:
    """判断请求是否来自 HTTPS（兼容反向代理头）。"""
    if request.url.scheme.lower() == "https":
        return True
    forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return forwarded == "https"


@app.middleware("http")
async def enforce_https_middleware(request: Request, call_next):
    if bool(config.data.get("enforce_https", False)):
        if not _request_is_https(request):
            host = request.url.hostname or get_local_ip()
            target = f"https://{host}:{get_server_port()}{request.url.path}"
            if request.url.query:
                target = f"{target}?{request.url.query}"
            if request.url.path.startswith("/api/"):
                return JSONResponse(
                    status_code=426,
                    content={"status": "error", "message": "HTTPS required", "redirect": target},
                )
            return RedirectResponse(url=target, status_code=307)
    return await call_next(request)


# ─── API 路由 ────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    raw_theme = (config.data.get("ui_theme") or "").strip().lower()
    ui_theme = raw_theme if raw_theme in {"dark", "light"} else ""
    raw_conn = (config.data.get("connection_type") or "wifi").strip().lower()
    preferred_conn_type = raw_conn if raw_conn in {"wifi", "adb"} else "wifi"
    return templates.TemplateResponse(
        name="index.html",
        context={"request": request, "ui_theme": ui_theme,
                 "preferred_conn_type": preferred_conn_type},
        request=request
    )


@app.get("/api/status")
async def get_status():
    ip = get_local_ip()
    port = get_server_port()
    scheme = get_server_scheme()
    all_ips = get_all_local_ips()
    adb_available = check_adb()
    adb_devices = get_adb_devices(include_emulators=False) if adb_available else []
    all_adb_devices = get_adb_devices(include_emulators=True) if adb_available else []

    # 使用数据库中的数量
    total_synced = db.get_count()

    return {
        "server_ip": ip,
        "server_port": port,
        "server_url": f"{scheme}://{ip}:{port}",
        "all_urls": [f"{scheme}://{i}:{port}" for i in all_ips],
        "adb_available": adb_available,
        "adb_devices": adb_devices,
        "all_adb_devices": all_adb_devices,
        "connection_type": config.data.get("connection_type", "wifi"),
        "ui_theme": (config.data.get("ui_theme") or ""),
        "total_synced": total_synced,
        "storage_path": str(get_photos_dir().resolve()),
        "upload_rate_limit_kbps": int(config.data.get("upload_rate_limit_kbps", 0) or 0),
        "tls_enabled": bool(config.data.get("tls_enabled", False)),
        "enforce_https": bool(config.data.get("enforce_https", False)),
    }


@app.post("/api/settings/theme")
async def set_ui_theme(theme: str = Form("")):
    """保存 Web UI 主题偏好（服务重启后仍生效）。"""
    t = (theme or "").strip().lower()
    if t not in {"dark", "light", ""}:
        return {"status": "error", "message": "theme 必须是 dark 或 light"}
    config.data["ui_theme"] = t
    config.save()
    return {"status": "ok", "message": "主题已保存", "ui_theme": t}


@app.get("/api/qrcode")
async def get_qrcode(url: str = ""):
    """生成服务器地址二维码"""
    if not url:
        ip = get_local_ip()
        url = f"{get_server_scheme()}://{ip}:{get_server_port()}"
    img = qrcode.make(url)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    return StreamingResponse(buf, media_type="image/png")


@app.post("/api/settings/port")
async def set_server_port(port: str = Form("")):
    """设置服务器端口"""
    try:
        p = int(port)
        if p < 1024 or p > 65535:
            return {"status": "error", "message": "端口号应在 1024-65535 之间"}
        config.data["server_port"] = p
        config.save()
        logger.info("Server port saved: %s", p)

        # 更新 ADB 端口转发
        if check_adb():
            devices = get_adb_devices()
            for device in devices:
                setup_adb_reverse(device.get("serial", device))

        return {
            "status": "ok",
            "message": f"端口已保存为 {p}。ADB 端口转发已更新，WiFi 连接需要手机重新连接"
        }
    except Exception as e:
        logger.exception("Failed to save server port")
        return {"status": "error", "message": f"设置失败: {e}"}


@app.post("/api/settings/upload-limit")
async def set_upload_limit(limit_kbps: str = Form("0")):
    """设置上传速度限制（KB/s），0 表示不限速。"""
    try:
        v = int(limit_kbps)
        if v < 0:
            return {"status": "error", "message": "限速不能小于 0"}
        config.data["upload_rate_limit_kbps"] = v
        config.save()
        return {
            "status": "ok",
            "message": f"上传限速已设置为 {v} KB/s",
            "upload_rate_limit_kbps": v,
        }
    except ValueError:
        return {"status": "error", "message": "请输入有效整数"}


@app.post("/api/settings/tls")
async def set_tls_settings(
    enabled: str = Form("false"),
    cert_file: str = Form(""),
    key_file: str = Form(""),
    enforce_https: str = Form("false"),
):
    """设置 TLS 参数（重启后生效）。"""
    enabled_flag = enabled.strip().lower() in ("1", "true", "yes", "on")
    enforce_flag = enforce_https.strip().lower() in ("1", "true", "yes", "on")
    cert_text = cert_file.strip()
    key_text = key_file.strip()

    if enabled_flag:
        if not cert_text or not key_text:
            return {"status": "error", "message": "启用 TLS 需要证书和私钥路径"}
        cert_path = resolve_config_path(cert_text)
        key_path = resolve_config_path(key_text)
        if not cert_path.exists() or not key_path.exists():
            return {"status": "error", "message": "证书或私钥文件不存在"}

    config.data["tls_enabled"] = enabled_flag
    config.data["enforce_https"] = enforce_flag if enabled_flag else False
    config.data["tls_cert_file"] = cert_text
    config.data["tls_key_file"] = key_text
    config.save()

    return {
        "status": "ok",
        "message": "TLS 设置已保存，重启服务后生效",
        "tls_enabled": enabled_flag,
        "enforce_https": config.data["enforce_https"],
    }


@app.post("/api/settings/storage")
async def set_storage_path(
    path: str = Form(""),
    confirm_create: str = Form("false"),
):
    try:
        if path:
            new_path = Path(path)
            path_key = str(new_path.resolve(strict=False))
            should_confirm_create = confirm_create.strip().lower() == "true"

            # 两步确认：第一次永远返回 need_confirm，第二次明确确认才创建
            pending = getattr(set_storage_path, "_pending_create_paths", set())
            setattr(set_storage_path, "_pending_create_paths", pending)

            if not new_path.exists():
                if (not should_confirm_create) or (path_key not in pending):
                    pending.add(path_key)
                    return {
                        "status": "need_confirm",
                        "message": f"路径不存在：{new_path}，是否创建该目录？",
                        "path": str(new_path),
                    }
                pending.discard(path_key)
            else:
                pending.discard(path_key)

            new_path.mkdir(parents=True, exist_ok=True)
            resolved = str(new_path.resolve())
            config.data["storage_path"] = resolved
        else:
            # 空路径使用默认
            config.data["storage_path"] = str(DEFAULT_STORAGE)
        config.save()
        return {"status": "ok", "message": "存储路径已更新", "path": config.data["storage_path"]}
    except Exception as e:
        return {"status": "error", "message": f"设置失败: {e}"}


@app.post("/api/settings/connection")
async def set_connection_type(conn_type: str = Form(...)):
    """设置连接方式：wifi 或 adb"""
    if conn_type not in ("wifi", "adb"):
        return {"status": "error", "message": "无效的连接类型"}
    config.data["connection_type"] = conn_type
    config.save()
    return {"status": "ok", "message": f"已切换到 {conn_type.upper()} 连接"}


@app.post("/api/phone/register")
async def phone_register(device: str = Form(""), connection_type: str = Form("wifi")):
    """手机端注册连接状态"""
    with wifi_status_lock:
        wifi_sync_status["connected"] = True
        wifi_sync_status["connection_type"] = connection_type
        wifi_sync_status["device"] = device or "未知设备"
    return {"status": "ok", "message": "已注册连接"}


@app.post("/api/phone/unregister")
async def phone_unregister():
    """手机端断开连接"""
    with wifi_status_lock:
        wifi_sync_status["connected"] = False
        wifi_sync_status["connection_type"] = ""
        wifi_sync_status["device"] = ""
    return {"status": "ok", "message": "已断开连接"}


@app.post("/api/test-connection")
async def test_connection(conn_type: str = Form(...), device_serial: str = Form("")):
    """测试连接是否稳定"""
    if conn_type == "wifi":
        # WiFi 模式：检查手机是否已连接
        with wifi_status_lock:
            connected = wifi_sync_status.get("connected")
            conn_value = wifi_sync_status.get("connection_type", "wifi")
        if not connected:
            return {"status": "error", "message": "手机未连接，请在手机端打开 App 连接"}

        # 只有手机实际是 WiFi 连接时，WiFi 测试才算成功；避免出现“WiFi 正常 (ADB)”的误导。
        if str(conn_value).lower() != "wifi":
            return {
                "status": "error",
                "message": "手机当前为 USB ADB 连接，请选择“有线 ADB”或在手机端重新用 WiFi 连接",
            }

        return {"status": "ok", "message": "WiFi 连接正常"}

    elif conn_type == "adb":
        # ADB 模式：测试设备连接
        if not check_adb():
            return {"status": "error", "message": "ADB 不可用"}

        if not device_serial:
            return {"status": "error", "message": "请先选择设备"}

        try:
            result = _run_adb("-s", device_serial, "shell", "echo", "ok", timeout=5)
            if result.returncode == 0 and "ok" in result.stdout:
                # 顺便设置 reverse，确保手机端 USB 模式可通过 localhost:<port> 访问到 PC 服务
                reverse_ok = setup_adb_reverse(device_serial)
                if reverse_ok:
                    return {"status": "ok", "message": f"ADB 连接正常，端口转发已设置 ({device_serial})"}
                return {"status": "error", "message": f"ADB 连接正常，但端口转发设置失败 ({device_serial})"}
            else:
                return {"status": "error", "message": "设备无响应"}
        except subprocess.TimeoutExpired:
            return {"status": "error", "message": "连接超时"}
        except Exception as e:
            return {"status": "error", "message": f"连接失败: {e}"}

    return {"status": "error", "message": "未知的连接类型"}


@app.post("/api/settings/browse")
async def browse_folder():
    global folder_select_result
    folder_select_result = None
    folder_select_event.clear()
    t = threading.Thread(target=_open_folder_dialog, daemon=True)
    t.start()
    folder_select_event.wait(timeout=60)
    if folder_select_result:
        return {"status": "ok", "path": folder_select_result}
    return {"status": "cancelled", "message": "未选择文件夹"}



# 扫描进度（统一用于 /api/settings/scan-* 与 /api/scan/*）
scan_progress = {
    "running": False,
    "phase": "",
    "current": "",
    "total": 0,
    "scanned": 0,
    "added": 0,
    "removed": 0,
    "start_time": None,
    "log": [],
}


def scan_local_photos():
    """后台扫描当前存储路径，重建数据库索引（使用 SHA-256）"""
    global scan_progress
    photos_dir = get_photos_dir()

    if not photos_dir.exists():
        scan_progress["running"] = False
        return

    scan_progress["phase"] = "scanning"
    scan_progress["start_time"] = datetime.now().timestamp()
    scan_progress["log"] = [f"开始扫描: {photos_dir}"]

    # 收集所有图片文件
    extensions = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".heic", ".mp4", ".mov", ".avi"}
    local_files = {}  # (album, sha256) -> {filename, size, mtime}
    all_files = []

    for root, _dirs, files in os.walk(str(photos_dir)):
        for f in files:
            ext = Path(f).suffix.lower()
            if ext in extensions:
                all_files.append(Path(root) / f)

    scan_progress["total"] = len(all_files)
    scan_progress["scanned"] = 0
    scan_progress["added"] = 0
    scan_progress["removed"] = 0

    # 第一步：扫描本地所有文件，计算 SHA-256
    for file_path in all_files:
        if not scan_progress["running"]:
            break
        try:
            sha256 = compute_file_hash(file_path)
            if not sha256:
                continue

            rel_path = file_path.relative_to(photos_dir)
            parts = str(rel_path).replace("\\", "/").split("/")
            album = parts[0] if len(parts) > 1 else "unsorted"
            filename = "/".join(parts[1:]) if len(parts) > 1 else parts[0]

            local_files[(album, sha256)] = {
                "filename": filename,
                "size": file_path.stat().st_size,
                "mtime": file_path.stat().st_mtime
            }

            scan_progress["scanned"] += 1
            scan_progress["current"] = filename
        except Exception:
            continue

    # 第二步：重建数据库（清空旧索引，再写入当前路径扫描结果）
    with db.lock:
        with db._get_connection() as conn:
            cursor = conn.cursor()

            # 记录重建前条数，用于统计删除数量
            cursor.execute("SELECT COUNT(*) FROM files")
            old_total = cursor.fetchone()[0]

            cursor.execute("DELETE FROM files")

            for (album, sha256), info in local_files.items():
                cursor.execute(
                    """INSERT OR REPLACE INTO files
                       (album, sha256, filename, size, mtime)
                       VALUES (?, ?, ?, ?, ?)""",
                    (album, sha256, info["filename"], info["size"], info["mtime"])
                )

            new_total = len(local_files)
            cursor.execute(
                "INSERT OR REPLACE INTO stats VALUES ('total', ?)",
                (str(new_total),)
            )
            conn.commit()

    added = new_total
    removed = old_total

    db.set_last_scan(datetime.now().isoformat())

    scan_progress["added"] = added
    scan_progress["removed"] = removed
    scan_progress["phase"] = "done"
    scan_progress["running"] = False
    scan_progress["current"] = f"完成 - 重建后总数: {new_total}"
    scan_progress["log"].append(
        f"扫描完成，已按当前路径重建索引。原记录: {old_total}，现记录: {new_total}"
    )


@app.post("/api/settings/scan-local")
async def scan_local_photos_api():
    """扫描本地照片并更新数据库"""
    global scan_progress

    if scan_progress["running"]:
        return {"status": "error", "message": "扫描正在进行中"}

    scan_progress["running"] = True
    scan_progress["phase"] = "scanning"
    scan_progress["current"] = "开始扫描..."
    scan_progress["total"] = 0
    scan_progress["scanned"] = 0
    scan_progress["added"] = 0
    scan_progress["removed"] = 0
    scan_progress["start_time"] = datetime.now().timestamp()
    scan_progress["log"] = []

    # 后台执行扫描
    t = threading.Thread(target=scan_local_photos, daemon=True)
    t.start()

    return {"status": "ok", "message": "扫描已开始"}


@app.get("/api/settings/scan-status")
async def get_scan_status_settings():
    """获取扫描状态"""
    return scan_progress


# ─── 本地扫描 API ────────────────────────────────────────
@app.post("/api/scan/start")
async def start_scan():
    """启动本地扫描，同步数据库与实际文件"""
    if scan_progress["running"]:
        return {"status": "error", "message": "扫描正在进行中"}
    return await scan_local_photos_api()


@app.get("/api/scan/status")
async def get_scan_status():
    """获取扫描进度"""
    stats = db.get_stats()
    return {
        "running": scan_progress["running"],
        "phase": scan_progress["phase"],
        "total": scan_progress["total"],
        "scanned": scan_progress["scanned"],
        "added": scan_progress["added"],
        "removed": scan_progress["removed"],
        "current": scan_progress["current"],
        "log": scan_progress["log"][-20:] if scan_progress["log"] else [],
        "db_total": db.get_count(),
        "db_last_scan": stats.get("last_scan"),
    }


# ─── 统计计数器 ────────────────────────────────────────────
check_stats = {"total": 0, "synced": 0, "not_synced": 0}
check_last_print = 0  # 上次打印时的计数
upload_stats = {"total": 0, "skipped": 0, "success": 0}
upload_last_print = 0  # 上次打印时的计数


def reset_stats():
    """重置统计计数器和最近同步列表"""
    global check_stats, check_last_print, upload_stats, upload_last_print, recent_synced_photos
    check_stats = {"total": 0, "synced": 0, "not_synced": 0}
    check_last_print = 0
    upload_stats = {"total": 0, "skipped": 0, "success": 0}
    upload_last_print = 0
    # 不再清空累计同步/跳过列表，累计内容只在服务器重启时清零


@app.post("/api/check_album")
async def check_album(items: list[dict]):
    """批量检查相册内是否已存在（相册内去重，支持 SHA-256）

    输入: [{"album": "Camera", "sha256": "xxx"}, ...] (推荐)
    或   [{"album": "Camera", "md5": "xxx"}, ...] (兼容旧版本)

    输出: {"album|hash": true/false, ...}
    """
    global check_stats, check_last_print
    if not items:
        return {}

    results = {}
    synced_count = 0
    not_synced_count = 0

    for item in items:
        album = item.get("album", "unsorted")

        # 兼容：优先 sha256，回退到 md5
        hash_value = item.get("sha256") or item.get("md5", "")
        key = f"{album}|{hash_value}"

        if not hash_value:
            results[key] = False
            not_synced_count += 1
            continue

        # 检查该相册内是否有该哈希
        in_album = db.has_in_album(album, hash_value)

        if in_album:
            # 验证文件是否存在
            with db.lock:
                with db._get_connection() as conn:
                    cursor = conn.cursor()
                    cursor.execute(
                        "SELECT filename FROM files WHERE album = ? AND sha256 = ?",
                        (album, hash_value)
                    )
                    row = cursor.fetchone()
                    if row:
                        filename = row[0]
                        file_path = get_photos_dir() / album / filename
                        if file_path.exists():
                            results[key] = True
                            synced_count += 1
                        else:
                            db.remove_from_album(album, hash_value)
                            results[key] = False
                            not_synced_count += 1
                    else:
                        results[key] = False
                        not_synced_count += 1
        else:
            results[key] = False
            not_synced_count += 1

    # 累计统计
    check_stats["total"] += len(items)
    check_stats["synced"] += synced_count
    check_stats["not_synced"] += not_synced_count

    return results


@app.post("/api/check")
async def check_files(hashes: list[str]):
    """旧接口：批量检查哈希是否已存在（兼容旧客户端）"""
    global check_stats
    if not hashes:
        return {}

    results = {}
    synced_count = 0
    not_synced_count = 0

    for h in hashes:
        found = False
        with db.lock:
            with db._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT album, filename FROM files WHERE sha256 = ?",
                    (h,)
                )
                rows = cursor.fetchall()

                for album, filename in rows:
                    file_path = get_photos_dir() / album / filename
                    if file_path.exists():
                        found = True
                        break

                # 清理已失效记录
                if not found and rows:
                    for album, _filename in rows:
                        db.remove_from_album(album, h)

        results[h] = found
        if found:
            synced_count += 1
        else:
            not_synced_count += 1

    check_stats["total"] += len(hashes)
    check_stats["synced"] += synced_count
    check_stats["not_synced"] += not_synced_count

    return results


@app.post("/api/check_manifest")
async def check_manifest(items: list[dict]):
    """按清单比对电脑端数据库是否已存在（album + filename + size）。"""
    if not items:
        return {}

    results = {}

    with db.lock:
        with db._get_connection() as conn:
            cursor = conn.cursor()
            for item in items:
                album = (item.get("album") or "unsorted").strip() or "unsorted"
                filename = (item.get("filename") or "").strip()
                try:
                    size = int(item.get("size") or 0)
                except (TypeError, ValueError):
                    size = 0

                key = f"{album}|{filename}|{size}"
                if not filename:
                    results[key] = False
                    continue

                cursor.execute(
                    "SELECT sha256, filename, size FROM files WHERE album = ? AND filename = ? LIMIT 1",
                    (album, filename),
                )
                row = cursor.fetchone()
                if not row:
                    results[key] = False
                    continue

                db_sha256 = row[0]
                db_filename = row[1]
                db_size = int(row[2] or 0)

                # 统一“已存在”口径：必须磁盘文件真实存在 + 文件大小一致
                file_path = get_photos_dir() / album / db_filename
                if not file_path.exists():
                    if db_sha256:
                        db.remove_from_album(album, db_sha256)
                    results[key] = False
                    continue

                results[key] = (db_size == size)

    return results


@app.get("/api/check/stats")
async def get_check_stats():
    """获取检查统计"""
    return check_stats


# ─── WiFi 同步 API ────────────────────────────────────────
@app.post("/api/wifi/scan")
async def wifi_scan_progress(
    device: str = Form(""),
    phase: str = Form("scanning"),
    scanned: int = Form(0),
    total: int = Form(0),
    sync_mode: str = Form("incremental"),
):
    """手机端扫描进度更新 - 自动同步本地文件与数据库"""
    # 首次扫描时，验证并清理数据库中不存在的文件记录
    if scanned == 1:
        _verify_and_clean_db()

    # 使用数据库中的数量
    pc_total = db.get_count()
    mode_value = (sync_mode or "incremental").strip().lower()
    if mode_value not in ("incremental", "full"):
        mode_value = "incremental"

    with wifi_status_lock:
        if scanned <= 1:
            wifi_sync_status["log"] = []
            wifi_sync_status["phone_log"] = []
        wifi_sync_status.update({
            "running": True,
            "phase": "scanning",
            "sync_mode": mode_value,
            "requested_sync_mode": mode_value,
            "pc_total": pc_total,
            "device": device or "未知设备",
            "phone_total": scanned,
            "need_sync": 0,
            "synced": 0,
            "skipped": 0,
            "failed": 0,
            "current": f"扫描中 {scanned}/{total}...",
            "start_time": None,
            "speed": 0.0,
            "bytes_sent": 0,
            "eta": 0,
        })

    if scanned <= 1:
        _wifi_sync_log(f"手机端开始扫描（{mode_value}）")
    elif total > 0 and (scanned == total or scanned % 500 == 0):
        _wifi_sync_log(f"扫描进度: {scanned}/{total}")
    return {"status": "ok"}


@app.post("/api/wifi/start")
async def wifi_sync_start(
    device: str = Form(""),
    phone_total: int = Form(0),
    need_sync: int = Form(0),
    connection_type: str = Form("wifi"),
    sync_mode: str = Form("incremental"),
):
    """手机端开始同步时调用，报告统计信息"""
    # 重置统计计数器
    reset_stats()

    pc_total = db.get_count()

    # 更新连接状态
    mode_value = (sync_mode or "incremental").strip().lower()
    if mode_value not in ("incremental", "full"):
        mode_value = "incremental"

    with wifi_status_lock:
        wifi_sync_status["log"] = []
        wifi_sync_status["phone_log"] = []
        wifi_sync_status["connected"] = True
        wifi_sync_status["pc_request_stop"] = False
        # 只有在“手机端发起同步”时才允许用 start 上报覆盖 connection_type。
        # 若 control_owner=pc（PC 发起），则保持 PC/手机 register/unregister 维护的实际连接来源。
        if wifi_sync_status.get("control_owner") != "pc":
            wifi_sync_status["control_owner"] = "phone"
            wifi_sync_status["connection_type"] = connection_type
        wifi_sync_status.update({
            "running": True,
            "phase": "syncing",
            "sync_mode": mode_value,
            "requested_sync_mode": mode_value,
            "pc_total": pc_total,
            "device": device or "未知设备",
            "phone_total": phone_total,
            "need_sync": need_sync,
            "synced": 0,
            "skipped": 0,
            "failed": 0,
            "current": "",
            "start_time": datetime.now().timestamp(),
            "speed": 0.0,
            "eta": 0,
        })
    _wifi_sync_log(
        f"同步开始（{mode_value}）: 设备={device or '未知设备'}，手机总数={phone_total}，需同步={need_sync}"
    )
    return {"status": "ok", "message": "同步已开始"}


@app.post("/api/wifi/progress")
async def wifi_sync_progress(
    current: str = Form(""),
    synced: int = Form(0),
    skipped: int = Form(0),
    failed: int = Form(0),
    bytes_sent: int = Form(0),
    speed_mbps: float = Form(-1.0),
    eta_seconds: int = Form(-1),
):
    """手机端上传过程中更新进度"""
    with wifi_status_lock:
        wifi_sync_status["current"] = current
        wifi_sync_status["synced"] = synced
        wifi_sync_status["skipped"] = skipped
        wifi_sync_status["failed"] = failed
        wifi_sync_status["bytes_sent"] = bytes_sent

    # 更新 PC 文件数量
    with wifi_status_lock:
        wifi_sync_status["pc_total"] = db.get_count()

    # 优先使用手机端实时上报的上传速度/剩余上传时间（两端统一口径）
    if speed_mbps >= 0 and eta_seconds >= 0:
        with wifi_status_lock:
            wifi_sync_status["speed"] = round(float(speed_mbps), 2)
            wifi_sync_status["eta"] = int(eta_seconds)
        return {"status": "ok"}

    # 计算速度和剩余时间 (MB/s)
    with wifi_status_lock:
        start = wifi_sync_status.get("start_time")
    if start and bytes_sent > 0:
        elapsed = datetime.now().timestamp() - start
        if elapsed > 0:
            # 字节转换为 MB/s
            speed_mb = (bytes_sent / 1024 / 1024) / elapsed
            with wifi_status_lock:
                wifi_sync_status["speed"] = round(speed_mb, 2)
            # 剩余时间基于文件数量估算
            with wifi_status_lock:
                remaining = wifi_sync_status["need_sync"] - synced - skipped - failed
                if remaining < 0:
                    remaining = 0
            if speed_mb > 0:
                # 估算平均每个文件的字节数
                avg_bytes = bytes_sent / synced if synced > 0 else 0
                remaining_bytes = avg_bytes * remaining
                with wifi_status_lock:
                    wifi_sync_status["eta"] = int(
                        remaining_bytes / 1024 / 1024 / speed_mb) if speed_mb > 0 else 0

    return {"status": "ok"}


@app.post("/api/wifi/stop")
async def wifi_sync_stop(message: str = Form("")):
    """手机端同步完成或取消时调用"""
    with wifi_status_lock:
        wifi_sync_status["running"] = False
        wifi_sync_status["phase"] = "done"
        wifi_sync_status["current"] = message or "同步已完成"
        # 停止同步不代表断开连接；连接状态由 register/unregister 维护
        wifi_sync_status["pc_request_stop"] = False
        wifi_sync_status["stop_requested_at"] = None
        wifi_sync_status["pc_request_sync"] = False
        # 同步结束后释放控制权，允许另一端重新发起来改变优先级。
        wifi_sync_status["control_owner"] = ""
    _wifi_sync_log(message or "同步已完成")
    _wifi_phone_log(message or "同步已完成")
    db.set_last_scan(datetime.now().isoformat())
    return {"status": "ok"}


@app.post("/api/wifi/log")
async def wifi_sync_log(message: str = Form("")):
    """手机端上报同步日志，供网页端显示与手机一致的内容。"""
    msg = (message or "").strip()
    if msg:
        _wifi_phone_log(msg)
    return {"status": "ok"}


def _prepare_full_sync_then_request(conn_type: str, prepare_token: int):
    """后台执行全量同步前置刷新，完成后再向手机发起同步请求。"""
    try:
        scan_local_photos()

        with wifi_status_lock:
            # 若期间被取消或被新的请求抢占，直接退出，不覆盖当前状态
            if prepare_token != full_prepare_token:
                return

            # 若手机端已发起并占用控制权，则 PC 端全量准备线程不应再覆盖状态。
            if _wifi_is_active_locked(wifi_sync_status) and wifi_sync_status.get(
                    "control_owner") == "phone":
                return

            wifi_sync_status["pc_request_sync"] = True
            # PC 端发起同步请求不应覆盖手机实际连接方式；
            # connection_type 由手机端 register/unregister 维护。
            wifi_sync_status["control_owner"] = "pc"
            wifi_sync_status["requested_sync_mode"] = "full"
            wifi_sync_status["sync_mode"] = "full"
            wifi_sync_status["running"] = False
            wifi_sync_status["phase"] = "requested"
            wifi_sync_status["phone_total"] = 0
            wifi_sync_status["need_sync"] = 0
            wifi_sync_status["synced"] = 0
            wifi_sync_status["skipped"] = 0
            wifi_sync_status["failed"] = 0
            wifi_sync_status["speed"] = 0.0
            wifi_sync_status["eta"] = 0
            wifi_sync_status["bytes_sent"] = 0
            wifi_sync_status["current"] = (
                f"数据库刷新完成（{scan_progress.get('scanned', 0)}/{scan_progress.get('total', 0)}），"
                "等待手机开始全量同步..."
            )
        _wifi_sync_log("全量同步前置数据库刷新完成，已通知手机开始同步")
    except Exception as e:
        with wifi_status_lock:
            if prepare_token != full_prepare_token:
                return
            wifi_sync_status["running"] = False
            wifi_sync_status["phase"] = ""
            wifi_sync_status["current"] = f"全量同步准备失败: {e}"
        _wifi_sync_log(f"全量同步准备失败: {e}")


@app.post("/api/wifi/request-sync")
async def request_sync(
    conn_type: str = Form(""),
    sync_mode: str = Form("incremental"),
):
    """PC 端请求手机开始同步"""
    global full_prepare_token
    mode_value = (sync_mode or "incremental").strip().lower()
    if mode_value not in ("incremental", "full"):
        return {"status": "error", "message": "无效的同步模式"}

    if mode_value == "full":
        # 若手机端正在同步（手机发起），PC 端不能抢占；请先停止再从 PC 端发起。
        with wifi_status_lock:
            if _wifi_is_active_locked(wifi_sync_status) and wifi_sync_status.get(
                    "control_owner") == "phone":
                return {"status": "error", "message": "手机端正在同步（手机发起），请先在手机端停止同步"}

        if scan_progress["running"]:
            return {"status": "error", "message": "全量同步前正在刷新数据库，请稍候"}

        # 全量模式：后台先刷新数据库，完成后再发请求给手机
        scan_progress["running"] = True
        scan_progress["phase"] = "scanning"
        scan_progress["current"] = "开始扫描..."
        scan_progress["total"] = 0
        scan_progress["scanned"] = 0
        scan_progress["added"] = 0
        scan_progress["removed"] = 0
        scan_progress["start_time"] = datetime.now().timestamp()
        scan_progress["log"] = []

        with wifi_status_lock:
            full_prepare_token += 1
            current_prepare_token = full_prepare_token

            wifi_sync_status["pc_request_sync"] = False
            wifi_sync_status["pc_request_stop"] = False
            wifi_sync_status["control_owner"] = "pc"
            wifi_sync_status["requested_sync_mode"] = "full"
            wifi_sync_status["sync_mode"] = "full"
            wifi_sync_status["running"] = False
            wifi_sync_status["phase"] = "preparing_full"
            wifi_sync_status["phone_total"] = 0
            wifi_sync_status["need_sync"] = 0
            wifi_sync_status["synced"] = 0
            wifi_sync_status["skipped"] = 0
            wifi_sync_status["failed"] = 0
            wifi_sync_status["speed"] = 0.0
            wifi_sync_status["eta"] = 0
            wifi_sync_status["bytes_sent"] = 0
            wifi_sync_status["log"] = []
            wifi_sync_status["phone_log"] = []
            wifi_sync_status["current"] = "正在刷新数据库 0/0..."

        _wifi_sync_log("PC 端发起全量同步请求，开始刷新数据库")

        t = threading.Thread(
            target=_prepare_full_sync_then_request,
            args=(conn_type, current_prepare_token),
            daemon=True,
        )
        t.start()

        return {"status": "ok", "message": "已开始刷新数据库，完成后将自动发起全量同步请求"}

    # 增量模式：如果正在全量准备，先取消该准备流程，避免状态被后台线程覆盖
    with wifi_status_lock:
        preparing_full = wifi_sync_status.get("phase") == "preparing_full"
    if scan_progress.get("running") and preparing_full:
        scan_progress["running"] = False
        with wifi_status_lock:
            full_prepare_token += 1

    # 若手机端正在同步（手机发起），PC 端不能抢占；请先停止再从 PC 端发起。
    with wifi_status_lock:
        if _wifi_is_active_locked(wifi_sync_status) and wifi_sync_status.get(
                "control_owner") == "phone":
            return {"status": "error", "message": "手机端正在同步（手机发起），请先在手机端停止同步"}

    # 设置请求标志，手机端轮询时会收到
    with wifi_status_lock:
        wifi_sync_status["pc_request_sync"] = True
        wifi_sync_status["pc_request_stop"] = False
        # PC 端点击“同步”仅表示发起请求，不应强行指定/覆盖手机的连接方式。
        # connection_type 用于展示实际连接来源，由手机端 register/unregister 更新。
        wifi_sync_status["control_owner"] = "pc"
        wifi_sync_status["requested_sync_mode"] = mode_value
        wifi_sync_status["sync_mode"] = mode_value

        # 进入请求中状态，避免沿用上次 done 造成“秒完成”错觉
        wifi_sync_status["running"] = False
        wifi_sync_status["phase"] = "requested"
        wifi_sync_status["phone_total"] = 0
        wifi_sync_status["need_sync"] = 0
        wifi_sync_status["synced"] = 0
        wifi_sync_status["skipped"] = 0
        wifi_sync_status["failed"] = 0
        wifi_sync_status["speed"] = 0.0
        wifi_sync_status["eta"] = 0
        wifi_sync_status["bytes_sent"] = 0
        wifi_sync_status["log"] = []
        wifi_sync_status["phone_log"] = []
        if mode_value == "full":
            wifi_sync_status["current"] = "已完成数据库刷新，等待手机开始全量同步..."
        else:
            wifi_sync_status["current"] = "已发送增量同步请求，等待手机响应..."

    _wifi_sync_log(f"PC 端发起{('全量' if mode_value == 'full' else '增量')}同步请求")

    action_text = "全量同步" if mode_value == "full" else "增量同步"
    return {"status": "ok", "message": f"已向手机发送{action_text}请求"}


@app.post("/api/wifi/cancel-request")
async def cancel_sync_request():
    """取消 PC 端发起但尚未开始的同步请求"""
    global full_prepare_token
    with wifi_status_lock:
        # 若当前控制权属于手机端，则 PC 端不允许取消/改写状态；只能先停止再重新发起。
        if _wifi_is_active_locked(wifi_sync_status) and wifi_sync_status.get(
                "control_owner") == "phone":
            return {"status": "error", "message": "手机端发起的同步进行中，电脑端无法取消；请先在手机端停止"}

        if wifi_sync_status.get("phase") == "preparing_full":
            scan_progress["running"] = False
            full_prepare_token += 1
            wifi_sync_status["pc_request_sync"] = False
            wifi_sync_status["pc_request_stop"] = False
            wifi_sync_status["phase"] = ""
            wifi_sync_status["current"] = "已取消全量准备"
            wifi_sync_status["requested_sync_mode"] = "incremental"
            wifi_sync_status["sync_mode"] = "incremental"
            wifi_sync_status["control_owner"] = ""
            return {"status": "ok", "message": "已取消全量同步准备"}

        if wifi_sync_status.get("phase") == "requested" and not wifi_sync_status.get("running"):
            wifi_sync_status["pc_request_sync"] = False
            wifi_sync_status["pc_request_stop"] = False
            wifi_sync_status["phase"] = ""
            wifi_sync_status["current"] = "已取消同步请求"
            wifi_sync_status["requested_sync_mode"] = "incremental"
            wifi_sync_status["sync_mode"] = "incremental"
            wifi_sync_status["control_owner"] = ""
            return {"status": "ok", "message": "已取消同步请求"}

        if wifi_sync_status.get("running"):
            return {"status": "error", "message": "同步已开始，请在手机端点击停止"}

    return {"status": "ok", "message": "当前无待处理同步请求"}


@app.post("/api/wifi/request-stop")
async def request_sync_stop():
    """PC 端请求手机停止同步。"""
    log_message = ""
    response = {"status": "ok", "message": "当前无进行中的同步任务"}

    with wifi_status_lock:
        phase = wifi_sync_status.get("phase", "")
        running = bool(wifi_sync_status.get("running", False))

        if phase in ("requested", "preparing_full") and not running:
            wifi_sync_status["pc_request_sync"] = False
            wifi_sync_status["pc_request_stop"] = False
            wifi_sync_status["phase"] = ""
            wifi_sync_status["current"] = "已取消同步请求"
            log_message = "PC 端取消了待执行的同步请求"
            response = {"status": "ok", "message": "已取消同步请求"}

        elif running or phase in ("syncing", "scanning"):
            wifi_sync_status["pc_request_stop"] = True
            wifi_sync_status["phase"] = "stopping"
            wifi_sync_status["current"] = "已请求停止，等待手机端确认..."
            wifi_sync_status["stop_requested_at"] = datetime.now().timestamp()
            log_message = "PC 端发起停止请求，等待手机端确认"
            response = {"status": "ok", "message": "已发送停止请求"}

    if log_message:
        _wifi_sync_log(log_message)

    return response


@app.get("/api/wifi/check-request")
async def check_sync_request():
    """手机端轮询检查是否需要开始同步"""
    with wifi_status_lock:
        request = wifi_sync_status.get("pc_request_sync", False)
        requested_mode = wifi_sync_status.get("requested_sync_mode", "incremental")
    if request:
        # 清除请求标志
        with wifi_status_lock:
            wifi_sync_status["pc_request_sync"] = False
    return {"request_sync": request, "sync_mode": requested_mode}


@app.get("/api/wifi/check-stop-request")
async def check_stop_request():
    """手机端轮询检查是否需要停止同步。"""
    with wifi_status_lock:
        request_stop = bool(wifi_sync_status.get("pc_request_stop", False))
    if request_stop:
        with wifi_status_lock:
            wifi_sync_status["pc_request_stop"] = False
    return {"request_stop": request_stop}


@app.get("/api/wifi/status")
async def wifi_sync_get_status():
    """获取 WiFi 同步进度"""
    with wifi_status_lock:
        # 兜底：若停止请求长时间未被手机确认，自动收敛状态，避免前端长期卡在“停止中”
        if wifi_sync_status.get("phase") == "stopping":
            stop_ts = wifi_sync_status.get("stop_requested_at")
            elapsed = (datetime.now().timestamp() - stop_ts) if stop_ts else 0
            if elapsed >= 3:
                wifi_sync_status["running"] = False
                wifi_sync_status["pc_request_stop"] = False
                wifi_sync_status["pc_request_sync"] = False
                wifi_sync_status["phase"] = "done"
                wifi_sync_status["current"] = "停止超过3秒无响应，已强制结束本次同步"
                wifi_sync_status["stop_requested_at"] = None
                wifi_sync_status["control_owner"] = ""

        snapshot = dict(wifi_sync_status)
    global recent_photos_list, skipped_photos_list, skipped_photos_lock
    with recent_photos_lock:
        recent = recent_photos_list[-10:]
        all_recent = list(recent_photos_list)
    with skipped_photos_lock:
        all_skipped = list(skipped_photos_list)
    return {
        **snapshot,
        "log": snapshot.get("log", [])[-200:],
        "phone_log": snapshot.get("phone_log", [])[-200:],
        "refresh_running": scan_progress.get("running", False),
        "refresh_total": scan_progress.get("total", 0),
        "refresh_scanned": scan_progress.get("scanned", 0),
        "refresh_current": scan_progress.get("current", ""),
        "recent_photos": recent,  # 最近 10 张
        "all_recent_photos": all_recent,  # 全部累计
        "all_skipped_photos": all_skipped,  # 全部累计
    }


@app.post("/api/upload")
async def upload_photo(
    file: UploadFile = File(...),
    file_hash: str = Form(""),
    original_name: str = Form(...),
    taken_date: str = Form(""),
    album: str = Form(""),
):
    """
    上传照片到特定相册（查重全部在电脑端完成）

    原子操作流程：
    1. 电脑端按客户端上报哈希做预检查（可跳过上传）
    2. 流式保存文件并由电脑端实算 SHA-256
    3. 电脑端按实算 SHA-256 终检查重（并发安全）
    4. 原子性地更新数据库
    """
    global upload_stats, upload_last_print, recent_synced_photos
    try:
        photos_dir = get_photos_dir()
        sub_dir = normalize_album_subdir(album)

        save_dir = photos_dir / sub_dir
        save_dir.mkdir(parents=True, exist_ok=True)

        # 相册名规范化（防止路径遍历攻击）
        if ".." in sub_dir or sub_dir.startswith("/"):
            return {"status": "error", "message": "非法的相册名"}

        safe_name = sanitize_filename(original_name)
        if not safe_name:
            return {"status": "error", "message": "非法文件名"}

        # 客户端哈希只用于电脑端预检查，最终仍以电脑端实算 SHA-256 为准
        candidate_hashes = normalize_client_hashes(file_hash)
        for h in candidate_hashes:
            existing_name = get_existing_filename_in_album(sub_dir, h)
            if existing_name:
                upload_stats["total"] += 1
                upload_stats["skipped"] += 1
                _add_current_sync_skipped(format_skip_entry(sub_dir, safe_name, existing_name))
                return {"status": "skipped", "message": "相册内已存在相同文件"}

        # 确定保存路径
        save_path = save_dir / safe_name
        if save_path.exists():
            stem = save_path.stem
            suffix = save_path.suffix
            counter = 1
            while save_path.exists():
                save_path = save_dir / f"{stem}_{counter}{suffix}"
                counter += 1

        filename = save_path.name

        # ─── 阶段2: 流式写入文件 + 计算 SHA-256 ───
        sha256_hash = hashlib.sha256()
        total_size = 0
        rate_limit_bps = get_upload_rate_limit_bps()
        throttle_start = time.monotonic()
        throttled_bytes = 0

        try:
            with open(save_path, "wb") as f:
                while True:
                    chunk = await file.read(64 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    sha256_hash.update(chunk)
                    total_size += len(chunk)

                    if rate_limit_bps > 0:
                        throttled_bytes += len(chunk)
                        expected_elapsed = throttled_bytes / rate_limit_bps
                        actual_elapsed = time.monotonic() - throttle_start
                        if expected_elapsed > actual_elapsed:
                            await asyncio.sleep(expected_elapsed - actual_elapsed)
        except Exception as write_err:
            # 写入失败，清理文件
            if save_path.exists():
                save_path.unlink()
            return {"status": "error", "message": f"文件保存失败: {write_err}"}

        # ─── 阶段3: 确定最终哈希值 ───
        # 最终哈希始终以服务端实算结果为准
        final_hash = sha256_hash.hexdigest()

        if candidate_hashes and final_hash not in candidate_hashes:
            logger.warning("Client hash differs from server SHA-256; using server result: %s", safe_name)

        # 再次检查去重（防止并发冲突）
        existing_name = get_existing_filename_in_album(sub_dir, final_hash)
        if existing_name:
            save_path.unlink()  # 删除重复文件
            upload_stats["total"] += 1
            upload_stats["skipped"] += 1
            _add_current_sync_skipped(format_skip_entry(sub_dir, filename, existing_name))
            return {"status": "skipped", "message": "相册内已存在相同文件"}

        # ─── 阶段4: 原子性地更新数据库 ───
        # 使用数据库锁确保并发安全
        file_mtime = save_path.stat().st_mtime
        success = db.add_to_album(sub_dir, final_hash, filename, total_size, file_mtime)
        if not success:
            # 数据库添加失败，删除已保存的文件
            save_path.unlink()
            upload_stats["total"] += 1
            upload_stats["failed"] = upload_stats.get("failed", 0) + 1
            return {"status": "error", "message": "数据库更新失败"}

        # 添加到全局累计同步列表（最多保留 2000 条）
        global recent_photos_list
        with recent_photos_lock:
            recent_photos_list.append(f"{sub_dir}/{filename}")
            if len(recent_photos_list) > 2000:
                recent_photos_list.pop(0)

        # 统计成功
        upload_stats["total"] += 1
        upload_stats["success"] += 1

        return {
            "status": "ok",
            "message": "上传成功",
            "path": f"{sub_dir}/{filename}",
            "sha256": final_hash,
            "size": total_size
        }
    except ConnectionResetError:
        return {"status": "error", "message": "连接被重置"}
    except Exception as e:
        logger.exception("Upload processing failed")
        return {"status": "error", "message": f"上传失败: {str(e)[:100]}"}


@app.get("/api/photos")
async def list_photos(page: int = 1, per_page: int = 50):
    """列出已同步的照片（直接扫描文件系统）"""
    photos_dir = get_photos_dir()
    all_files = []
    for root, _dirs, files in os.walk(str(photos_dir)):
        for fname in files:
            if Path(fname).suffix.lower() not in PHOTO_EXTS:
                continue
            filepath = Path(root) / fname
            try:
                rel_path = filepath.relative_to(photos_dir).as_posix()
                mtime = filepath.stat().st_mtime
                size = filepath.stat().st_size
                all_files.append({
                    "filename": rel_path,
                    "name": fname,
                    "size": size,
                    "mtime": mtime,
                })
            except Exception:
                pass

    # 按修改时间倒序
    all_files.sort(key=lambda x: x["mtime"], reverse=True)

    total = len(all_files)
    start_idx = (page - 1) * per_page
    page_files = all_files[start_idx:start_idx + per_page]

    photos = []
    for f in page_files:
        photos.append({
            "filename": f["filename"],
            "name": f["name"],
            "size": f["size"],
            "url": f"/api/photo/{f['filename']}",
        })

    return {
        "total": total,
        "page": page,
        "per_page": per_page,
        "pages": (total + per_page - 1) // per_page if total > 0 else 0,
        "photos": photos,
    }


@app.get("/api/skipped")
async def list_skipped(page: int = 1, per_page: int = 200):
    """列出本次同步跳过的照片（相册内已存在/去重跳过）。"""
    try:
        page = int(page or 1)
    except (TypeError, ValueError):
        page = 1
    try:
        per_page = int(per_page or 200)
    except (TypeError, ValueError):
        per_page = 200

    if page < 1:
        page = 1
    if per_page < 1:
        per_page = 1
    if per_page > 500:
        per_page = 500

    global current_sync_skipped_photos, current_sync_skipped_lock
    with current_sync_skipped_lock:
        items = list(current_sync_skipped_photos)

    # 最近的放前面
    items.reverse()

    total = len(items)
    start_idx = (page - 1) * per_page
    page_items = items[start_idx:start_idx + per_page]

    photos = []
    for p in page_items:
        name = Path(p).name
        photos.append({
            "filename": p,
            "name": name,
            "size": 0,
            "url": "",
        })

    return {
        "total": total,
        "page": page,
        "per_page": per_page,
        "pages": (total + per_page - 1) // per_page if total > 0 else 0,
        "photos": photos,
    }


@app.get("/api/photo/{path:path}")
async def get_photo(path: str):
    """按相对路径获取照片"""
    photos_root = get_photos_dir().resolve()
    photo_path = (photos_root / path).resolve()

    try:
        photo_path.relative_to(photos_root)
    except ValueError:
        raise HTTPException(status_code=400, detail="非法路径")

    if not photo_path.exists() or not photo_path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(str(photo_path))


@app.post("/api/adb/sync")
async def adb_start_sync(body: dict = Body(...)):
    """启动 PC 端 ADB 拉取同步"""
    serial = (body or {}).get("serial", "").strip()
    device_name = (body or {}).get("device", "").strip() or serial
    if not serial:
        raise HTTPException(status_code=400, detail="Missing serial")

    with adb_status_lock:
        if adb_sync_status.get("running"):
            return {"ok": False, "msg": "ADB sync already running"}
        adb_sync_status["running"] = True
        adb_sync_status["device"] = device_name

    _reset_current_sync_skipped()
    threading.Thread(target=_run_adb_sync, args=(serial, device_name), daemon=True).start()
    return {"ok": True}


@app.post("/api/adb/stop")
async def adb_stop_sync():
    """停止 PC 端 ADB 拉取同步"""
    with adb_status_lock:
        adb_sync_status["running"] = False
        adb_sync_status["phase"] = "stopping"
        adb_sync_status["current"] = "正在停止..."
    return {"ok": True}


@app.get("/api/adb/status")
async def adb_get_sync_status():
    """获取 PC 端 ADB 拉取同步状态"""
    with adb_status_lock:
        return {"ok": True, "status": dict(adb_sync_status)}


@app.get("/api/adb/devices")
async def adb_list_devices(include_emulators: bool = False):
    """刷新并返回 ADB 设备列表"""
    if not check_adb():
        return {"status": "error", "devices": [], "message": "ADB 不可用"}
    devices = get_adb_devices(include_emulators=include_emulators)
    return {"status": "ok", "devices": devices}


@app.post("/api/adb/setup-reverse")
async def adb_setup_reverse(serial: str = Form("")):
    """为指定设备设置 ADB reverse 端口转发"""
    if not check_adb():
        return {"status": "error", "message": "ADB 不可用"}

    if serial:
        # 为指定设备设置
        devices = [d for d in get_adb_devices(include_emulators=True) if d["serial"] == serial]
        if not devices:
            return {"status": "error", "message": f"设备 {serial} 未连接"}
    else:
        # 为所有设备设置
        devices = get_adb_devices()

    if not devices:
        return {"status": "error", "message": "未检测到 ADB 设备"}

    results = []
    for d in devices:
        success = setup_adb_reverse(d["serial"])
        results.append({
            "serial": d["serial"],
            "model": d["model"],
            "success": success,
        })

    success_count = sum(1 for r in results if r["success"])
    return {
        "status": "ok",
        "message": f"已为 {success_count}/{len(devices)} 个设备设置端口转发",
        "results": results,
    }


# ─── 启动入口 ────────────────────────────────────────────
def run_server():
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")

    requested_port = get_server_port()
    run_port = requested_port
    if not is_port_available("0.0.0.0", run_port):
        fallback_port = find_available_port(run_port + 1, max_tries=100)
        if fallback_port is None:
            raise RuntimeError(f"端口 {run_port} 已被占用，且未找到可用回退端口")
        run_port = fallback_port
        logger.warning("Requested port %s is busy; using %s", requested_port, run_port)
        print(f"端口 {requested_port} 被占用，本次使用 {run_port}")

    run_scheme = get_server_scheme()
    _verify_and_clean_db()
    if db.recovered and get_photos_dir().exists():
        scan_progress["running"] = True
        threading.Thread(target=scan_local_photos, daemon=True).start()
        logger.warning("Database rebuilt; rescanning photo index in background")

    ip = get_local_ip()
    logger.info("PhotoSync starting: data=%s database=%s port=%s recovered=%s", DATA_DIR, DB_FILE, run_port, db.recovered)
    if check_adb():
        for device in get_adb_devices():
            setup_adb_reverse(device["serial"])

    uvicorn_kwargs = {"app": app, "host": "0.0.0.0", "port": run_port, "log_level": "error", "access_log": False}
    if bool(config.data.get("tls_enabled", False)):
        cert_text = str(config.data.get("tls_cert_file", "") or "").strip()
        key_text = str(config.data.get("tls_key_file", "") or "").strip()
        cert_path = resolve_config_path(cert_text) if cert_text else None
        key_path = resolve_config_path(key_text) if key_text else None
        if cert_path and key_path and cert_path.exists() and key_path.exists():
            uvicorn_kwargs["ssl_certfile"] = str(cert_path)
            uvicorn_kwargs["ssl_keyfile"] = str(key_path)
        else:
            run_scheme = "http"
            logger.warning("TLS files are invalid; falling back to HTTP")

    server = uvicorn.Server(uvicorn.Config(**uvicorn_kwargs))
    server_thread = threading.Thread(target=server.run, name="PhotoSyncServer", daemon=False)
    server_thread.start()
    startup_deadline = time.monotonic() + 15
    while server_thread.is_alive() and not server.started:
        if time.monotonic() >= startup_deadline:
            server.should_exit = True
            server_thread.join()
            raise RuntimeError("PhotoSync 服务启动超时")
        time.sleep(0.05)
    if not server.started:
        server_thread.join()
        raise RuntimeError("PhotoSync 服务启动失败，请查看日志")

    print("PhotoSync 已启动")
    print(f"地址: {run_scheme}://{ip}:{run_port}")
    print(f"照片目录: {get_photos_dir().resolve()}")
    print("输入 quit 可关闭服务。")
    try:
        while server_thread.is_alive():
            try:
                command = input("photosync> ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print()
                command = "quit"
            if command == "quit":
                print("正在关闭 PhotoSync...")
                server.should_exit = True
                break
            if command:
                print("未知命令。可用命令: quit")
    finally:
        server.should_exit = True
        server_thread.join()
    print("PhotoSync 已关闭。")


if __name__ == "__main__":
    try:
        run_server()
    finally:
        db.close()
        instance_lock.release()
