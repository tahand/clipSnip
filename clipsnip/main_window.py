"""ClipSnip main window: a two-stage workflow, Split then Clip."""

from __future__ import annotations

import os
import queue
import threading
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QRect, QSettings, Qt, QFileSystemWatcher, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QColor, QFont, QKeySequence, QPainter, QShortcut
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QDoubleSpinBox, QHBoxLayout, QInputDialog, QLabel, QListWidget, QListWidgetItem,
    QMainWindow, QMessageBox, QPushButton, QSizePolicy, QSlider, QSpinBox, QSplitter,
    QStackedWidget, QStyle, QStyleOptionSlider, QVBoxLayout, QWidget,
)

from . import APP_NAME, __version__, media
from .paths import source_dir, app_dir, target_dir
from .project import (
    CLIP, SPLIT, STAGES, Project, Stage, check_clip, check_split, list_projects, media_files,
)


@dataclass
class Task:
    """One stage action: the cuts it needs (a split is two cuts, a clip is one,
    an auto clip is one per section)."""

    project: Project
    stage: Stage
    jobs: list[media.CutJob]
    auto: dict | None = None    # quiet settings, when made by auto clip

    @property
    def keys(self) -> list[str]:
        return [str(j.output.with_suffix("")).lower() for j in self.jobs]


@dataclass
class QuietScan:
    """Find the sections of a file that are separated by quiet."""

    project: Project
    stage: Stage
    source: Path
    quiet_s: float
    threshold_db: int


def _names(paths: list[Path]) -> str:
    names = [p.name for p in paths]
    return ", ".join(names) if len(names) <= 3 else f"{names[0]} … {names[-1]} ({len(names)} files)"


class CutWorker(QObject):
    """Runs ffmpeg tasks one at a time on a background thread."""

    task_started = Signal(object)
    task_done = Signal(object, object)    # task, list of written paths
    task_failed = Signal(object, str)
    scan_done = Signal(object, object)    # scan, list of (start_ms, end_ms)
    scan_failed = Signal(object, str)

    def __init__(self) -> None:
        super().__init__()
        self._queue: queue.Queue = queue.Queue()
        self.pending = 0
        self.reserved: set[str] = set()   # outputs of queued tasks (main thread only)
        threading.Thread(target=self._loop, daemon=True).start()

    def submit(self, task: Task) -> None:
        self.pending += 1
        self.reserved.update(task.keys)
        self._queue.put(task)

    def submit_scan(self, scan: QuietScan) -> None:
        self.pending += 1
        self._queue.put(scan)

    def finished(self, task: Task | QuietScan) -> None:
        self.pending -= 1
        if isinstance(task, Task):
            self.reserved.difference_update(task.keys)

    def _loop(self) -> None:
        while True:
            task = self._queue.get()
            if isinstance(task, QuietScan):
                try:
                    self.scan_done.emit(task, media.find_sound_sections(
                        task.source, task.quiet_s, task.threshold_db))
                except Exception as exc:
                    self.scan_failed.emit(task, str(exc))
                continue
            self.task_started.emit(task)
            try:
                written = [media.cut(job) for job in task.jobs]
                task.project.log(task.stage, task.jobs, written, task.auto)
                self.task_done.emit(task, written)
            except Exception as exc:  # report every failure to the UI
                self.task_failed.emit(task, str(exc))


class SeekSlider(QSlider):
    """Slider that jumps straight to where you click, and can shade a start–end range."""

    seek_requested = Signal(int)

    def __init__(self) -> None:
        super().__init__(Qt.Orientation.Horizontal)
        self._marks: tuple[int, int] | None = None
        self.setMinimumHeight(26)

    def set_marks(self, marks: tuple[int, int] | None) -> None:
        self._marks = marks
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.maximum() > 0:
            value = QStyle.sliderValueFromPosition(
                self.minimum(), self.maximum(), int(event.position().x()), self.width())
            self.setValue(value)
            self.seek_requested.emit(value)
        super().mousePressEvent(event)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._marks is None or self.maximum() <= 0:
            return
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        handle = self.style().subControlRect(QStyle.ComplexControl.CC_Slider, opt,
                                             QStyle.SubControl.SC_SliderHandle, self)
        span = self.width() - handle.width()

        def x(value: int) -> int:
            return handle.width() // 2 + QStyle.sliderPositionFromValue(
                self.minimum(), self.maximum(), max(self.minimum(), min(value, self.maximum())), span)

        start, end = (x(v) for v in self._marks)
        p = QPainter(self)
        p.fillRect(QRect(start, 2, max(1, end - start), self.height() - 4), QColor(46, 125, 50, 70))
        p.fillRect(QRect(start - 1, 0, 3, self.height()), QColor(46, 125, 50))
        p.fillRect(QRect(end - 1, 0, 3, self.height()), QColor(198, 40, 40))
        p.end()


class MainWindow(QMainWindow):
    SKIP_MS = 5000
    NUDGE_MS = 1000
    CHECK_END_MS = 3000
    CONFIRM_SECTIONS = 20   # auto clip asks before writing more files than this

    def __init__(self) -> None:
        super().__init__()
        self.settings = QSettings(str(app_dir() / "clipsnip.ini"), QSettings.Format.IniFormat)
        self.project: Project | None = None
        self.stage: Stage = SPLIT
        self.current_file: Path | None = None
        self.clip_start_ms = 0
        self.clip_end_ms: int | None = None   # None = end of file
        self._stop_at_ms: int | None = None   # preview playback stops here

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.audio.setVolume(float(self.settings.value("volume", 0.8)))

        self.worker = CutWorker()
        self.worker.task_started.connect(self._on_task_started)
        self.worker.task_done.connect(self._on_task_done)
        self.worker.task_failed.connect(self._on_task_failed)
        self.worker.scan_done.connect(self._on_scan_done)
        self.worker.scan_failed.connect(self._on_scan_failed)

        self._build_ui()
        self._build_menu()
        self._connect_player()

        self.watcher = QFileSystemWatcher(self)
        self.watcher.directoryChanged.connect(lambda _: self._refresh_lists())

        last = self.settings.value("last_project", "")
        self.project = Project(last) if last and (target_dir() / last).is_dir() else None
        stage_key = self.settings.value("last_stage", SPLIT.key)
        self.set_project(self.project, next((s for s in STAGES if s.key == stage_key), SPLIT))
        self.resize(1200, 780)

    # ----------------------------------------------------------------- UI --
    def _build_ui(self) -> None:
        self.setWindowTitle(APP_NAME)

        # Top: workflow stages
        stage_bar = QHBoxLayout()
        stage_bar.addWidget(QLabel("<b>Workflow:</b>"))
        self.stage_group = QButtonGroup(self)
        self.stage_group.setExclusive(True)
        for i, stage in enumerate(STAGES):
            if i:
                stage_bar.addWidget(QLabel("→"))
            b = QPushButton(f"{stage.number}. {stage.title}")
            b.setCheckable(True)
            b.setMinimumWidth(110)
            b.setToolTip(f"{stage.description}  (Ctrl+{stage.number})")
            self.stage_group.addButton(b, i)
            stage_bar.addWidget(b)
        self.stage_group.idClicked.connect(lambda i: self.set_stage(STAGES[i]))
        stage_bar.addSpacing(12)
        self.stage_hint = QLabel()
        self.stage_hint.setStyleSheet("color:#555;")
        stage_bar.addWidget(self.stage_hint, 1)

        # Left: the stage's input files
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        self.input_label = QLabel()
        self.input_label.setWordWrap(True)
        lv.addWidget(self.input_label)
        self.input_list = QListWidget()
        self.input_list.itemActivated.connect(self._on_input_activated)
        self.input_list.itemClicked.connect(self._on_input_activated)
        lv.addWidget(self.input_list, 1)
        row = QHBoxLayout()
        btn_refresh = QPushButton("Refresh")
        btn_refresh.clicked.connect(self._refresh_lists)
        btn_in = QPushButton("Open folder")
        btn_in.clicked.connect(lambda: self._open_folder(self._input_dir()))
        row.addWidget(btn_refresh)
        row.addWidget(btn_in)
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
        self.slider.seek_requested.connect(self.seek)
        self.slider.sliderMoved.connect(self.seek)
        self.dur_label = QLabel("00:00")
        pos_row.addWidget(self.pos_label)
        pos_row.addWidget(self.slider, 1)
        pos_row.addWidget(self.dur_label)
        cv.addLayout(pos_row)

        ctl = QHBoxLayout()
        st = self.style()
        self.btn_back = QPushButton(st.standardIcon(QStyle.StandardPixmap.SP_MediaSeekBackward), " 5s")
        self.btn_back.setToolTip("Back 5 seconds (Left arrow, Shift+Left for 1s)")
        self.btn_back.clicked.connect(lambda: self.skip(-self.SKIP_MS))
        self.btn_play = QPushButton(st.standardIcon(QStyle.StandardPixmap.SP_MediaPlay), " Play")
        self.btn_play.setToolTip("Play / pause (Space)")
        self.btn_play.clicked.connect(self.toggle_play)
        self.btn_fwd = QPushButton(st.standardIcon(QStyle.StandardPixmap.SP_MediaSeekForward), " 5s")
        self.btn_fwd.setToolTip("Forward 5 seconds (Right arrow, Shift+Right for 1s)")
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

        big = QFont(self.font())
        big.setPointSize(big.pointSize() + 3)
        big.setBold(True)
        self.actions = QStackedWidget()
        self.actions.addWidget(self._build_split_panel(big))
        self.actions.addWidget(self._build_clip_panel(big))
        cv.addWidget(self.actions)
        cv.addLayout(self._build_auto_row())

        # Right: the project and the stage's output files
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        self.project_label = QLabel()
        self.project_label.setWordWrap(True)
        rv.addWidget(self.project_label)
        self.output_label = QLabel()
        self.output_label.setWordWrap(True)
        rv.addWidget(self.output_label)
        self.output_list = QListWidget()
        self.output_list.setToolTip("Double-click to play in your default player")
        self.output_list.itemActivated.connect(
            lambda item: os.startfile(item.data(Qt.ItemDataRole.UserRole)))
        self.output_list.itemSelectionChanged.connect(self._update_buttons)
        rv.addWidget(self.output_list, 1)
        self.btn_next_stage = QPushButton()
        self.btn_next_stage.clicked.connect(self.send_to_next_stage)
        rv.addWidget(self.btn_next_stage)
        prow = QHBoxLayout()
        btn_new = QPushButton("New project…")
        btn_new.clicked.connect(self.new_project)
        btn_open = QPushButton("Open project…")
        btn_open.clicked.connect(self.open_project)
        self.btn_out_folder = QPushButton("Open folder")
        self.btn_out_folder.clicked.connect(
            lambda: self.project and self._open_folder(self.project.output_dir(self.stage)))
        prow.addWidget(btn_new)
        prow.addWidget(btn_open)
        prow.addWidget(self.btn_out_folder)
        rv.addLayout(prow)

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(centre)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([250, 690, 280])

        body = QWidget()
        bl = QVBoxLayout(body)
        bl.addLayout(stage_bar)
        bl.addWidget(split, 1)
        self.setCentralWidget(body)
        self.statusBar().showMessage("Ready")

        for key, fn in (
            (Qt.Key.Key_Space, self.toggle_play),
            (Qt.Key.Key_Left, lambda: self.skip(-self.SKIP_MS)),
            (Qt.Key.Key_Right, lambda: self.skip(self.SKIP_MS)),
            (QKeySequence("Shift+Left"), lambda: self.skip(-self.NUDGE_MS)),
            (QKeySequence("Shift+Right"), lambda: self.skip(self.NUDGE_MS)),
            (Qt.Key.Key_X, self.split_here),
            (Qt.Key.Key_I, self.set_clip_start),
            (Qt.Key.Key_O, self.set_clip_end),
            (Qt.Key.Key_P, self.preview_clip),
            (QKeySequence("Ctrl+S"), self.save_clip),
            (Qt.Key.Key_A, self.auto_clip),
            (QKeySequence("Ctrl+1"), lambda: self.set_stage(SPLIT)),
            (QKeySequence("Ctrl+2"), lambda: self.set_stage(CLIP)),
        ):
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.ShortcutContext.WindowShortcut)
            sc.activated.connect(fn)

    def _build_split_panel(self, big: QFont) -> QWidget:
        panel = QWidget()
        v = QVBoxLayout(panel)
        v.setContentsMargins(0, 4, 0, 0)
        self.btn_split = QPushButton()
        self.btn_split.setMinimumHeight(44)
        self.btn_split.setFont(big)
        self.btn_split.setToolTip("Split the file at the current position into two new files (X)")
        self.btn_split.clicked.connect(self.split_here)
        v.addWidget(self.btn_split)
        note = QLabel("Creates <i>name</i>_part1 (start → here) and <i>name</i>_part2 (here → end). "
                      "The source file is not changed.")
        note.setStyleSheet("color:#555;")
        v.addWidget(note)
        return panel

    def _build_clip_panel(self, big: QFont) -> QWidget:
        panel = QWidget()
        v = QVBoxLayout(panel)
        v.setContentsMargins(0, 4, 0, 0)
        row = QHBoxLayout()
        self.btn_set_start = QPushButton("[  Set start here")
        self.btn_set_start.setToolTip("Cut away everything before the current position (I)")
        self.btn_set_start.clicked.connect(self.set_clip_start)
        self.btn_set_end = QPushButton("Set end here  ]")
        self.btn_set_end.setToolTip("Cut away everything after the current position (O)")
        self.btn_set_end.clicked.connect(self.set_clip_end)
        self.btn_go_start = QPushButton("Go to start")
        self.btn_go_start.clicked.connect(lambda: self.seek(self.clip_start_ms))
        self.btn_check_end = QPushButton("▶ Check end")
        self.btn_check_end.setToolTip(f"Play the last {self.CHECK_END_MS // 1000}s up to the end mark")
        self.btn_check_end.clicked.connect(self.check_clip_end)
        self.btn_preview = QPushButton("▶ Preview clip")
        self.btn_preview.setToolTip("Play from the start mark to the end mark (P)")
        self.btn_preview.clicked.connect(self.preview_clip)
        self.btn_reset = QPushButton("Reset")
        self.btn_reset.setToolTip("Back to the whole file")
        self.btn_reset.clicked.connect(self.reset_clip)
        for b in (self.btn_set_start, self.btn_set_end, self.btn_go_start, self.btn_check_end,
                  self.btn_preview, self.btn_reset):
            row.addWidget(b)
        v.addLayout(row)
        self.clip_label = QLabel()
        v.addWidget(self.clip_label)
        self.btn_save_clip = QPushButton("✓  Save clip")
        self.btn_save_clip.setMinimumHeight(44)
        self.btn_save_clip.setFont(big)
        self.btn_save_clip.setToolTip("Save the part between the start and end marks (Ctrl+S)")
        self.btn_save_clip.clicked.connect(self.save_clip)
        v.addWidget(self.btn_save_clip)
        return panel

    def _build_auto_row(self) -> QHBoxLayout:
        """Auto clip controls, shared by both stages."""
        self.quiet_seconds = QDoubleSpinBox()
        self.quiet_seconds.setRange(0.2, 600)
        self.quiet_seconds.setDecimals(1)
        self.quiet_seconds.setSingleStep(0.5)
        self.quiet_seconds.setSuffix(" s")
        self.quiet_seconds.setValue(float(self.settings.value("quiet_seconds", 2.0)))
        self.quiet_seconds.setToolTip("Cut wherever the audio stays quiet for at least this long")
        self.quiet_db = QSpinBox()
        self.quiet_db.setRange(-90, -5)
        self.quiet_db.setSuffix(" dB")
        self.quiet_db.setValue(int(self.settings.value("quiet_db", -35)))
        self.quiet_db.setToolTip("Sound below this level counts as quiet. Raise it (e.g. -25) if background "
                                 "noise hides the pauses; lower it (e.g. -50) if soft speech is cut away.")
        for box, key in ((self.quiet_seconds, "quiet_seconds"), (self.quiet_db, "quiet_db")):
            box.setKeyboardTracking(False)
            box.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
            box.valueChanged.connect(lambda value, key=key: self.settings.setValue(key, value))
            box.editingFinished.connect(box.clearFocus)   # give the shortcut keys back
        self.btn_auto = QPushButton("Auto clip")
        self.btn_auto.setToolTip("Find the quiet parts of the whole file, leave them out and save each "
                                 "section between them as its own file (A)")
        self.btn_auto.clicked.connect(self.auto_clip)
        row = QHBoxLayout()
        row.addWidget(QLabel("<b>Auto clip</b> where quiet for at least"))
        row.addWidget(self.quiet_seconds)
        row.addWidget(QLabel("below"))
        row.addWidget(self.quiet_db)
        row.addWidget(self.btn_auto)
        row.addStretch(1)
        return row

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
        p.errorOccurred.connect(self._on_player_error)

    def _open_folder(self, folder: Path | None) -> None:
        if folder is None:
            return
        folder.mkdir(parents=True, exist_ok=True)
        os.startfile(folder)

    # ------------------------------------------------- projects and stages --
    def _input_dir(self) -> Path | None:
        if self.stage == SPLIT:
            return source_dir()
        return self.project.input_dir(self.stage) if self.project else None

    def set_project(self, project: Project | None, stage: Stage | None = None) -> None:
        self.project = project
        if project:
            project.ensure_folders()
            self.settings.setValue("last_project", project.name)
            self.project_label.setText(f"<b>Project:</b> {project.name}<br><small>{project.folder}</small>")
            self.setWindowTitle(f"{APP_NAME} – {project.name}")
        else:
            self.project_label.setText("<b>No project</b><br><small>Create or open one to start.</small>")
            self.setWindowTitle(APP_NAME)
        self.set_stage(stage or self.stage, force=True)

    def set_stage(self, stage: Stage, force: bool = False) -> None:
        if stage == self.stage and not force:
            return
        self.stage = stage
        self.settings.setValue("last_stage", stage.key)
        self.stage_group.button(STAGES.index(stage)).setChecked(True)
        self.stage_hint.setText(stage.description)
        self.actions.setCurrentIndex(STAGES.index(stage))

        input_dir = self._input_dir()
        if self.current_file and (input_dir is None or self.current_file.parent != input_dir):
            self.unload_file()

        if stage == SPLIT:
            self.input_label.setText("<b>Source files</b>")
        else:
            prev = STAGES[stage.number - 2]
            self.input_label.setText(f"<b>Files from {prev.number}. {prev.title}</b>")
        if self.project:
            self.output_label.setText(f"<b>{stage.number}. {stage.title} output</b> "
                                      f"<small>({stage.folder}\\)</small>")
        else:
            self.output_label.setText("")
        if stage.number < len(STAGES):
            nxt = STAGES[stage.number]
            self.btn_next_stage.setText(f"{nxt.title} the selected file  →")
            self.btn_next_stage.setVisible(True)
        else:
            self.btn_next_stage.setVisible(False)

        dirs = self.watcher.directories()
        if dirs:
            self.watcher.removePaths(dirs)
        watch = [d for d in (input_dir, self.project and self.project.output_dir(stage)) if d and d.is_dir()]
        if watch:
            self.watcher.addPaths([str(d) for d in watch])
        self._refresh_lists()
        self._update_buttons()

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
        self.statusBar().showMessage(f"Project '{project.name}' ready – files go to {project.folder}", 6000)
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

    def _refresh_lists(self) -> None:
        self._refresh_inputs()
        self._refresh_outputs()

    def _refresh_inputs(self) -> None:
        self.input_list.clear()
        folder = self._input_dir()
        if folder is None:
            item = QListWidgetItem("(create or open a project first)")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.input_list.addItem(item)
            return
        files = media_files(folder)
        for p in files:
            item = QListWidgetItem(("🎵 " if media.is_audio(p) else "🎬 ") + p.name)
            item.setData(Qt.ItemDataRole.UserRole, str(p))
            self.input_list.addItem(item)
            if p == self.current_file:
                item.setSelected(True)
        if not files:
            hint = f"put files in\n{folder}" if self.stage == SPLIT else \
                f"use stage {self.stage.number - 1} to make some"
            item = QListWidgetItem(f"(no media – {hint})")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.input_list.addItem(item)

    def _refresh_outputs(self) -> None:
        selected = {i.data(Qt.ItemDataRole.UserRole) for i in self.output_list.selectedItems()}
        self.output_list.clear()
        if not self.project:
            return
        for path in self.project.output_files(self.stage):
            item = QListWidgetItem(path.name)
            item.setData(Qt.ItemDataRole.UserRole, str(path))
            self.output_list.addItem(item)
            if str(path) in selected:
                item.setSelected(True)
        self._update_buttons()

    def send_to_next_stage(self) -> None:
        items = self.output_list.selectedItems()
        if not items or self.stage.number >= len(STAGES):
            return
        path = Path(items[0].data(Qt.ItemDataRole.UserRole))
        self.set_stage(STAGES[self.stage.number])
        self.load_file(path)

    # -------------------------------------------------------------- files --
    def _on_input_activated(self, item: QListWidgetItem) -> None:
        path = item.data(Qt.ItemDataRole.UserRole)
        if path and Path(path) != self.current_file:
            self.load_file(Path(path))

    def load_file(self, path: Path) -> None:
        if self.project is None:
            QMessageBox.information(self, APP_NAME, "Create a project first – your files are saved into it.")
            if not self.new_project():
                return
        self.current_file = path
        self.reset_clip(quiet=True)
        self.media_title.setText(path.name)
        self.placeholder.setText(f"🎵\n\n{path.name}" if media.is_audio(path) else "Loading…")
        self.display.setCurrentWidget(self.placeholder)
        self.player.setSource(QUrl.fromLocalFile(str(path)))
        self.player.play()
        self._refresh_inputs()
        self._update_buttons()

    def unload_file(self) -> None:
        self.player.stop()
        self.player.setSource(QUrl())
        self.current_file = None
        self._stop_at_ms = None
        self.media_title.setText("No file selected")
        self.placeholder.setText("")
        self.display.setCurrentWidget(self.placeholder)
        self.slider.set_marks(None)
        self._update_buttons()

    # ------------------------------------------------------------- player --
    def toggle_play(self) -> None:
        if self.current_file is None:
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self._stop_at_ms = None
            self.player.play()

    def seek(self, pos: int) -> None:
        self._stop_at_ms = None
        self.player.setPosition(pos)

    def skip(self, delta_ms: int) -> None:
        if self.current_file is None:
            return
        dur = self.player.duration()
        pos = max(0, self.player.position() + delta_ms)
        self.seek(min(pos, dur) if dur > 0 else pos)

    def _on_position(self, pos: int) -> None:
        if not self.slider.isSliderDown():
            self.slider.setValue(pos)
        self.pos_label.setText(media.format_time(pos, with_ms=True))
        if self._stop_at_ms is not None and pos >= self._stop_at_ms:
            self._stop_at_ms = None
            self.player.pause()
        self._update_split_button()

    def _on_duration(self, dur: int) -> None:
        self.slider.setRange(0, max(0, dur))
        self.slider.setEnabled(dur > 0)
        self.dur_label.setText(media.format_time(dur, with_ms=True))
        self._update_clip_marks()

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
            if self.current_file:
                self.placeholder.setText(f"🎵\n\n{self.current_file.name}")

    def _on_player_error(self, _error, message: str) -> None:
        self.statusBar().showMessage(f"Playback error: {message}", 10000)
        if self.current_file:
            self.placeholder.setText(f"Could not play\n{self.current_file.name}\n\n{message}")
            self.display.setCurrentWidget(self.placeholder)

    def _on_volume(self, value: int) -> None:
        self.audio.setVolume(value / 100)
        self.settings.setValue("volume", value / 100)

    # ------------------------------------------------------ stage 1: split --
    def split_here(self) -> None:
        if self.stage != SPLIT or self.current_file is None or self.project is None:
            return
        at = self.player.position()
        try:
            check_split(at, self.player.duration())
        except ValueError as exc:
            self.statusBar().showMessage(str(exc), 6000)
            return
        self.player.pause()
        jobs = self.project.split_jobs(self.current_file, at, taken=self.worker.reserved)
        self.worker.submit(Task(self.project, SPLIT, jobs))
        self.statusBar().showMessage(
            f"Splitting {self.current_file.name} at {media.format_time(at, True)} → "
            f"{jobs[0].output.name}, {jobs[1].output.name} …")

    def _update_split_button(self) -> None:
        self.btn_split.setText(f"✂  Split here  (at {media.format_time(self.player.position(), True)})"
                               if self.current_file else "✂  Split here")

    # ------------------------------------------------------- stage 2: clip --
    def _clip_end(self) -> int:
        return self.player.duration() if self.clip_end_ms is None else self.clip_end_ms

    def set_clip_start(self) -> None:
        if self.stage != CLIP or self.current_file is None:
            return
        pos = self.player.position()
        if pos >= self._clip_end() - 100:
            self.statusBar().showMessage("The start must be before the end mark", 5000)
            return
        self.clip_start_ms = pos
        self._update_clip_marks()

    def set_clip_end(self) -> None:
        if self.stage != CLIP or self.current_file is None:
            return
        pos = self.player.position()
        if pos <= self.clip_start_ms + 100:
            self.statusBar().showMessage("The end must be after the start mark", 5000)
            return
        dur = self.player.duration()
        self.clip_end_ms = None if dur > 0 and pos >= dur - 50 else pos
        self._update_clip_marks()

    def reset_clip(self, quiet: bool = False) -> None:
        self.clip_start_ms = 0
        self.clip_end_ms = None
        self._update_clip_marks()
        if not quiet:
            self.statusBar().showMessage("Clip reset to the whole file", 3000)

    def preview_clip(self) -> None:
        if self.stage != CLIP or self.current_file is None:
            return
        self.player.setPosition(self.clip_start_ms)
        self._stop_at_ms = self.clip_end_ms
        self.player.play()

    def check_clip_end(self) -> None:
        if self.current_file is None:
            return
        end = self._clip_end()
        self.player.setPosition(max(self.clip_start_ms, end - self.CHECK_END_MS))
        self._stop_at_ms = self.clip_end_ms
        self.player.play()

    def save_clip(self) -> None:
        if self.stage != CLIP or self.current_file is None or self.project is None:
            return
        if self.clip_start_ms == 0 and self.clip_end_ms is None:
            self.statusBar().showMessage("Set a start or end mark first – the clip would be the whole file", 6000)
            return
        try:
            check_clip(self.clip_start_ms, self._clip_end())
        except ValueError as exc:
            self.statusBar().showMessage(str(exc), 6000)
            return
        job = self.project.clip_job(self.current_file, self.clip_start_ms, self.clip_end_ms,
                                    taken=self.worker.reserved)
        self.worker.submit(Task(self.project, CLIP, [job]))
        self.statusBar().showMessage(f"Saving clip {job.output.name} …")

    def _update_clip_marks(self) -> None:
        has = self.current_file is not None and self.stage == CLIP
        self.slider.set_marks((self.clip_start_ms, self._clip_end()) if has and self.player.duration() > 0 else None)
        if not has:
            self.clip_label.setText("Load a file, then mark where the clip should start and end.")
            return
        end_text = "end of file" if self.clip_end_ms is None else media.format_time(self.clip_end_ms, True)
        length = max(0, self._clip_end() - self.clip_start_ms)
        self.clip_label.setText(
            f"<span style='color:#2e7d32'><b>Start</b> {media.format_time(self.clip_start_ms, True)}</span>"
            f"&nbsp;&nbsp;&nbsp;<span style='color:#c62828'><b>End</b> {end_text}</span>"
            f"&nbsp;&nbsp;&nbsp;<b>Length</b> {media.format_time(length, True)}")

    # ---------------------------------------------------------- auto clip --
    def auto_clip(self) -> None:
        if self.current_file is None or self.project is None:
            return
        self.quiet_seconds.interpretText()
        self.quiet_db.interpretText()
        self.player.pause()
        self.worker.submit_scan(QuietScan(self.project, self.stage, self.current_file,
                                          self.quiet_seconds.value(), self.quiet_db.value()))
        self.statusBar().showMessage(f"Looking for quiet parts in {self.current_file.name} …")

    def _on_scan_done(self, scan: QuietScan, sections: list[tuple[int, int | None]]) -> None:
        self.worker.finished(scan)
        limits = f"{scan.quiet_s:g}s or more below {scan.threshold_db} dB"
        if not sections:
            self.statusBar().showMessage(f"{scan.source.name} is quiet throughout ({limits}) – nothing to save", 8000)
            return
        if sections == [(0, None)]:
            self.statusBar().showMessage(f"No quiet parts found in {scan.source.name} ({limits})", 8000)
            return
        if len(sections) > self.CONFIRM_SECTIONS and QMessageBox.question(
                self, "Auto clip", f"This will save {len(sections)} files from {scan.source.name}. Continue?") \
                != QMessageBox.StandardButton.Yes:
            self.statusBar().showMessage("Auto clip cancelled", 5000)
            return
        jobs = scan.project.auto_jobs(scan.stage, scan.source, sections, taken=self.worker.reserved)
        self.worker.submit(Task(scan.project, scan.stage, jobs,
                                {"quiet_seconds": scan.quiet_s, "threshold_db": scan.threshold_db}))

    def _on_scan_failed(self, scan: QuietScan, error: str) -> None:
        self.worker.finished(scan)
        self.statusBar().showMessage("Auto clip failed", 8000)
        QMessageBox.warning(self, "Auto clip failed", error[-1500:])

    # --------------------------------------------------------------- misc --
    def _update_buttons(self) -> None:
        loaded = self.current_file is not None and self.project is not None
        self.btn_split.setEnabled(loaded)
        self.btn_auto.setEnabled(loaded)
        self._update_split_button()
        for b in (self.btn_set_start, self.btn_set_end, self.btn_go_start, self.btn_check_end,
                  self.btn_preview, self.btn_reset, self.btn_save_clip):
            b.setEnabled(loaded)
        self.btn_out_folder.setEnabled(self.project is not None)
        self.btn_next_stage.setEnabled(bool(self.output_list.selectedItems()))
        self._update_clip_marks()

    def _on_task_started(self, task: Task) -> None:
        self.statusBar().showMessage(f"Writing {_names([j.output for j in task.jobs])} …")

    def _on_task_done(self, task: Task, written: list[Path]) -> None:
        self.worker.finished(task)
        changed = any(w.suffix != j.output.suffix for w, j in zip(written, task.jobs))
        note = " (original format not writable – saved as .mp4/.wav)" if changed else ""
        verb = "Auto clip saved" if task.auto else "Split into" if task.stage == SPLIT else "Saved clip"
        self.statusBar().showMessage(f"{verb} {_names(written)}{note}", 8000)
        if self.project and task.project.folder == self.project.folder:
            self._refresh_lists()

    def _on_task_failed(self, task: Task, error: str) -> None:
        self.worker.finished(task)
        title = "Auto clip failed" if task.auto else "Split failed" if task.stage == SPLIT else "Clip failed"
        self.statusBar().showMessage(title, 8000)
        QMessageBox.warning(self, title, f"Could not write {_names([j.output for j in task.jobs])}:"
                                         f"\n\n{error[-1500:]}")

    def _show_help(self) -> None:
        QMessageBox.information(self, f"{APP_NAME} {__version__}", (
            f"Put audio/video files in:\n   {source_dir()}\n"
            "and create a project (Project → New). Files go to\n"
            f"   {target_dir()}\\<project name>\n\n"
            "1. SPLIT (Ctrl+1): click a source file, play or seek to the point you want, "
            "then press Split here (X). Two files are made in the project's split\\ folder: "
            "part1 (start → that point) and part2 (that point → end).\n\n"
            "2. CLIP (Ctrl+2): click a split file (or select one on the right in stage 1 and "
            "press 'Clip the selected file'). Go to where it should begin and press Set start (I), "
            "go to where it should finish and press Set end (O). Preview (P) to check, then "
            "Save clip (Ctrl+S). The clip goes to the project's clipped\\ folder.\n\n"
            "AUTO CLIP (A), in either stage: set how many seconds of quiet to cut at. Each section "
            "between the quiet parts is saved as its own file in that stage's folder.\n\n"
            "Keys: Space play/pause, ←/→ skip 5s, Shift+←/→ skip 1s."))

    def closeEvent(self, event) -> None:
        if self.worker.pending > 0:
            if QMessageBox.question(
                    self, APP_NAME, f"{self.worker.pending} task(s) still running. Quit anyway?") \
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
