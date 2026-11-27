"""ClipSnip main window."""

from __future__ import annotations

import os
import queue
import threading
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, Qt, QFileSystemWatcher, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QFont, QKeySequence, QShortcut
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QInputDialog, QLabel, QListWidget, QListWidgetItem,
    QMainWindow, QMessageBox, QPushButton, QSizePolicy, QSlider, QSpinBox, QSplitter,
    QStackedWidget, QStyle, QVBoxLayout, QWidget,
)

from . import APP_NAME, __version__, media
from .paths import app_dir, source_dir, target_dir
from .project import Project, SnippetCapture, list_projects


class ExtractionWorker(QObject):
    """Runs ffmpeg jobs one at a time on a background thread."""

    job_started = Signal(object)
    job_done = Signal(object, object)    # job, written path
    job_failed = Signal(object, str)

    def __init__(self) -> None:
        super().__init__()
        self._queue: queue.Queue = queue.Queue()
        self.pending = 0
        threading.Thread(target=self._loop, daemon=True).start()

    def submit(self, project: Project, job: media.SnippetJob) -> None:
        self.pending += 1
        self._queue.put((project, job))

    def _loop(self) -> None:
        while True:
            project, job = self._queue.get()
            self.job_started.emit(job)
            try:
                written = media.extract_snippet(job)
                project.log_snippet(job, written)
                self.job_done.emit(job, written)
            except Exception as exc:  # report every failure to the UI
                self.job_failed.emit(job, str(exc))


class SeekSlider(QSlider):
    """Slider that jumps straight to where you click."""

    seek_requested = Signal(int)

    def __init__(self) -> None:
        super().__init__(Qt.Orientation.Horizontal)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.maximum() > 0:
            value = QStyle.sliderValueFromPosition(
                self.minimum(), self.maximum(), int(event.position().x()), self.width())
            self.setValue(value)
            self.seek_requested.emit(value)
        super().mousePressEvent(event)


class MainWindow(QMainWindow):
    SKIP_MS = 5000

    def __init__(self) -> None:
        super().__init__()
        self.settings = QSettings(str(app_dir() / "clipsnip.ini"), QSettings.Format.IniFormat)
        self.project: Project | None = None
        self.current_source: Path | None = None
        self.capture = SnippetCapture(preroll_ms=int(self.settings.value("preroll_s", 5)) * 1000)

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.audio.setVolume(float(self.settings.value("volume", 0.8)))

        self.worker = ExtractionWorker()
        self.worker.job_started.connect(self._on_job_started)
        self.worker.job_done.connect(self._on_job_done)
        self.worker.job_failed.connect(self._on_job_failed)

        self._build_ui()
        self._build_menu()
        self._connect_player()

        self.watcher = QFileSystemWatcher([str(source_dir())], self)
        self.watcher.directoryChanged.connect(lambda _: self.refresh_sources())

        self.rec_timer = QTimer(self)
        self.rec_timer.setInterval(100)
        self.rec_timer.timeout.connect(self._update_rec_label)

        self.refresh_sources()
        last = self.settings.value("last_project", "")
        if last and (target_dir() / last).is_dir():
            self.set_project(Project(last))
        else:
            self.set_project(None)
        self.resize(1200, 760)

    # ----------------------------------------------------------------- UI --
    def _build_ui(self) -> None:
        self.setWindowTitle(APP_NAME)

        # Left: source files
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.addWidget(QLabel("<b>Source files</b>"))
        self.source_list = QListWidget()
        self.source_list.itemActivated.connect(self._on_source_activated)
        self.source_list.itemClicked.connect(self._on_source_activated)
        lv.addWidget(self.source_list, 1)
        row = QHBoxLayout()
        btn_refresh = QPushButton("Refresh")
        btn_refresh.clicked.connect(self.refresh_sources)
        btn_src = QPushButton("Open folder")
        btn_src.clicked.connect(lambda: os.startfile(source_dir()))
        row.addWidget(btn_refresh)
        row.addWidget(btn_src)
        lv.addLayout(row)

        # Centre: player
        centre = QWidget()
        cv = QVBoxLayout(centre)
        cv.setContentsMargins(0, 0, 0, 0)
        self.media_title = QLabel("No file selected")
        self.media_title.setStyleSheet("font-weight: bold;")
        cv.addWidget(self.media_title)

        self.display = QStackedWidget()
        self.display.setMinimumSize(480, 270)
        self.display.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.placeholder = QLabel()
        self.placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.placeholder.setStyleSheet("background:#1e1e1e; color:#bbb; font-size:16px;")
        self.video = QVideoWidget()
        self.video.setStyleSheet("background:black;")
        self.display.addWidget(self.placeholder)
        self.display.addWidget(self.video)
        self.player.setVideoOutput(self.video)
        cv.addWidget(self.display, 1)

        pos_row = QHBoxLayout()
        self.pos_label = QLabel("00:00")
        self.slider = SeekSlider()
        self.slider.setEnabled(False)
        self.slider.seek_requested.connect(self.player.setPosition)
        self.slider.sliderMoved.connect(self.player.setPosition)
        self.dur_label = QLabel("00:00")
        pos_row.addWidget(self.pos_label)
        pos_row.addWidget(self.slider, 1)
        pos_row.addWidget(self.dur_label)
        cv.addLayout(pos_row)

        ctl = QHBoxLayout()
        st = self.style()
        self.btn_back = QPushButton(st.standardIcon(QStyle.StandardPixmap.SP_MediaSeekBackward), " 5s")
        self.btn_back.setToolTip("Back 5 seconds (Left arrow)")
        self.btn_back.clicked.connect(lambda: self.skip(-self.SKIP_MS))
        self.btn_play = QPushButton(st.standardIcon(QStyle.StandardPixmap.SP_MediaPlay), " Play")
        self.btn_play.setToolTip("Play / pause (Space)")
        self.btn_play.clicked.connect(self.toggle_play)
        self.btn_fwd = QPushButton(st.standardIcon(QStyle.StandardPixmap.SP_MediaSeekForward), " 5s")
        self.btn_fwd.setToolTip("Forward 5 seconds (Right arrow)")
        self.btn_fwd.clicked.connect(lambda: self.skip(self.SKIP_MS))
        self.btn_stop = QPushButton(st.standardIcon(QStyle.StandardPixmap.SP_MediaStop), "")
        self.btn_stop.setToolTip("Stop and rewind")
        self.btn_stop.clicked.connect(self.player.stop)
        for b in (self.btn_back, self.btn_play, self.btn_fwd, self.btn_stop):
            ctl.addWidget(b)
        ctl.addSpacing(12)
        ctl.addWidget(QLabel("Volume"))
        vol = QSlider(Qt.Orientation.Horizontal)
        vol.setRange(0, 100)
        vol.setValue(int(self.audio.volume() * 100))
        vol.setMaximumWidth(120)
        vol.valueChanged.connect(self._on_volume)
        ctl.addWidget(vol)
        ctl.addStretch(1)
        cv.addLayout(ctl)

        snip = QHBoxLayout()
        self.btn_snip = QPushButton()
        self.btn_snip.setMinimumHeight(44)
        f = QFont(self.btn_snip.font())
        f.setPointSize(f.pointSize() + 3)
        f.setBold(True)
        self.btn_snip.setFont(f)
        self.btn_snip.setToolTip("Start / stop a snippet (S). Esc cancels.")
        self.btn_snip.clicked.connect(self.toggle_snippet)
        snip.addWidget(self.btn_snip, 1)
        snip.addSpacing(8)
        snip.addWidget(QLabel("Look back"))
        self.preroll = QSpinBox()
        self.preroll.setRange(0, 60)
        self.preroll.setSuffix(" s")
        self.preroll.setValue(self.capture.preroll_ms // 1000)
        self.preroll.setToolTip("How far before the Start press the snippet begins")
        self.preroll.valueChanged.connect(self._on_preroll)
        snip.addWidget(self.preroll)
        cv.addLayout(snip)
        self.rec_label = QLabel("")
        self.rec_label.setStyleSheet("color:#c62828; font-weight:bold;")
        cv.addWidget(self.rec_label)
        self._update_snip_button()

        # Right: project snippets
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        self.project_label = QLabel()
        self.project_label.setWordWrap(True)
        rv.addWidget(self.project_label)
        self.snippet_list = QListWidget()
        self.snippet_list.setToolTip("Double-click to play in your default player")
        self.snippet_list.itemActivated.connect(
            lambda item: os.startfile(item.data(Qt.ItemDataRole.UserRole)))
        rv.addWidget(self.snippet_list, 1)
        prow = QHBoxLayout()
        btn_new = QPushButton("New project…")
        btn_new.clicked.connect(self.new_project)
        btn_open = QPushButton("Open project…")
        btn_open.clicked.connect(self.open_project)
        self.btn_proj_folder = QPushButton("Open folder")
        self.btn_proj_folder.clicked.connect(lambda: self.project and os.startfile(self.project.folder))
        prow.addWidget(btn_new)
        prow.addWidget(btn_open)
        prow.addWidget(self.btn_proj_folder)
        rv.addLayout(prow)

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(centre)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([240, 700, 280])

        body = QWidget()
        bl = QVBoxLayout(body)
        bl.addWidget(split)
        self.setCentralWidget(body)
        self.statusBar().showMessage("Ready")

        for key, fn in (
            (Qt.Key.Key_Space, self.toggle_play),
            (Qt.Key.Key_S, self.toggle_snippet),
            (Qt.Key.Key_Escape, self.cancel_snippet),
            (Qt.Key.Key_Left, lambda: self.skip(-self.SKIP_MS)),
            (Qt.Key.Key_Right, lambda: self.skip(self.SKIP_MS)),
        ):
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.ShortcutContext.WindowShortcut)
            sc.activated.connect(fn)

    def _build_menu(self) -> None:
        m = self.menuBar().addMenu("&Project")
        for text, shortcut, fn in (
            ("&New project…", QKeySequence.StandardKey.New, self.new_project),
            ("&Open project…", QKeySequence.StandardKey.Open, self.open_project),
        ):
            a = QAction(text, self)
            a.setShortcut(shortcut)
            a.triggered.connect(fn)
            m.addAction(a)
        m.addSeparator()
        a = QAction("E&xit", self)
        a.triggered.connect(self.close)
        m.addAction(a)
        h = self.menuBar().addMenu("&Help")
        a = QAction("&How to use", self)
        a.triggered.connect(self._show_help)
        h.addAction(a)

    def _connect_player(self) -> None:
        p = self.player
        p.positionChanged.connect(self._on_position)
        p.durationChanged.connect(self._on_duration)
        p.playbackStateChanged.connect(self._on_state)
        p.hasVideoChanged.connect(self._on_has_video)
        p.mediaStatusChanged.connect(self._on_media_status)
        p.errorOccurred.connect(self._on_player_error)

    # ----------------------------------------------------------- projects --
    def set_project(self, project: Project | None) -> None:
        self.project = project
        self.btn_proj_folder.setEnabled(project is not None)
        if project:
            self.settings.setValue("last_project", project.name)
            self.project_label.setText(f"<b>Project:</b> {project.name}<br>"
                                       f"<small>{project.folder}</small>")
            self.setWindowTitle(f"{APP_NAME} – {project.name}")
        else:
            self.project_label.setText("<b>No project</b><br><small>Create or open one to start snipping.</small>")
            self.setWindowTitle(APP_NAME)
        self.refresh_snippets()
        self._update_snip_button()

    def new_project(self) -> bool:
        name, ok = QInputDialog.getText(self, "New project", "Project name:")
        if not ok or not name.strip():
            return False
        try:
            project = Project.create_or_open(name)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "New project", str(exc))
            return False
        self.set_project(project)
        self.statusBar().showMessage(f"Project '{project.name}' ready – snippets go to {project.folder}", 6000)
        return True

    def open_project(self) -> None:
        names = list_projects()
        if not names:
            if QMessageBox.question(self, "Open project", "There are no projects yet. Create one?") \
                    == QMessageBox.StandardButton.Yes:
                self.new_project()
            return
        current = names.index(self.project.name) if self.project and self.project.name in names else 0
        name, ok = QInputDialog.getItem(self, "Open project", "Project:", names, current, False)
        if ok and name:
            self.set_project(Project(name))

    def refresh_snippets(self) -> None:
        self.snippet_list.clear()
        if not self.project:
            return
        for path in self.project.snippet_files():
            item = QListWidgetItem(path.name)
            item.setData(Qt.ItemDataRole.UserRole, str(path))
            self.snippet_list.addItem(item)
        self.snippet_list.scrollToBottom()

    # ------------------------------------------------------------ sources --
    def refresh_sources(self) -> None:
        selected = self.current_source.name if self.current_source else None
        self.source_list.clear()
        folder = source_dir()
        files = sorted((p for p in folder.iterdir() if p.is_file() and media.is_media(p)),
                       key=lambda p: p.name.lower()) if folder.is_dir() else []
        for p in files:
            item = QListWidgetItem(("🎵 " if media.is_audio(p) else "🎬 ") + p.name)
            item.setData(Qt.ItemDataRole.UserRole, str(p))
            self.source_list.addItem(item)
            if p.name == selected:
                item.setSelected(True)
        if not files:
            item = QListWidgetItem(f"(no media – put files in\n{folder})")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.source_list.addItem(item)

    def _on_source_activated(self, item: QListWidgetItem) -> None:
        path = item.data(Qt.ItemDataRole.UserRole)
        if path and Path(path) != self.current_source:
            self.load_source(Path(path))

    def load_source(self, path: Path) -> None:
        if self.project is None:
            QMessageBox.information(self, APP_NAME, "Create a project first – snippets are saved into it.")
            if not self.new_project():
                return
        if self.capture.active:
            self.stop_snippet()
        self.current_source = path
        self.media_title.setText(path.name)
        self.placeholder.setText(f"🎵\n\n{path.name}" if media.is_audio(path) else "Loading…")
        self.display.setCurrentWidget(self.placeholder)
        self.player.setSource(QUrl.fromLocalFile(str(path)))
        self.player.play()
        self._update_snip_button()

    # ------------------------------------------------------------- player --
    def toggle_play(self) -> None:
        if self.current_source is None:
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def skip(self, delta_ms: int) -> None:
        if self.current_source is None:
            return
        dur = self.player.duration()
        pos = max(0, self.player.position() + delta_ms)
        self.player.setPosition(min(pos, dur) if dur > 0 else pos)

    def _on_position(self, pos: int) -> None:
        if not self.slider.isSliderDown():
            self.slider.setValue(pos)
        self.pos_label.setText(media.format_time(pos))

    def _on_duration(self, dur: int) -> None:
        self.slider.setRange(0, max(0, dur))
        self.slider.setEnabled(dur > 0)
        self.dur_label.setText(media.format_time(dur))

    def _on_state(self, state) -> None:
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        icon = QStyle.StandardPixmap.SP_MediaPause if playing else QStyle.StandardPixmap.SP_MediaPlay
        self.btn_play.setIcon(self.style().standardIcon(icon))
        self.btn_play.setText(" Pause" if playing else " Play")

    def _on_has_video(self, has_video: bool) -> None:
        if has_video:
            self.display.setCurrentWidget(self.video)
        else:
            self.display.setCurrentWidget(self.placeholder)
            if self.current_source:
                self.placeholder.setText(f"🎵\n\n{self.current_source.name}")

    def _on_media_status(self, status) -> None:
        if status == QMediaPlayer.MediaStatus.EndOfMedia and self.capture.active:
            self.stop_snippet(end_ms=self.player.duration())

    def _on_player_error(self, _error, message: str) -> None:
        self.statusBar().showMessage(f"Playback error: {message}", 10000)
        if self.current_source:
            self.placeholder.setText(f"Could not play\n{self.current_source.name}\n\n{message}")
            self.display.setCurrentWidget(self.placeholder)

    def _on_volume(self, value: int) -> None:
        self.audio.setVolume(value / 100)
        self.settings.setValue("volume", value / 100)

    # ----------------------------------------------------------- snippets --
    def _on_preroll(self, seconds: int) -> None:
        self.capture.preroll_ms = seconds * 1000
        self.settings.setValue("preroll_s", seconds)
        self._update_snip_button()

    def toggle_snippet(self) -> None:
        if self.capture.active:
            self.stop_snippet()
        else:
            self.start_snippet()

    def start_snippet(self) -> None:
        if self.current_source is None or self.project is None:
            self.statusBar().showMessage("Select a source file first", 4000)
            return
        start = self.capture.begin(self.current_source, self.player.position())
        self.rec_timer.start()
        self._update_rec_label()
        self._update_snip_button()
        self.statusBar().showMessage(f"Snippet started at {media.format_time(start, True)}")

    def stop_snippet(self, end_ms: int | None = None) -> None:
        if not self.capture.active:
            return
        self.rec_timer.stop()
        self.rec_label.setText("")
        end = self.player.position() if end_ms is None else end_ms
        try:
            source, start, end = self.capture.finish(end)
        except ValueError as exc:
            self.statusBar().showMessage(f"Snippet discarded: {exc}", 8000)
            self._update_snip_button()
            return
        job = self.project.new_job(source, start, end, reserved=self.worker.pending)
        self.worker.submit(self.project, job)
        self._update_snip_button()
        self.statusBar().showMessage(
            f"Saving snippet {media.format_time(start, True)} → {media.format_time(end, True)} …")

    def cancel_snippet(self) -> None:
        if self.capture.active:
            self.capture.cancel()
            self.rec_timer.stop()
            self.rec_label.setText("")
            self._update_snip_button()
            self.statusBar().showMessage("Snippet cancelled", 4000)

    def _update_snip_button(self) -> None:
        if self.capture.active:
            self.btn_snip.setText("■  Stop snippet")
            self.btn_snip.setStyleSheet("background:#c62828; color:white;")
        else:
            self.btn_snip.setText(f"●  Start snippet  (from {self.capture.preroll_ms // 1000}s ago)")
            self.btn_snip.setStyleSheet("")
        self.btn_snip.setEnabled(self.current_source is not None and self.project is not None)

    def _update_rec_label(self) -> None:
        if self.capture.start_ms is None:
            return
        length = self.player.position() - self.capture.start_ms
        self.rec_label.setText(
            f"● Capturing from {media.format_time(self.capture.start_ms, True)}  –  "
            f"length {media.format_time(max(0, length), True)}")

    def _on_job_started(self, job: media.SnippetJob) -> None:
        self.statusBar().showMessage(f"Saving {job.output.name} …")

    def _on_job_done(self, job: media.SnippetJob, written: Path) -> None:
        self.worker.pending -= 1
        note = "" if written.suffix == job.output.suffix else f" (saved as {written.suffix} – original format not writable)"
        self.statusBar().showMessage(f"Saved {written.name}{note}", 8000)
        if self.project and written.parent == self.project.folder:
            self.refresh_snippets()

    def _on_job_failed(self, job: media.SnippetJob, error: str) -> None:
        self.worker.pending -= 1
        self.statusBar().showMessage(f"Failed to save {job.output.name}", 8000)
        QMessageBox.warning(self, "Snippet failed", f"Could not save {job.output.name}:\n\n{error[-1500:]}")

    # --------------------------------------------------------------- misc --
    def _show_help(self) -> None:
        QMessageBox.information(self, f"{APP_NAME} {__version__}", (
            f"1. Put audio/video files in:\n   {source_dir()}\n\n"
            "2. Create a project (Project → New). Snippets are saved to\n"
            f"   {target_dir()}\\<project name>\n\n"
            "3. Click a source file to load it, then play / seek through it.\n\n"
            "4. When you hear something you want, press Start snippet (S). The snippet "
            "begins from the look-back time before you pressed it (5s by default). "
            "Press Stop snippet (S) when it's done. Esc cancels.\n\n"
            "Keys: Space play/pause, ←/→ skip 5s."))

    def closeEvent(self, event) -> None:
        if self.capture.active:
            self.stop_snippet()
        if self.worker.pending > 0:
            if QMessageBox.question(
                    self, APP_NAME, f"{self.worker.pending} snippet(s) still saving. Quit anyway?") \
                    != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        self.player.stop()
        super().closeEvent(event)


def run() -> int:
    import sys

    from .paths import ensure_app_folders

    ensure_app_folders()
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    window = MainWindow()
    window.show()
    return app.exec()
