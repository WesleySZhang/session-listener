"""Vocabulary page (inside the main window): hint words, corrections and ignored words of a
campaign's vocabulary file or the common one.

Every change is saved at once (atomic VocabFile.save()) and announced with `changed(path)`,
so there is no Save button and nothing is ever "unsaved". Deletions can be undone from the
inline notice.
"""
from __future__ import annotations

import html
from pathlib import Path

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QLineEdit, QListWidget,
    QListWidgetItem, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from .. import campaign as campaign_mod
from .. import vocabulary as vocab_mod
from ..vocabulary import VocabFile
from .combo import Combo
from .page_kit import PageFrame, button, muted
from .widgets import EmptyHint

COMMON = ""   # selector data for the common file


def _clean_words(words: list[str]) -> list[str]:
    out, seen = [], set()
    for w in words:
        w = w.strip()
        if w and w.lower() not in seen:
            out.append(w)
            seen.add(w.lower())
    return out


def _clean_key(k: str) -> str:
    return " ".join(k.lower().split())


def _clean_replacements(pairs: list[tuple[str, str]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in pairs:
        k, v = _clean_key(k), v.strip()
        if k and v:
            out[k] = v   # later rows win on collision
    return out



def _short(path) -> str:
    """Path relative to the app folder when it's inside it (campaigns/x/vocabulary.toml)."""
    from pathlib import Path
    from ..paths import DATA
    root = DATA
    try:
        return Path(path).resolve().relative_to(root).as_posix()
    except (ValueError, OSError):
        return str(path)

class VocabularyPage(QWidget):
    """Edit one vocabulary file at a time; every change is saved immediately."""

    changed = Signal(str)        # path of the vocabulary file that was just saved
    campaign_changed = Signal(str)   # slug of a group whose vocabulary file was just changed

    def __init__(self, parent=None):
        super().__init__(parent)
        self.vocab: VocabFile | None = None
        self._current_key: str | None = None
        self._saved_state = None
        self._mtime: float | None = None
        self._undo_state = None
        self._populating = False

        self.frame = PageFrame(self, "Vocabulary",
                               "Words the transcriber should know. Changes are saved as you make them.",
                               scroll=False, footer=False)
        self.notice = self.frame.notice
        b = self.frame.body

        top = QHBoxLayout()
        top.setSpacing(12)
        self.selector = Combo()
        self.selector.setMinimumWidth(280)
        self.selector.currentIndexChanged.connect(self._on_selector)
        top.addWidget(self.selector)
        top.addStretch(1)
        self.status = muted(wrap=False)
        top.addWidget(self.status)
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filter")
        self.filter.setClearButtonEnabled(True)
        self.filter.setFixedWidth(200)
        self.filter.textChanged.connect(self.apply_filter)
        top.addWidget(self.filter)
        b.addLayout(top)
        b.addSpacing(6)
        self.path_label = muted()
        self.path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        b.addWidget(self.path_label)
        prow = QHBoxLayout()
        prow.setContentsMargins(0, 4, 0, 0)
        prow.setSpacing(2)
        self.use_file_btn = button("Use a file of your own…", "flat", self._choose_file,
                                   "Keep this group's vocabulary in a .toml file of your own, for example in a "
                                   "notes folder another tool keeps up to date. The current list goes with it.")
        self.use_folder_btn = button("Keep in the group's folder", "flat", lambda: self._set_file(""),
                                     "Stop using your file; its list is copied into the group's folder.")
        prow.addWidget(self.use_file_btn)
        prow.addWidget(self.use_folder_btn)
        prow.addStretch(1)
        b.addLayout(prow)
        b.addSpacing(20)
        self._status_timer = QTimer(self, singleShot=True, timeout=self.status.clear)

        self.tabs = QTabWidget()
        b.addWidget(self.tabs, 1)
        self._build_words()
        self._build_corrections()
        self._build_ignored()
        self.load(None)

    # ------------------------------------------------------------------ building
    @staticmethod
    def _tab_layout() -> tuple[QWidget, QVBoxLayout]:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 16, 0, 0)
        v.setSpacing(0)
        return w, v

    @staticmethod
    def _actions(hint: str, *btns) -> QHBoxLayout:
        """Row between the add field and the list: muted hint left, flat actions right."""
        row = QHBoxLayout()
        row.setContentsMargins(0, 12, 0, 4)
        row.setSpacing(2)
        row.addWidget(muted(hint, wrap=False))
        row.addStretch(1)
        for b_ in btns:
            row.addWidget(b_)
        return row

    def _add_row(self, edits: list[QLineEdit], slot) -> tuple[QHBoxLayout, object]:
        row = QHBoxLayout()
        row.setSpacing(8)
        for e in edits:
            e.returnPressed.connect(slot)
            row.addWidget(e, 1)
        btn = button("Add", "", slot)
        row.addWidget(btn)
        return row, btn

    def _list(self) -> QListWidget:
        lst = QListWidget()
        lst.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        lst.setSelectionMode(QAbstractItemView.ExtendedSelection)
        lst.itemChanged.connect(self._commit)
        lst.currentRowChanged.connect(self._update_buttons)
        lst.installEventFilter(self)
        return lst

    def _build_words(self) -> None:
        w, v = self._tab_layout()
        v.addWidget(muted("The transcriber leans toward these spellings. Order is priority: the first "
                          "words are the strongest hints. Only what fits in the transcriber's hint "
                          "space is used (group words first, then common ones), so keep words "
                          "you no longer hear out of it."))
        self.fit_label = muted()
        v.addWidget(self.fit_label)
        v.addSpacing(12)
        self.word_input = QLineEdit()
        self.word_input.setPlaceholderText("Add a word or phrase")
        row, self.add_word_btn = self._add_row([self.word_input], self._add_word_clicked)
        v.addLayout(row)
        self.up_btn = button("Move up", "flat", self._move_up, "Higher priority (Alt+Up)")
        self.down_btn = button("Move down", "flat", self._move_down, "Lower priority (Alt+Down)")
        self.del_word_btn = button("Remove", "flat", self._delete_word, "Remove the selected words (Delete)")
        v.addLayout(self._actions("Double-click a word to edit it.", self.up_btn, self.down_btn, self.del_word_btn))
        self.words_list = self._list()
        EmptyHint(self.words_list, "No words yet. Add names, places and terms "
                                   "the transcriber should spell right.")
        v.addWidget(self.words_list, 1)
        self.tabs.addTab(w, "Words")

    def _build_corrections(self) -> None:
        w, v = self._tab_layout()
        v.addWidget(muted('Fixes applied after transcription. Whole words or phrases, case-insensitive. '
                          'When "heard as" is an everyday word (like "those"), the fix applies only where '
                          'the transcriber was unsure of it, so a real "those" stays "those".'))
        v.addSpacing(12)
        self.heard_input = QLineEdit()
        self.heard_input.setPlaceholderText("Heard as")
        self.should_input = QLineEdit()
        self.should_input.setPlaceholderText("Should be")
        row, self.add_corr_btn = self._add_row([self.heard_input, self.should_input], self._add_correction_clicked)
        v.addLayout(row)
        self.del_corr_btn = button("Remove", "flat", self._delete_correction,
                                   "Remove the selected corrections (Delete)")
        v.addLayout(self._actions('Double-click to edit. "Heard as" is stored in lowercase.', self.del_corr_btn))
        self.corr_table = QTableWidget(0, 3)
        self.corr_table.setHorizontalHeaderLabels(["Heard as", "Should be", "Applies"])
        hh = self.corr_table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        hh.setHighlightSections(False)
        hh.setStyleSheet("QHeaderView { background: transparent; }")
        self.corr_table.verticalHeader().setVisible(False)
        self.corr_table.verticalHeader().setDefaultSectionSize(32)
        self.corr_table.setShowGrid(False)
        self.corr_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.corr_table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        self.corr_table.itemChanged.connect(self._commit)
        self.corr_table.currentCellChanged.connect(self._update_buttons)
        self.corr_table.installEventFilter(self)
        EmptyHint(self.corr_table, "No corrections yet. Fixing a word in a transcript adds one here.")
        v.addWidget(self.corr_table, 1)
        self.tabs.addTab(w, "Corrections")

    def _build_ignored(self) -> None:
        w, v = self._tab_layout()
        v.addWidget(muted("Unusual words that are already spelled correctly. The review never asks about them."))
        v.addSpacing(12)
        self.ignore_input = QLineEdit()
        self.ignore_input.setPlaceholderText("Add a word")
        row, self.add_ign_btn = self._add_row([self.ignore_input], self._add_ignored_clicked)
        v.addLayout(row)
        self.del_ign_btn = button("Remove", "flat", self._delete_ignored, "Remove the selected words (Delete)")
        v.addLayout(self._actions("Double-click a word to edit it.", self.del_ign_btn))
        self.ignore_list = self._list()
        EmptyHint(self.ignore_list, "Nothing ignored. Words you ignore are never highlighted as misheard.")
        v.addWidget(self.ignore_list, 1)
        self.tabs.addTab(w, "Ignored")

    # ------------------------------------------------------------------ loading
    def path_for(self, key: str) -> Path:
        if key == COMMON:
            return vocab_mod.COMMON_VOCAB_PATH
        try:
            return campaign_mod.load_campaign(key).vocab_path      # it may be a file of your own
        except Exception:  # noqa: BLE001
            return campaign_mod.Campaign(key, key).vocab_path

    def _fill_selector(self, select: str) -> None:
        self.selector.blockSignals(True)
        self.selector.clear()
        for slug in campaign_mod.list_campaigns():
            try:
                name = campaign_mod.load_campaign(slug).name
            except Exception:
                name = slug
            self.selector.addItem(f"{name} vocabulary", slug)
        self.selector.addItem("Common (all groups)", COMMON)
        idx = self.selector.findData(select)
        if idx < 0:
            idx = self.selector.findData(COMMON)
        self.selector.setCurrentIndex(idx)
        self.selector.blockSignals(False)

    def load(self, campaign_slug: str | None) -> None:
        """Show that campaign's file (the common file if None or unknown). Re-reads the campaign list."""
        self._fill_selector(campaign_slug or COMMON)
        self._load_current()

    def select_file(self, campaign_slug: str | None) -> None:
        idx = self.selector.findData(campaign_slug or COMMON)
        self.selector.setCurrentIndex(idx if idx >= 0 else self.selector.findData(COMMON))

    def _on_selector(self, _idx: int) -> None:
        if self.selector.currentData() != self._current_key:
            self._load_current()

    def reload(self) -> None:
        """Re-read the current file from disk (it may have been edited elsewhere, e.g. the hover editor)."""
        self._fill_selector(self._current_key if self._current_key is not None else COMMON)
        self._load_current(keep_view=True)

    def _file_mtime(self) -> float | None:
        try:
            return self.vocab.path.stat().st_mtime if self.vocab else None
        except OSError:
            return None

    def _load_current(self, keep_view: bool = False) -> None:
        key = self.selector.currentData()
        self._current_key = key
        path = self.path_for(key)
        self.notice.clear()
        try:
            self.vocab = VocabFile.load(path)
        except Exception as e:
            self.notice.show_message(f"Could not read {path}: {e}. Showing an empty list; your next change "
                                     "will overwrite the file.", kind="error")
            self.vocab = VocabFile(path)
        self._mtime = self._file_mtime()
        self.path_label.setText(self._where(path) + ("" if path.exists() else "  (created on your first change)"))
        self._update_file_buttons()
        self._undo_state = None
        self._populate(keep_view=keep_view)
        self._saved_state = self.state()
        self._update_counts()
        self.status.clear()

    def _own_file(self) -> bool:
        return self._current_key not in (None, COMMON) and self.vocab is not None and Path(self.vocab.path) !=             campaign_mod.Campaign(self._current_key, self._current_key).own_vocab_path

    def _update_file_buttons(self) -> None:
        group = self._current_key not in (None, COMMON)
        self.use_file_btn.setVisible(group)
        self.use_file_btn.setText("Use another file…" if self._own_file() else "Use a file of your own…")
        self.use_folder_btn.setVisible(group and self._own_file())

    def _choose_file(self) -> None:
        start = str(self.vocab.path) if self._own_file() else str(Path.home() / "vocabulary.toml")
        f, _ = QFileDialog.getSaveFileName(self, "Vocabulary file", start, "Vocabulary file (*.toml)",
                                          options=QFileDialog.DontConfirmOverwrite)
        if f:
            self._set_file(f if f.lower().endswith(".toml") else f + ".toml")

    def _set_file(self, path: str) -> bool:
        """Keep the current group's vocabulary in `path` ("" = the group's folder)."""
        slug = self._current_key
        if slug in (None, COMMON):
            return False
        try:
            c, n = campaign_mod.set_vocabulary_file(slug, path)
        except Exception as e:  # noqa: BLE001
            self.notice.show_message(f"Could not use that file: {e}", kind="error")
            return False
        self.reload()
        where = "the group's folder" if not path else str(c.vocab_path)
        self.notice.show_message(f"Vocabulary now kept in {where}" +
                                 (f" ({n} entr{'ies' if n != 1 else 'y'} from the previous list added)." if n else "."),
                                 kind="success", timeout_ms=4000)
        self.campaign_changed.emit(slug)
        return True

    def _where(self, path) -> str:
        own = self._current_key not in (None, COMMON) and Path(path) != campaign_mod.Campaign(
            self._current_key, self._current_key).own_vocab_path
        return (f"Kept in your file: {path}  (edits made there are picked up)"
                if own else _short(path))

    def showEvent(self, e) -> None:
        super().showEvent(e)
        if self._current_key not in (None, COMMON) and self.vocab is not None                 and Path(self.path_for(self._current_key)) != Path(self.vocab.path):
            self.reload()                         # the group now keeps its vocabulary elsewhere
            return
        if self.vocab is not None and self._file_mtime() != self._mtime:
            self.reload()

    def _populate(self, keep_view: bool = True) -> None:
        cur = (self.words_list.currentRow(), self.corr_table.currentRow(), self.ignore_list.currentRow())
        self._populating = True
        for wdg in (self.words_list, self.ignore_list, self.corr_table):
            wdg.blockSignals(True)
        self.words_list.clear()
        for w in self.vocab.words:
            self._list_item(self.words_list, w)
        self.ignore_list.clear()
        for w in self.vocab.ignore:
            self._list_item(self.ignore_list, w)
        self.corr_table.setRowCount(0)
        for k, v in self.vocab.replacements.items():
            self._table_row(k, v)
        for wdg in (self.words_list, self.ignore_list, self.corr_table):
            wdg.blockSignals(False)
        self._populating = False
        if keep_view:
            self.words_list.setCurrentRow(min(cur[0], self.words_list.count() - 1))
            if cur[1] >= 0 and self.corr_table.rowCount():
                self.corr_table.setCurrentCell(min(cur[1], self.corr_table.rowCount() - 1), 0)
            self.ignore_list.setCurrentRow(min(cur[2], self.ignore_list.count() - 1))
        self.apply_filter()
        self._update_counts()

    @staticmethod
    def _list_item(lst: QListWidget, text: str, row: int | None = None) -> QListWidgetItem:
        it = QListWidgetItem(text)
        it.setFlags(it.flags() | Qt.ItemIsEditable)
        if row is None:
            lst.addItem(it)
        else:
            lst.insertItem(row, it)
        return it

    def _table_row(self, k: str, v: str) -> int:
        r = self.corr_table.rowCount()
        self.corr_table.insertRow(r)
        self.corr_table.setItem(r, 0, QTableWidgetItem(k))
        self.corr_table.setItem(r, 1, QTableWidgetItem(v))
        self.corr_table.setItem(r, 2, self._applies_item(k))
        return r

    @staticmethod
    def _applies_item(heard: str) -> QTableWidgetItem:
        everyday = vocab_mod.is_everyday(heard.strip())
        it = QTableWidgetItem("When unsure" if everyday else "Always")
        it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)      # shown, not edited
        it.setToolTip(f"“{heard.strip()}” is an everyday word: changed only where the transcriber was "
                      f"unsure of it." if everyday else "Changed everywhere it's heard.")
        return it

    def _refresh_applies(self) -> None:
        self.corr_table.blockSignals(True)
        for r in range(self.corr_table.rowCount()):
            k = self.corr_table.item(r, 0)
            new = self._applies_item(k.text() if k else "")
            old = self.corr_table.item(r, 2)
            if old is None or old.text() != new.text():
                self.corr_table.setItem(r, 2, new)
        self.corr_table.blockSignals(False)

    def _refresh_fit(self) -> None:
        """How many hint words the transcriber actually reads (it keeps ~220 tokens of hints)."""
        if self.vocab is None:
            self.fit_label.setText("")
            return
        files = [self.vocab]
        if Path(self.vocab.path) != Path(vocab_mod.COMMON_VOCAB_PATH):
            files.append(VocabFile.load(vocab_mod.COMMON_VOCAB_PATH))
        merged = vocab_mod.compile_vocab(*files)
        n, fit = len(merged.words), vocab_mod.hints_that_fit(merged)
        mine = {w.lower() for w in self.vocab.words}
        cut = [w for w in merged.words[fit:] if w.lower() in mine]
        if not n:
            self.fit_label.setText("")
        elif fit >= n:
            self.fit_label.setText(f"All {n} hint words fit"
                                   + (" with the common list" if len(files) > 1 else "")
                                   + ". During a call the names of people in it come first and take some room.")
        else:
            msg = (f"<b>Only the first {fit} of {n} hint words fit</b>"
                   + (" with the common list" if len(files) > 1 else "")
                   + " (fewer during a call: the names of people in it come first)"
                   + ". The rest are ignored by the transcriber")
            if cut:
                msg += f", including {len(cut)} here (from “{html.escape(cut[0])}”)"
            self.fit_label.setText(msg + ". Remove words you no longer need or move important ones up.")

    # ------------------------------------------------------------------ state / saving
    def _raw(self) -> tuple[list[str], list[tuple[str, str]], list[str]]:
        words = [self.words_list.item(i).text() for i in range(self.words_list.count())]
        ignore = [self.ignore_list.item(i).text() for i in range(self.ignore_list.count())]
        pairs = []
        for r in range(self.corr_table.rowCount()):
            k, v = self.corr_table.item(r, 0), self.corr_table.item(r, 1)
            pairs.append((k.text() if k else "", v.text() if v else ""))
        return words, pairs, ignore

    def state(self) -> tuple[list[str], dict[str, str], list[str]]:
        """Cleaned contents of all rows (filtered-out rows included)."""
        words, pairs, ignore = self._raw()
        return _clean_words(words), _clean_replacements(pairs), _clean_words(ignore)

    def _commit(self, *_) -> bool:
        """Save the current contents if they changed. Called after every edit."""
        if self._populating or self.vocab is None:
            return False
        st = self.state()
        if st == self._saved_state:
            self._schedule_tidy()
            return True
        words, reps, ignore = st
        self.vocab.words, self.vocab.replacements, self.vocab.ignore = list(words), dict(reps), list(ignore)
        try:
            self.vocab.save()
        except Exception as e:
            self.notice.show_message(f"Could not save {self.vocab.path}: {e}", kind="error")
            return False
        merged = (list(self.vocab.words), dict(self.vocab.replacements), list(self.vocab.ignore))
        if merged != (list(words), dict(reps), list(ignore)):
            self._populate(keep_view=True)        # the file had changed elsewhere: show both
            st = self.state()
        self._saved_state = st
        self._mtime = self._file_mtime()
        self.path_label.setText(self._where(self.vocab.path))
        self._flash_saved()
        self._update_counts()
        self._schedule_tidy()
        self.changed.emit(str(self.vocab.path))
        return True

    def _flash_saved(self) -> None:
        self.status.setText("Saved")
        self._status_timer.start(1800)

    def _schedule_tidy(self) -> None:
        """Show the cleaned result (lowercased keys, no blanks/duplicates) if the rows differ from it.
        Deferred: an item may be mid-commit from its editor when this runs."""
        words, pairs, ignore = self._raw()
        cw, cr, ci = self._saved_state or ([], {}, [])
        if words != cw or ignore != ci or pairs != list(cr.items()):
            QTimer.singleShot(0, self._tidy)

    def _tidy(self) -> None:
        if self.vocab is None:
            return
        words, pairs, ignore = self._raw()
        cw, cr, ci = self._saved_state
        if words != cw or ignore != ci or pairs != list(cr.items()):
            self._populate(keep_view=True)

    def _update_counts(self) -> None:
        self._refresh_applies()
        self._refresh_fit()
        w, r, i = self._saved_state if self._saved_state is not None else self.state()
        self.tabs.setTabText(0, f"Words  {len(w)}")
        self.tabs.setTabText(1, f"Corrections  {len(r)}")
        self.tabs.setTabText(2, f"Ignored  {len(i)}")
        self._update_buttons()

    def _update_buttons(self, *_) -> None:
        filtering = bool(self.filter.text().strip())
        r = self.words_list.currentRow()
        self.up_btn.setEnabled(not filtering and r > 0)
        self.down_btn.setEnabled(not filtering and 0 <= r < self.words_list.count() - 1)
        self.del_word_btn.setEnabled(bool(self.words_list.selectedItems()) or r >= 0)
        self.del_ign_btn.setEnabled(self.ignore_list.currentRow() >= 0)
        self.del_corr_btn.setEnabled(self.corr_table.currentRow() >= 0)

    def apply_filter(self, *_) -> None:
        q = self.filter.text().strip().lower()
        for lst in (self.words_list, self.ignore_list):
            for i in range(lst.count()):
                it = lst.item(i)
                it.setHidden(bool(q) and q not in it.text().lower())
        for r in range(self.corr_table.rowCount()):
            text = " ".join(self.corr_table.item(r, c).text().lower() for c in (0, 1)
                            if self.corr_table.item(r, c))
            self.corr_table.setRowHidden(r, bool(q) and q not in text)
        self._update_buttons()

    # ------------------------------------------------------------------ adding
    def _dup(self, text: str) -> None:
        self.notice.show_message(f'"{text}" is already in the list.', kind="info", timeout_ms=3000)

    def add_word(self, text: str) -> bool:
        """Append a hint word (lowest priority; move it up for more). Saves."""
        text = text.strip()
        if not text:
            return False
        if text.lower() in [self.words_list.item(i).text().strip().lower() for i in range(self.words_list.count())]:
            self._dup(text)
            return False
        self.words_list.blockSignals(True)
        it = self._list_item(self.words_list, text)
        self.words_list.blockSignals(False)
        self._select_only(self.words_list, it)
        self.apply_filter()
        return self._commit()

    @staticmethod
    def _select_only(lst: QListWidget, it: QListWidgetItem) -> None:
        lst.clearSelection()
        lst.setCurrentItem(it)
        it.setSelected(True)
        lst.scrollToItem(it)

    def _add_word_clicked(self) -> None:
        if self.add_word(self.word_input.text()):
            self.word_input.clear()
        self.word_input.setFocus()

    def add_ignored(self, text: str) -> bool:
        text = text.strip()
        if not text:
            return False
        if text.lower() in [self.ignore_list.item(i).text().strip().lower() for i in range(self.ignore_list.count())]:
            self._dup(text)
            return False
        self.ignore_list.blockSignals(True)
        it = self._list_item(self.ignore_list, text)
        self.ignore_list.blockSignals(False)
        self._select_only(self.ignore_list, it)
        self.apply_filter()
        return self._commit()

    def _add_ignored_clicked(self) -> None:
        if self.add_ignored(self.ignore_input.text()):
            self.ignore_input.clear()
        self.ignore_input.setFocus()

    def add_correction(self, heard: str, should: str) -> bool:
        """Add "heard -> should" (replaces the target of an existing "heard"). Saves."""
        heard, should = _clean_key(heard), should.strip()
        if not heard or not should:
            return False
        self.corr_table.blockSignals(True)
        for r in range(self.corr_table.rowCount()):
            it = self.corr_table.item(r, 0)
            if it and _clean_key(it.text()) == heard:
                self.corr_table.item(r, 1).setText(should)
                break
        else:
            r = self._table_row(heard, should)
        self.corr_table.blockSignals(False)
        self.corr_table.setCurrentCell(r, 0)
        self.apply_filter()
        return self._commit()

    def _add_correction_clicked(self) -> None:
        heard, should = self.heard_input.text().strip(), self.should_input.text().strip()
        if not heard:
            self.heard_input.setFocus()
            return
        if not should:
            self.should_input.setFocus()
            return
        if self.add_correction(heard, should):
            self.heard_input.clear()
            self.should_input.clear()
        self.heard_input.setFocus()

    # ------------------------------------------------------------------ deleting / moving
    def _removed(self, what: list[str]) -> None:
        if not what:
            return
        label = f'"{what[0]}"' if len(what) == 1 else f"{len(what)} entries"
        self.notice.show_message(f"Removed {label}.", kind="info",
                                 actions=[("Undo", self.undo, "flat")], timeout_ms=6000)

    def _delete(self, lst: QListWidget) -> None:
        items = lst.selectedItems() or ([lst.currentItem()] if lst.currentItem() else [])
        items = [it for it in items if not it.isHidden()]
        if not items:
            return
        before = self._saved_state
        texts = [it.text() for it in items]
        lst.blockSignals(True)
        for it in items:
            lst.takeItem(lst.row(it))
        lst.blockSignals(False)
        if self._commit():
            self._undo_state = before
            self._removed(texts)

    def _delete_word(self) -> None:
        self._delete(self.words_list)

    def _delete_ignored(self) -> None:
        self._delete(self.ignore_list)

    def _delete_correction(self) -> None:
        rows = sorted({i.row() for i in self.corr_table.selectedIndexes()}, reverse=True)
        if not rows and self.corr_table.currentRow() >= 0:
            rows = [self.corr_table.currentRow()]
        rows = [r for r in rows if not self.corr_table.isRowHidden(r)]
        if not rows:
            return
        before = self._saved_state
        texts = [self.corr_table.item(r, 0).text() for r in sorted(rows) if self.corr_table.item(r, 0)]
        self.corr_table.blockSignals(True)
        for r in rows:
            self.corr_table.removeRow(r)
        self.corr_table.blockSignals(False)
        if self._commit():
            self._undo_state = before
            self._removed(texts)

    def undo(self) -> bool:
        """Restore the contents from before the last deletion (and save)."""
        if self._undo_state is None or self.vocab is None:
            return False
        words, reps, ignore = self._undo_state
        self._undo_state = None
        self.vocab.words, self.vocab.replacements, self.vocab.ignore = list(words), dict(reps), list(ignore)
        self._populate(keep_view=True)
        return self._commit()

    def _move_up(self) -> None:
        self.move_word(-1)

    def _move_down(self) -> None:
        self.move_word(1)

    def move_word(self, delta: int) -> None:
        if self.filter.text().strip():
            return
        lst = self.words_list
        r = lst.currentRow()
        n = r + delta
        if r < 0 or not 0 <= n < lst.count():
            return
        lst.blockSignals(True)
        it = lst.takeItem(r)
        lst.insertItem(n, it)
        lst.blockSignals(False)
        self._select_only(lst, it)
        self._commit()

    def eventFilter(self, obj, ev) -> bool:
        if ev.type() == QEvent.KeyPress and isinstance(obj, (QListWidget, QTableWidget)) \
                and obj.state() != QAbstractItemView.EditingState:
            if ev.key() == Qt.Key_Delete:
                {self.words_list: self._delete_word, self.ignore_list: self._delete_ignored,
                 self.corr_table: self._delete_correction}[obj]()
                return True
            if obj is self.words_list and ev.modifiers() & Qt.AltModifier and ev.key() in (Qt.Key_Up, Qt.Key_Down):
                self.move_word(-1 if ev.key() == Qt.Key_Up else 1)
                return True
        return super().eventFilter(obj, ev)
