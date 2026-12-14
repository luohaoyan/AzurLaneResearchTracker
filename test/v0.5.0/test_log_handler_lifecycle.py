"""窗口关闭、重新打开及后台线程日志投递的生命周期回归。"""

from threading import Thread, get_ident

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from core.utils.logger import get_std_logger
from ui.main_window import MainWindow
from ui.task_manager import get_gui_task_manager
from ui.widgets.log_drawer import GuiLogHandler


def gui_handlers():
    return [handler for handler in get_std_logger().handlers if isinstance(handler, GuiLogHandler)]


@pytest.fixture
def windows():
    app = QApplication.instance() or QApplication([])
    original = list(get_std_logger().handlers)
    opened = []

    def create():
        window = MainWindow()
        opened.append(window)
        return window

    yield create
    for window in opened:
        window.close()
    app.processEvents()
    assert get_std_logger().handlers == original


def send_from_worker(message):
    worker = Thread(target=get_std_logger().info, args=(message,))
    worker.start()
    worker.join(timeout=3)
    assert not worker.is_alive()


def test_initial_subscription_and_close(windows):
    before = list(get_std_logger().handlers)
    window = windows()
    drawer = window.log_drawer
    assert get_std_logger().handlers == [*before, drawer._handler]
    assert "GUI 主窗口骨架初始化完成" in drawer.log_text.toPlainText()
    assert window.close()
    assert get_std_logger().handlers == before
    previous = list(drawer._entries)
    get_std_logger().info("窗口关闭后的日志")
    QApplication.processEvents()
    assert drawer._entries == previous


def test_ten_windows_release_handlers(windows):
    original = gui_handlers()
    drawers = []
    for _ in range(10):
        window = windows()
        window.show()
        QApplication.processEvents()
        drawers.append(window.log_drawer)
        assert gui_handlers() == [*original, window.log_drawer._handler]
        assert window.close()
        assert gui_handlers() == original
    totals = [len(drawer._entries) for drawer in drawers]
    get_std_logger().info("全部关闭后的日志")
    QApplication.processEvents()
    assert [len(drawer._entries) for drawer in drawers] == totals


def test_two_subscribers_close_independently(windows):
    first, second = windows(), windows()
    first.show()
    second.show()
    get_std_logger().info("双窗口消息")
    for window in (first, second):
        assert window.log_drawer.log_text.toPlainText().count("双窗口消息") == 1
    assert first.close()
    get_std_logger().info("单窗口消息")
    assert "单窗口消息" not in first.log_drawer.log_text.toPlainText()
    assert second.log_drawer.log_text.toPlainText().count("单窗口消息") == 1


def test_install_is_idempotent(windows):
    window = windows()
    drawer = window.log_drawer
    original = gui_handlers()
    for _ in range(3):
        drawer.install_logging_handler()
    window.show()
    window.hide()
    window.show()
    assert gui_handlers() == original
    get_std_logger().info("重复安装测试")
    assert drawer.log_text.toPlainText().count("重复安装测试") == 1


def test_rejected_close_keeps_subscription(windows, monkeypatch):
    window = windows()
    window.show()
    original = gui_handlers()
    with monkeypatch.context() as busy:
        busy.setattr(get_gui_task_manager(), "is_running", lambda task_id=None: task_id == "library_crawler_update")
        assert not window.close()
        assert window.isVisible()
        assert gui_handlers() == original
        get_std_logger().info("装备更新仍在进行")
        assert "装备更新仍在进行" in window.log_drawer.log_text.toPlainText()
    assert window.close()


def test_worker_delivery_runs_on_gui_thread(windows):
    drawer = windows().log_drawer
    writes = []
    drawer.log_text.textChanged.connect(lambda: writes.append(get_ident()))
    send_from_worker("工作线程消息")
    assert not writes
    QApplication.processEvents()
    assert writes == [get_ident()]
    assert drawer.log_text.toPlainText().count("工作线程消息") == 1


def test_reopen_drops_previous_subscription_queue(windows):
    window = windows()
    window.show()
    send_from_worker("待处理的旧消息")
    assert window.close()
    get_std_logger().info("关闭期间的消息")
    window.show()
    send_from_worker("恢复订阅后的消息")
    QApplication.processEvents()
    text = window.log_drawer.log_text.toPlainText()
    assert "待处理的旧消息" not in text and "关闭期间的消息" not in text
    assert text.count("恢复订阅后的消息") == 1


def test_qt_destruction_without_close():
    app = QApplication.instance() or QApplication([])
    original = gui_handlers()
    window = MainWindow()
    assert gui_handlers() == [*original, window.log_drawer._handler]
    send_from_worker("销毁前排队的消息")
    window.deleteLater()
    QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
    assert gui_handlers() == original
    get_std_logger().info("销毁后的消息")
    app.processEvents()
