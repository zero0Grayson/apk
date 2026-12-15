import logging
import sys
import traceback
from multiprocessing import freeze_support
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from app.config import get_logs_dir, setup_logging
from app.gui import MainWindow


def main() -> None:
    freeze_support()
    logger = setup_logging()
    logger.info("APK 自动工坊启动")

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName("APK 自动工坊")

    def _handle_exception(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        details = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        logger.error("未捕获异常:\n%s", details)
        log_path = get_logs_dir() / "app.log"
        try:
            QMessageBox.critical(
                None,
                "程序遇到错误",
                f"发生未预期的错误：{exc_value}\n\n详细日志已保存到：\n{log_path}",
            )
        except Exception:
            pass

    sys.excepthook = _handle_exception

    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
