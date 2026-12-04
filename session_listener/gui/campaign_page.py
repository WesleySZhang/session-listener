"""Group page (inside the main window): create or edit a group's name, export folder and
Discord user -> custom name mapping (stored as a "campaign" on disk). Errors appear in the page's inline notice."""
from __future__ import annotations

from pathlib import Path

import json

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QFileDialog, QGridLayout, QHBoxLayout, QHeaderView, QLineEdit, QTableWidget,
    QTableWidgetItem, QToolButton, QVBoxLayout, QWidget,
)

from .. import campaign as campaign_mod
from .. import session_store as store_mod
from ..campaign import Campaign, slugify
from .page_kit import FormGrid, PageFrame, button, muted, section, with_button
from .icons import close_icon
from .theme import tokens
from .widgets import HeightAnimator


def recent_participants(limit: int = 10) -> dict[str, str]:
    """username-or-id -> display name, from the newest `limit` sessions (most recent first)."""
    names: dict[str, str] = {}
    try:
        sessions = store_mod.list_sessions()[:limit]
    except Exception:
        return names
    for d in sessions:
        try:
            meta = json.loads((d / "session.json").read_text("utf-8"))
        except Exception:
            continue
        for uid, info in (meta.get("participants") or {}).items():
            info = info if isinstance(info, dict) else {}
            key = str(info.get("username") or uid).strip()
            if key and key not in names:
                names[key] = str(info.get("name") or "")
    return names


def recent_usernames(limit: int = 10) -> list[str]:
    """Discord usernames (or user IDs when no username is known) seen in the newest
    `limit` sessions, most recent first, without duplicates."""
    return list(recent_participants(limit))


class CampaignPage(QWidget):
    """load(None) shows an empty "New campaign" form; load(slug) edits that campaign.
    Saving writes campaign.toml and emits `saved(slug)`; `campaign` then holds it."""

    saved = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.is_new = True
        self.campaign: Campaign | None = None
        self._existing: Campaign | None = None

        self.frame = PageFrame(self, "New group", " ")
        self.notice = self.frame.notice
        self.slug_label = self.frame.subtitle
        b = self.frame.body

        section(b, "Details", first=True)
        g = FormGrid()
        self.name = QLineEdit()
        self.name.setPlaceholderText("For example: Friday group")
        self.name.textChanged.connect(self._update_slug)
        self.name.textChanged.connect(self._update_dirty)
        g.add("Name", self.name)
        self.wiki_dir = QLineEdit()
        self.wiki_dir.setPlaceholderText("Use the folder from Settings")
        self.wiki_dir.textChanged.connect(self._update_dirty)
        g.add("Export folder", with_button(self.wiki_dir, button("Browse…", "", self._browse_wiki)),
              "Where this group's finished transcripts go. Empty = the export folder from Settings.")
        self.vocab_file = QLineEdit()
        self.vocab_file.setPlaceholderText("Kept in the group's folder")
        self.vocab_file.textChanged.connect(self._update_dirty)
        g.add("Vocabulary file", with_button(self.vocab_file, button("Browse…", "", self._browse_vocab)),
              "Keep this group's vocabulary (names, terms, corrections) in a file of your own, for example in "
              "a notes folder that you or another tool keep up to date. It's read before and during every "
              "session, and your fixes are added to it. Empty = the group's folder.")
        b.addLayout(g)

        section(b, "Custom names",
                'Lines become "Custom name (Discord name)". Use the Discord @username, or the user ID. '
                'Usernames are shown when a session connects. You can give yourself one too.')
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Discord @username or ID", "Custom name", ""])
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.Fixed)
        hh.resizeSection(2, 36)
        hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        hh.setHighlightSections(False)
        hh.setStyleSheet("QHeaderView { background: transparent; }")
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed
                                   | QAbstractItemView.AnyKeyPressed)
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table.installEventFilter(self)
        self.table.itemChanged.connect(self._update_dirty)
        b.addWidget(self.table)
        self.empty_label = muted("No custom names yet. Add one below, or from your recent sessions.")
        b.addWidget(self.empty_label)

        b.addSpacing(16)
        add_row = QHBoxLayout()
        add_row.setSpacing(8)
        self.new_key = QLineEdit()
        self.new_key.setPlaceholderText("@username or ID")
        self.new_char = QLineEdit()
        self.new_char.setPlaceholderText("Custom name")
        self.new_key.returnPressed.connect(self._add_from_inputs)
        self.new_char.returnPressed.connect(self._add_from_inputs)
        self.add_btn = button("Add", "", self._add_from_inputs)
        add_row.addWidget(self.new_key, 1)
        add_row.addWidget(self.new_char, 1)
        add_row.addWidget(self.add_btn)
        b.addLayout(add_row)

        b.addSpacing(8)
        rrow = QHBoxLayout()
        self.recent_btn = button("Add from recent sessions", "flat", self.toggle_recent,
                                 "Discord users seen in your recent sessions")
        rrow.addWidget(self.recent_btn)
        rrow.addStretch(1)
        b.addLayout(rrow)
        self.recent_panel = QWidget()
        rp = QVBoxLayout(self.recent_panel)
        rp.setContentsMargins(0, 4, 0, 0)
        rp.setSpacing(8)
        self.recent_hint = muted()
        rp.addWidget(self.recent_hint)
        self.recent_grid = QGridLayout()
        self.recent_grid.setHorizontalSpacing(8)
        self.recent_grid.setVerticalSpacing(8)
        self.recent_grid.setColumnStretch(4, 1)
        rp.addLayout(self.recent_grid)
        b.addWidget(self.recent_panel)
        self._recent_anim = HeightAnimator(self.recent_panel, 160)
        self._recent_anim.set_open(False, animate=False)
        self.recent_buttons: list = []

        f = self.frame.footer
        self.save_btn = button("Create group", "accent", self.save)
        self.revert_btn = button("Revert", "flat", self.revert, "Discard unsaved changes")
        f.addWidget(self.save_btn)
        f.addWidget(self.revert_btn)
        f.addStretch(1)
        self.load(None)

    # ------------------------------------------------------------------ loading
    def load(self, slug: str | None) -> None:
        """None = an empty new-campaign form; otherwise edit that campaign."""
        self.notice.clear()
        self._existing = None
        if slug is not None:
            try:
                self._existing = campaign_mod.load_campaign(slug)
            except Exception as e:
                self.notice.show_message(f"Could not open group '{slug}': {e}", kind="error")
        self.is_new = self._existing is None
        self.campaign = self._existing
        self.frame.title.setText("New group" if self.is_new else self._existing.name)
        self.save_btn.setText("Create group" if self.is_new else "Save changes")
        self.name.blockSignals(True)
        self.name.setText("" if self.is_new else self._existing.name)
        self.name.blockSignals(False)
        self.wiki_dir.setText("" if self.is_new else self._existing.wiki_raw_dir)
        self.wiki_dir.setCursorPosition(0)
        self.vocab_file.setText("" if self.is_new else self._existing.vocabulary_file)
        self.vocab_file.setCursorPosition(0)
        self.table.setRowCount(0)
        if not self.is_new:
            for k, v in self._existing.characters.items():
                self._add_row(k, v)
        self.new_key.clear()
        self.new_char.clear()
        self._recent_anim.set_open(False, animate=False)
        self._update_slug()
        self._table_changed()
        self._baseline = self._state()
        self._update_dirty()

    def _state(self) -> tuple:
        rows = []
        for r in range(self.table.rowCount()):
            k, v = self.table.item(r, 0), self.table.item(r, 1)
            rows.append(((k.text().strip() if k else ""), (v.text().strip() if v else "")))
        return self.name.text().strip(), self.wiki_dir.text().strip(), self.vocab_file.text().strip(), tuple(rows)

    def is_dirty(self) -> bool:
        return self._state() != getattr(self, "_baseline", None)

    def _update_dirty(self, *_a) -> None:
        if not hasattr(self, "_baseline"):
            return
        dirty = self.is_dirty()
        # A new campaign only needs a name; an existing one needs a change to save.
        self.save_btn.setEnabled(bool(self.name.text().strip()) if self.is_new else dirty)
        self.revert_btn.setEnabled(dirty)

    def revert(self) -> None:
        self.load(None if self.is_new else self._existing.slug)

    def _update_slug(self) -> None:
        if not self.is_new:
            self.slug_label.setText(f"campaigns/{self._existing.slug}")
            return
        name = self.name.text().strip()
        if not name:
            self.slug_label.setText("The group's folder is named after it.")
            return
        slug = slugify(name)
        taken = slug in campaign_mod.list_campaigns()
        self.slug_label.setText(f"campaigns/{slug}" + ("  (already exists, choose another name)" if taken else ""))

    def _browse_vocab(self) -> None:
        start = self.vocab_file.text().strip() or str(Path.home() / "vocabulary.toml")
        f, _ = QFileDialog.getSaveFileName(self, "Vocabulary file", start, "Vocabulary file (*.toml)",
                                          options=QFileDialog.DontConfirmOverwrite)
        if f:
            self.vocab_file.setText(f if f.lower().endswith(".toml") else f + ".toml")

    def _move_vocabulary(self, c, old_path: Path) -> str:
        """The group's vocabulary file changed: what the old one held is added to the new one
        (nothing is lost; entries already in the new file win). Returns a note for the user."""
        from ..vocabulary import VocabFile
        new_path = c.vocab_path
        if Path(old_path) == Path(new_path):
            return ""
        new = VocabFile.load(new_path)            # ValueError: not a vocabulary file
        old = VocabFile.load(old_path) if Path(old_path).exists() else VocabFile(Path(old_path))
        n = old.merge_into(new)
        if n or not new_path.exists():
            new.save()
        where = "the group's folder" if new_path == c.own_vocab_path else str(new_path)
        return (f" Vocabulary now kept in {where}" +
                (f" ({n} entr{'ies' if n != 1 else 'y'} from the previous list added)." if n else "."))

    def _browse_wiki(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Export folder", self.wiki_dir.text())
        if d:
            self.wiki_dir.setText(d)

    # ------------------------------------------------------------------ characters table
    def _add_row(self, key: str, character: str, edit: bool = False) -> int:
        r = self.table.rowCount()
        self.table.insertRow(r)
        self.table.setItem(r, 0, QTableWidgetItem(key))
        self.table.setItem(r, 1, QTableWidgetItem(character))
        rm = QToolButton()
        rm.setIcon(close_icon(tokens().muted))
        rm.setToolTip("Remove this custom name")
        rm.setCursor(Qt.PointingHandCursor)
        rm.clicked.connect(self._remove_clicked)
        self.table.setCellWidget(r, 2, rm)
        self._table_changed()
        if edit:
            self.table.setCurrentCell(r, 0)
            self.table.editItem(self.table.item(r, 0))
        return r

    def _remove_clicked(self) -> None:
        btn = self.sender()
        for r in range(self.table.rowCount()):
            if self.table.cellWidget(r, 2) is btn:
                self.remove_row(r)
                return

    def remove_row(self, r: int) -> None:
        if 0 <= r < self.table.rowCount():
            self.table.removeRow(r)
            self._table_changed()

    def remove_selected(self) -> None:
        rows = {i.row() for i in self.table.selectedIndexes()}
        if not rows and self.table.currentRow() >= 0:
            rows = {self.table.currentRow()}
        for r in sorted(rows, reverse=True):
            self.table.removeRow(r)
        self._table_changed()

    def eventFilter(self, obj, ev) -> bool:
        if obj is self.table and ev.type() == QEvent.KeyPress and ev.key() == Qt.Key_Delete \
                and self.table.state() != QAbstractItemView.EditingState:
            self.remove_selected()
            return True
        return super().eventFilter(obj, ev)

    def _table_changed(self) -> None:
        n = self.table.rowCount()
        self.table.setVisible(n > 0)
        self.empty_label.setVisible(n == 0)
        h = self.table.horizontalHeader().height() if n else 0
        self.table.setFixedHeight(h + sum(self.table.rowHeight(r) for r in range(n)) + 2)
        self._update_dirty()

    def _add_from_inputs(self) -> None:
        key, char = self.new_key.text().strip(), self.new_char.text().strip()
        if not key:
            self.new_key.setFocus()
            return
        if key in self.table_keys():
            self.notice.show_message(f'"{key}" is already in the list.', kind="error", timeout_ms=4000)
            self.new_key.selectAll()
            self.new_key.setFocus()
            return
        self._add_row(key, char)
        self.new_key.clear()
        self.new_char.clear()
        self.new_key.setFocus()

    def table_keys(self) -> set[str]:
        out = set()
        for r in range(self.table.rowCount()):
            it = self.table.item(r, 0)
            if it and it.text().strip():
                out.add(it.text().strip())
        return out

    def add_character_rows(self, keys: list[str]) -> int:
        """Add an empty-character row for each key not already in the table. Returns rows added."""
        have = self.table_keys()
        n = 0
        for k in keys:
            if k and k not in have:
                self._add_row(k, "")
                have.add(k)
                n += 1
        return n

    def characters(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for r in range(self.table.rowCount()):
            k = self.table.item(r, 0)
            v = self.table.item(r, 1)
            key = k.text().strip() if k else ""
            val = v.text().strip() if v else ""
            if key and val:
                out[key] = val
        return out

    # ------------------------------------------------------------------ recent sessions (inline)
    def toggle_recent(self) -> None:
        if self._recent_anim._target_open:
            self._recent_anim.set_open(False)
            return
        self.fill_recent()
        self._recent_anim.set_open(True)

    def fill_recent(self) -> list[str]:
        """Rebuild the inline list of recent users not in the table. Returns their keys."""
        for b_ in self.recent_buttons:
            self.recent_grid.removeWidget(b_)
            b_.hide()
            b_.deleteLater()
        self.recent_buttons = []
        people = recent_participants()
        have = self.table_keys()
        new = [k for k in people if k not in have]
        if not new:
            self.recent_hint.setText("Everyone from your recent sessions is already in the list.")
        else:
            self.recent_hint.setText("Seen in your recent sessions. Click to add:")
            cols = 4
            for i, k in enumerate(new):
                label = f"+  {k}  ({people[k]})" if people[k] and people[k] != k else f"+  {k}"
                b_ = button(label, "", self._recent_clicked)
                b_.setProperty("key", k)
                self.recent_grid.addWidget(b_, i // cols, i % cols, Qt.AlignLeft)
                self.recent_buttons.append(b_)
            if len(new) > 1:
                all_ = button(f"Add all ({len(new)})", "flat", self._recent_all)
                all_.setProperty("key", "")
                i = len(new)
                self.recent_grid.addWidget(all_, i // cols, i % cols, Qt.AlignLeft)
                self.recent_buttons.append(all_)
        self.recent_panel.adjustSize()
        self._recent_anim.open_height = max(40, self.recent_panel.sizeHint().height())
        return new

    def _recent_clicked(self) -> None:
        k = self.sender().property("key")
        if k:
            self.add_character_rows([k])
            if self.fill_recent():
                self._recent_anim.set_open(True, animate=False)
            else:
                self._recent_anim.set_open(False)

    def _recent_all(self) -> None:
        self.add_character_rows(list(recent_participants()))
        self._recent_anim.set_open(False)

    # ------------------------------------------------------------------ save
    def save(self) -> bool:
        name = self.name.text().strip()
        if not name:
            self.notice.show_message("Enter a name for the group.", kind="error")
            self.name.setFocus()
            return False
        chars = self.characters()   # rows without both a user and a character are skipped
        try:
            if self.is_new:
                slug = slugify(name)
                if slug in campaign_mod.list_campaigns() or (campaign_mod.CAMPAIGNS_DIR / slug).exists():
                    self.notice.show_message(f"A group folder '{slug}' already exists. Choose another name.",
                                             kind="error")
                    self.name.setFocus()
                    return False
                c = campaign_mod.create_campaign(name)
            else:
                c = self._existing
                c.name = name
            vf = self.vocab_file.text().strip()
            if vf and not vf.lower().endswith(".toml"):
                self.notice.show_message("The vocabulary file must be a .toml file.", kind="error")
                self.vocab_file.setFocus()
                return False
            old_vocab = c.vocab_path
            c.vocabulary_file = vf
            vocab_note = self._move_vocabulary(c, old_vocab)
            c.wiki_raw_dir = self.wiki_dir.text().strip()
            c.characters = chars
            campaign_mod.save_campaign(c)
        except Exception as e:
            self.notice.show_message(f"Could not save the group: {e}", kind="error")
            return False
        created = self.is_new
        skipped = sum(1 for r in range(self.table.rowCount())
                      if (self.table.item(r, 0) and self.table.item(r, 0).text().strip())) - len(chars)
        self.load(c.slug)
        self.campaign = c
        msg = ("Group created." if created else "Group saved.") + vocab_note
        if skipped > 0:
            msg += f" {skipped} row{'s' if skipped != 1 else ''} without a custom name were left out."
        self.notice.show_message(msg, kind="success", timeout_ms=None if skipped > 0 else 2500)
        self.saved.emit(c.slug)
        return True
