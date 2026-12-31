import argparse
import shutil
import subprocess
import sys
from pathlib import Path


SOL_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SOL_DIR.parent
OUTPUT_DIR = SOL_DIR / "output"
BUILD_DIR = SOL_DIR / ".build"
DIST_DIR = SOL_DIR / ".dist"
VENV_PYTHON = PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"


def run_in_venv():
    if sys.prefix != sys.base_prefix or not VENV_PYTHON.exists():
        return
    if Path(sys.executable).resolve() != VENV_PYTHON.resolve():
        result = subprocess.run([str(VENV_PYTHON), str(Path(__file__).resolve()), *sys.argv[1:]])
        raise SystemExit(result.returncode)


def remove_tree(path: Path):
    if path.exists():
        shutil.rmtree(path)


def build_command(name: str, browser: bool, bundle_adb: bool):
    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--clean",
        "--noconfirm",
        "--onefile",
        "--console" if browser else "--windowed",
        "--name",
        name,
        "--distpath",
        str(DIST_DIR),
        "--workpath",
        str(BUILD_DIR / "work"),
        "--specpath",
        str(BUILD_DIR / "spec"),
        "--paths",
        str(SOL_DIR),
        "--icon",
        str(SOL_DIR / "app.ico"),
        "--add-data",
        f"{SOL_DIR / 'app_server' / 'templates'};templates",
        "--add-data",
        f"{SOL_DIR / 'app_server' / 'static'};static",
        "--add-data",
        f"{SOL_DIR / 'app.ico'};.",
    ]
    if bundle_adb:
        command.extend(["--add-data", f"{SOL_DIR / 'ADB'};ADB"])
    if browser:
        command.extend(["--exclude-module", "webview", str(SOL_DIR / "browser_app.py")])
    else:
        command.extend([
            "--collect-all",
            "webview",
            "--collect-all",
            "pythonnet",
            "--collect-all",
            "clr_loader",
            "--hidden-import",
            "webview.platforms.edgechromium",
            str(SOL_DIR / "desktop_app.py"),
        ])
    return command


def publish(name: str) -> Path:
    built = DIST_DIR / f"{name}.exe"
    if not built.exists():
        raise FileNotFoundError(f"未找到打包结果: {built}")

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    allowed = {"PhotoSync.exe", "PhotoSyncBrowser.exe", "config.json", "config.invalid.json"}
    unexpected = [path.name for path in OUTPUT_DIR.iterdir() if path.name not in allowed]
    if unexpected:
        raise RuntimeError(f"output 中存在非必要文件: {', '.join(unexpected)}")

    output = OUTPUT_DIR / built.name
    shutil.copy2(built, output)
    return output


def main():
    run_in_venv()
    parser = argparse.ArgumentParser(description="构建 PhotoSync Windows 发行包")
    parser.add_argument("--browser", action="store_true", help="构建浏览器版")
    parser.add_argument("--external-adb", action="store_true", help="使用用户安装的 ADB，不随包分发")
    args = parser.parse_args()
    name = "PhotoSyncBrowser" if args.browser else "PhotoSync"
    bundle_adb = not args.external_adb and (SOL_DIR / "ADB").is_dir()
    if not args.external_adb and not bundle_adb:
        print("[*] 未提供内置 ADB。构建后将使用已配置的外部 adb.exe 或系统 PATH。")

    remove_tree(BUILD_DIR)
    remove_tree(DIST_DIR)
    try:
        subprocess.run(build_command(name, args.browser, bundle_adb), cwd=SOL_DIR, check=True)
        output = publish(name)
        print(f"[OK] 已生成: {output}")
    finally:
        remove_tree(BUILD_DIR)
        remove_tree(DIST_DIR)


if __name__ == "__main__":
    main()
