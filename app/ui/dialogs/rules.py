from __future__ import annotations

import re
from copy import deepcopy

from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from app.core.i18n import tr
from app.services.matcher import compile_safe_regex
from app.ui.tooltips import set_tooltip

_FIELDS = ("text", "title", "url", "source")
_ACTIONS = ("mark_read", "bookmark", "tag", "skip_notify")


def _normalize(rule: dict) -> dict:
    return {
        "id": int(rule.get("id") or 0),
        "name": str(rule.get("name") or "").strip(),
        "enabled": bool(rule.get("enabled", True)),
        "pattern": str(rule.get("pattern") or ""),
        "match_field": rule.get("match_field") if rule.get("match_field") in _FIELDS else "text",
        "use_regex": bool(rule.get("use_regex", False)),
        "case_sensitive": bool(rule.get("case_sensitive", False)),
        "action": rule.get("action") if rule.get("action") in _ACTIONS else "mark_read",
        "action_value": str(rule.get("action_value") or ""),
        "source_id": int(rule["source_id"]) if rule.get("source_id") is not None else None,
        "sort_order": int(rule.get("sort_order") or 0),
    }


class _RuleEditor(QDialog):
    def __init__(self, rule: dict | None, sources: list[dict], parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("articleRuleEditor")
        self.setWindowTitle(tr("rules_edit" if rule is not None else "rules_add"))
        self.resize(500, 380)
        current = _normalize(rule or {})
        self.rule_id = current["id"]
        form = QFormLayout(self)
        self._form = form

        self.name_edit = QLineEdit(current["name"], self)
        self.name_edit.setObjectName("ruleNameEdit")
        form.addRow(tr("rule_name_label"), self.name_edit)
        self.pattern_edit = QLineEdit(current["pattern"], self)
        self.pattern_edit.setObjectName("rulePatternEdit")
        form.addRow(tr("rule_pattern_label"), self.pattern_edit)
        self.field_combo = QComboBox(self)
        self.field_combo.setObjectName("ruleFieldComboBox")
        for value in _FIELDS:
            self.field_combo.addItem(tr(f"rule_field_{value}"), value)
        self.field_combo.setCurrentIndex(self.field_combo.findData(current["match_field"]))
        form.addRow(tr("rule_field_label"), self.field_combo)
        self.source_combo = QComboBox(self)
        self.source_combo.setObjectName("ruleSourceComboBox")
        self.source_combo.addItem(tr("rule_source_all"), None)
        for source in sources:
            name = source.get("name") or source.get("url") or str(source["id"])
            self.source_combo.addItem(str(name), int(source["id"]))
        index = self.source_combo.findData(current["source_id"])
        self.source_combo.setCurrentIndex(index if index >= 0 else 0)
        form.addRow(tr("rule_source_label"), self.source_combo)
        self.action_combo = QComboBox(self)
        self.action_combo.setObjectName("ruleActionComboBox")
        for value in _ACTIONS:
            self.action_combo.addItem(tr(f"rule_action_{value}"), value)
        self.action_combo.setCurrentIndex(self.action_combo.findData(current["action"]))
        self.action_combo.currentIndexChanged.connect(self._update_value_visibility)
        form.addRow(tr("rule_action_label"), self.action_combo)
        self.value_edit = QLineEdit(current["action_value"], self)
        self.value_edit.setObjectName("ruleValueEdit")
        form.addRow(tr("rule_value_label"), self.value_edit)
        self._update_value_visibility()
        self.regex_check = QCheckBox(tr("rule_regex"), self)
        self.regex_check.setObjectName("ruleRegexCheckBox")
        self.regex_check.setChecked(current["use_regex"])
        form.addRow(self.regex_check)
        self.case_check = QCheckBox(tr("rule_case"), self)
        self.case_check.setObjectName("ruleCaseCheckBox")
        self.case_check.setChecked(current["case_sensitive"])
        form.addRow(self.case_check)
        self.enabled_check = QCheckBox(tr("rule_enabled"), self)
        self.enabled_check.setObjectName("ruleEnabledCheckBox")
        self.enabled_check.setChecked(current["enabled"])
        form.addRow(self.enabled_check)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self)
        self.buttons.setObjectName("ruleEditorButtons")
        self.buttons.accepted.connect(self._accept_if_valid)
        self.buttons.rejected.connect(self.reject)
        form.addRow(self.buttons)

    def _update_value_visibility(self) -> None:
        visible = self.action_combo.currentData() == "tag"
        self.value_edit.setVisible(visible)
        label = self._form.labelForField(self.value_edit)
        if label is not None:
            label.setVisible(visible)

    def _accept_if_valid(self) -> None:
        pattern = self.pattern_edit.text()
        if not pattern.strip():
            QMessageBox.warning(self, tr("warning_title"), tr("rule_empty_pattern"))
            return
        if self.action_combo.currentData() == "tag" and not self.value_edit.text().strip():
            QMessageBox.warning(self, tr("warning_title"), tr("rule_tag_required"))
            return
        if self.regex_check.isChecked():
            try:
                compile_safe_regex(pattern, 0 if self.case_check.isChecked() else re.IGNORECASE)
            except (re.error, ValueError, OverflowError, RecursionError):
                QMessageBox.warning(self, tr("warning_title"), tr("rule_invalid_regex"))
                return
        self.accept()

    def values(self) -> dict:
        return _normalize({
            "id": self.rule_id,
            "name": self.name_edit.text(),
            "pattern": self.pattern_edit.text(),
            "match_field": self.field_combo.currentData(),
            "source_id": self.source_combo.currentData(),
            "action": self.action_combo.currentData(),
            "action_value": self.value_edit.text(),
            "use_regex": self.regex_check.isChecked(),
            "case_sensitive": self.case_check.isChecked(),
            "enabled": self.enabled_check.isChecked(),
        })


class ArticleRulesDialog(QDialog):
    def __init__(self, rules: list[dict], sources: list[dict], parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("articleRulesDialog")
        self.setWindowTitle(tr("rules_title"))
        self.resize(820, 460)
        self._rules = [_normalize(rule) for rule in rules]
        self._sources = deepcopy(sources)

        hint = QLabel(tr("rules_hint"), self)
        hint.setObjectName("rulesHint")
        hint.setWordWrap(True)
        self.table = QTableWidget(0, 6, self)
        self.table.setObjectName("rulesTable")
        self.table.setHorizontalHeaderLabels([
            tr("rule_enabled"), tr("rule_name_label"), tr("rule_pattern_label"),
            tr("rule_field_label"), tr("rule_action_label"), tr("rule_source_label"),
        ])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        for column in (1, 2, 5):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._update_actions)
        self.table.cellDoubleClicked.connect(self._edit_rule)

        self.add_button = QPushButton(tr("rules_add"), self)
        self.add_button.setObjectName("rulesAddButton")
        self.add_button.clicked.connect(self._add_rule)
        self.edit_button = QPushButton(tr("rules_edit"), self)
        self.edit_button.setObjectName("rulesEditButton")
        self.edit_button.clicked.connect(self._edit_rule)
        self.delete_button = QPushButton(tr("rules_remove"), self)
        self.delete_button.setObjectName("rulesDeleteButton")
        self.delete_button.clicked.connect(self._delete_rules)
        self.up_button = QPushButton("↑ " + tr("rules_move_up"), self)
        self.up_button.setObjectName("rulesMoveUpButton")
        self.up_button.setAccessibleName(tr("rules_move_up"))
        set_tooltip(self.up_button, tr("rules_move_up"))
        self.up_button.clicked.connect(lambda: self._move_selected(-1))
        self.down_button = QPushButton("↓ " + tr("rules_move_down"), self)
        self.down_button.setObjectName("rulesMoveDownButton")
        self.down_button.setAccessibleName(tr("rules_move_down"))
        set_tooltip(self.down_button, tr("rules_move_down"))
        self.down_button.clicked.connect(lambda: self._move_selected(1))
        actions = QHBoxLayout()
        actions.addWidget(self.add_button)
        actions.addWidget(self.edit_button)
        actions.addWidget(self.delete_button)
        actions.addWidget(self.up_button)
        actions.addWidget(self.down_button)
        actions.addStretch()

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self)
        self.buttons.setObjectName("rulesButtons")
        self.buttons.accepted.connect(self._accept_if_valid)
        self.buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(hint)
        layout.addWidget(self.table)
        layout.addLayout(actions)
        layout.addWidget(self.buttons)
        source_names = {int(source["id"]): str(source.get("name") or source.get("url") or source["id"])
                        for source in self._sources}
        self._source_names = source_names
        for row in range(len(self._rules)):
            self.table.insertRow(row)
            self._update_row(row)
        self._update_actions()

    def _selected_rows(self) -> list[int]:
        return sorted(index.row() for index in self.table.selectionModel().selectedRows())

    def _update_actions(self) -> None:
        rows = self._selected_rows()
        count = len(rows)
        self.edit_button.setEnabled(count == 1)
        self.delete_button.setEnabled(count > 0)
        self.up_button.setEnabled(count == 1 and rows[0] > 0)
        self.down_button.setEnabled(count == 1 and rows[0] < len(self._rules) - 1)

    def _move_selected(self, delta: int) -> None:
        rows = self._selected_rows()
        if len(rows) != 1:
            return
        row = rows[0]
        target = row + delta
        if not 0 <= target < len(self._rules):
            return
        self._rules[row], self._rules[target] = self._rules[target], self._rules[row]
        self._update_row(row)
        self._update_row(target)
        self.table.selectRow(target)
        self._update_actions()

    def _accept_if_valid(self) -> None:
        seen_ids: set[int] = set()
        for rule in self._rules:
            if rule["id"] and rule["id"] in seen_ids:
                QMessageBox.warning(self, tr("warning_title"), tr("rule_duplicate_id"))
                return
            seen_ids.add(rule["id"])
            if not rule["pattern"].strip():
                QMessageBox.warning(self, tr("warning_title"), tr("rule_empty_pattern"))
                return
            if rule["action"] == "tag" and not rule["action_value"].strip():
                QMessageBox.warning(self, tr("warning_title"), tr("rule_tag_required"))
                return
            if rule["use_regex"]:
                try:
                    compile_safe_regex(
                        rule["pattern"], 0 if rule["case_sensitive"] else re.IGNORECASE)
                except (re.error, ValueError, OverflowError, RecursionError):
                    QMessageBox.warning(self, tr("warning_title"), tr("rule_invalid_regex"))
                    return
        self.accept()

    def _update_row(self, row: int) -> None:
        rule = self._rules[row]
        source = (tr("rule_source_all") if rule["source_id"] is None
                  else self._source_names.get(rule["source_id"], str(rule["source_id"])))
        values = (
            tr("btn_yes" if rule["enabled"] else "btn_no"), rule["name"], rule["pattern"],
            tr(f"rule_field_{rule['match_field']}"), tr(f"rule_action_{rule['action']}"), source,
        )
        for column, text in enumerate(values):
            item = QTableWidgetItem(text)
            set_tooltip(item, text)
            self.table.setItem(row, column, item)

    def _add_rule(self) -> None:
        editor = _RuleEditor(None, self._sources, self)
        if editor.exec() == QDialog.DialogCode.Accepted:
            self._rules.append(editor.values())
            row = len(self._rules) - 1
            self.table.insertRow(row)
            self._update_row(row)
            self.table.selectRow(row)

    def _edit_rule(self, *_args) -> None:
        rows = self._selected_rows()
        if len(rows) != 1:
            return
        row = rows[0]
        editor = _RuleEditor(self._rules[row], self._sources, self)
        if editor.exec() == QDialog.DialogCode.Accepted:
            self._rules[row] = editor.values()
            self._update_row(row)

    def _delete_rules(self) -> None:
        for row in reversed(self._selected_rows()):
            del self._rules[row]
            self.table.removeRow(row)
        self._update_actions()

    def values(self) -> list[dict]:
        values = deepcopy(self._rules)
        for order, rule in enumerate(values):
            rule["sort_order"] = order
        return values
