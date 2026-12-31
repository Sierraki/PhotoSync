import argparse
import webbrowser

from desktop_app import DesktopServer, server_app


def main():
    parser = argparse.ArgumentParser(description="在系统浏览器中使用 PhotoSync")
    parser.add_argument("--no-open", action="store_true", help="启动服务后手动打开浏览器")
    args = parser.parse_args()

    controller = DesktopServer()
    try:
        url = controller.start()
        print(f"PhotoSync 已启动：{url}", flush=True)
        print("输入 quit 或按 Ctrl+C 可关闭服务。", flush=True)
        if not args.no_open:
            try:
                webbrowser.open(url)
            except Exception:
                server_app.logger.exception("Failed to open PhotoSync in the browser")

        while controller.thread.is_alive():
            if input("photosync> ").strip().lower() == "quit":
                break
        return 0
    except (EOFError, KeyboardInterrupt):
        return 0
    except Exception as exc:
        server_app.logger.exception("Browser startup failed")
        print(f"PhotoSync 启动失败：{exc}", flush=True)
        return 1
    finally:
        controller.stop()


if __name__ == "__main__":
    raise SystemExit(main())
