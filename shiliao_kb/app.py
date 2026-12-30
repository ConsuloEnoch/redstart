"""安装后的无控制台 GUI 入口。"""

from gui.electron_launcher import main

__all__ = ["main"]


if __name__ == "__main__":
    raise SystemExit(main())

