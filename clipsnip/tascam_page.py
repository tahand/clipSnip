"""The screen that saves the tracks of a Tascam DP-004 backup as WAV files."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QSettings, Qt, Signal
from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
    QVBoxLayout, QWidget,
)

from . import media, tascam
from .paths import source_dir
from .project import unique_outputs


@dataclass(eq=False)
class ExtractTask:
    """Save some of a backup's tracks, each to its own file."""

    backup: tascam.Backup
    outputs: list[tuple[tascam.Item, Path]]

    def run(self) -> list[Path]:
        return [tascam.extract(self.backup, item, path) for item, path in self.outputs]


class TascamPage(QWidget):
    extract_requested = Signal(object)   # ExtractTask
    split_requested = Signal(object)     # a saved file to open in the split stage
    folder_requested = Signal(object)

    def __init__(self, settings: QSettings) -> None:
        super().__init__()
        self.settings = settings
        self.backup: tascam.Backup | None = None
        self._busy = False
        self._saved: list[Path] = []

        v = QVBoxLayout(self)
        v.setContentsMargins(0, 8, 0, 0)
        title = QLabel("<b>Get the audio out of a Tascam DP-004 song backup</b>")
        v.addWidget(title)
        note = QLabel("Choose a backup file from the recorder (SONG….001). Each track is saved as a WAV file in "
                      "the source folder, ready to split, clip or loop. The backup file is not changed.")
        note.setWordWrap(True)
        note.setStyleSheet("color:#555;")
        v.addWidget(note)
        row = QHBoxLayout()
        self.btn_choose = QPushButton("Choose backup file…")
        self.btn_choose.clicked.connect(self.choose)
        row.addWidget(self.btn_choose)
        self.file_label = QLabel("No backup file chosen")
        row.addWidget(self.file_label, 1)
        v.addLayout(row)

        self.list = QListWidget()
        self.list.itemChanged.connect(lambda _: self._update())
        v.addWidget(self.list, 1)

        self.btn_extract = QPushButton("Save as WAV")
        self.btn_extract.setMinimumHeight(44)
        self.btn_extract.clicked.connect(self.extract)
        v.addWidget(self.btn_extract)
        self.result_label = QLabel()
        self.result_label.setWordWrap(True)
        v.addWidget(self.result_label)
        row = QHBoxLayout()
        self.btn_folder = QPushButton("Open source folder")
        self.btn_folder.clicked.connect(lambda: self.folder_requested.emit(source_dir()))
        self.btn_split = QPushButton("Open the first one in Split  →")
        self.btn_split.clicked.connect(lambda: self.split_requested.emit(self._saved[0]))
        row.addWidget(self.btn_folder)
        row.addWidget(self.btn_split)
        row.addStretch(1)
        v.addLayout(row)
        self._update()

    def choose(self) -> None:
        name, _ = QFileDialog.getOpenFileName(
            self, "Choose a Tascam backup file", str(self.settings.value("tascam_folder", "")),
            "Tascam song backup (*.001);;All files (*)")
        if name:
            self.settings.setValue("tascam_folder", str(Path(name).parent))
            self.load(Path(name))

    def load(self, path: Path) -> None:
        self.backup = None
        self._saved = []
        self.result_label.clear()
        self.list.clear()
        try:
            self.backup = tascam.read_backup(path)
        except (tascam.BackupError, OSError) as exc:
            self.file_label.setText("No backup file chosen")
            self._update()
            QMessageBox.warning(self, "Can't read this backup", str(exc))
            return
        self.file_label.setText(f"<b>{self.backup.song}</b> &nbsp; {path}")
        unreadable = self.backup.unreadable
        for items, start, checked in (
            (self.backup.tracks, self.backup.start, True),
            (self.backup.recordings, 0, bool(unreadable)),
        ):
            for item in items:
                length = media.format_time((item.end - start) * 1000 // tascam.SAMPLE_RATE, with_ms=True)
                row = QListWidgetItem(f"{item.label}    {length}")
                row.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                row.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
                row.setData(Qt.ItemDataRole.UserRole, item)
                self.list.addItem(row)
        if not self.list.count():
            self.result_label.setText("This song has no recorded audio.")
        elif unreadable:
            self.result_label.setText(
                f"{', '.join(unreadable)} {'has' if len(unreadable) == 1 else 'have'} edits that can't be read. "
                "The complete recordings are listed instead, without those edits.")
        self._update()

    def _checked(self) -> list[tascam.Item]:
        rows = (self.list.item(i) for i in range(self.list.count()))
        return [r.data(Qt.ItemDataRole.UserRole) for r in rows if r.checkState() == Qt.CheckState.Checked]

    def extract(self) -> None:
        items = self._checked()
        if self.backup is None or not items or self._busy:
            return
        # The backup's file name is unique on the recorder; song names needn't be.
        stem = media.safe_stem(self.backup.path)
        paths = unique_outputs(source_dir(), [f"{stem}_{item.suffix}" for item in items], ".wav")
        self._busy = True
        self._saved = []
        self.result_label.setText("Saving …")
        self._update()
        self.extract_requested.emit(ExtractTask(self.backup, list(zip(items, paths))))

    def on_done(self, written: list[Path]) -> None:
        self._busy = False
        self._saved = written
        self.result_label.setText(f"Saved {', '.join(p.name for p in written)}")
        self._update()

    def on_failed(self, error: str) -> None:
        self._busy = False
        self.result_label.setText("Saving failed")
        self._update()
        QMessageBox.warning(self, "Saving failed", error)

    def _update(self) -> None:
        self.btn_choose.setEnabled(not self._busy)
        self.list.setEnabled(not self._busy)
        self.btn_extract.setEnabled(not self._busy and bool(self._checked()))
        self.btn_split.setEnabled(bool(self._saved))
