import base64, io, os, sys, time
from PySide6 import QtCore, QtGui, QtWidgets
from uagent import core
from uagent.runtime.session_store import SessionStore
from uagent.scheckgui_impl import mainwindow as mw, state, theme, font_loader as fl
from uagent.scheckgui_impl.config import GuiConfig
sys.path.insert(0, "tests")
import types
pt = types.ModuleType("pytest"); pt.importorskip = lambda n: None
class _M:
    def __getattr__(self, n): return lambda *a, **k: (lambda f: f)
pt.fixture = lambda *a, **k: a[0] if a and callable(a[0]) else (lambda f: f); pt.mark = _M(); sys.modules["pytest"] = pt
from test_gui_mainwindow import _IdleWorker
mw.ScheckWorker = _IdleWorker
state._log_buffer = io.StringIO()
app = QtWidgets.QApplication([])
left = fl.load_cached_fonts(); print("missing", [f.source[-22:] for f in left], "emoji font now", QtGui.QFontDatabase.applicationEmojiFontFamilies())
app.setFont(theme.text_font(state._UI_FONT_SIZES_MAC[1] if sys.platform == "darwin" else 10))
app.setStyleSheet(theme._GUI_STYLESHEET)
store = SessionStore(os.path.join(os.environ["UAGENT_STATE_DIR"], "s.sqlite3"))
for t in ("売上.csvを集計して、月別の表にして", "Fix the login test on macOS", "週報の下書きを作って 🎉"):
    x = store.create_session(project="agentcli", entry_point="gui", project_path=os.getcwd()); store.append_message(x.session_id, "user", t)
core.session_store = store; core.session_id = x.session_id
win = mw.MainWindow(GuiConfig("", "", None)); win.show(); win.resize(1000, 640)
done = []
d = fl.FontDownloader(win, lambda: (win._apply_font_size(1), done.append(1)))
t0 = time.time(); d.start(left)
while not done and time.time() - t0 < 120: app.processEvents(); time.sleep(0.02)
print("fonts", {type(w).__name__+":"+w.objectName(): QtGui.QFontInfo(w.font()).family() for w in (win._btn, win._status_label, win._sidebar.list, win._sidebar.search, win._sidebar.all_folders, win._mode_btn, win.menuBar(), win._output, win._input)})
print("downloaded", bool(done), round(time.time() - t0, 1), "left", [f.family for f in fl.load_cached_fonts()], "emoji", QtGui.QFontDatabase.applicationEmojiFontFamilies(), "colour", fl.draws_colour_emoji("Noto Color Emoji"), QtGui.QFontInfo(app.font()).family())
win._output.clear(); state._log_buffer.write("[TOOL] read_file path=売上.csv 📄\n\n1月から3月までの売上をまとめました。合計は 6,000 円です 😀🎉✅\nThe trend is steady, so next month should land near 4,000. 🚀\n\n| 月 | 売上 |\n| 1月 | 1,000 |\n"); win._update_ui_from_log(); app.processEvents(); time.sleep(0.3); app.processEvents()
b = QtCore.QByteArray(); f = QtCore.QBuffer(b); f.open(QtCore.QIODevice.WriteOnly); win.grab().toImage().scaledToWidth(1000, QtCore.Qt.SmoothTransformation).save(f, "PNG")
s = base64.b64encode(bytes(b)).decode()
for i in range(0, len(s), 4000): print("SHOT:" + s[i:i+4000])
sys.stdout.flush(); os._exit(0)
