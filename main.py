import sys

from PySide6.QtWidgets import QApplication

from overlay import Overlay


def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(True)
    window = Overlay()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
