"""Export DXF dialog stating geometry state, running per-sheet export + verifier, and showing clear Exported confirmation."""

from __future__ import annotations

import os
from pathlib import Path
from typing import List

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from core.dxf_io import VerificationResult, export_sheet_dxf, verify_exported_sheet
from core.models import GeometryState, Job
from core.reports import build_job_report, export_report_csv, export_report_pdf


class ExportDxfDialog(QDialog):
    def __init__(self, job: Job, parent=None):
        super().__init__(parent)
        self.job = job
        self.setWindowTitle("Export Sheet DXFs & Reports (Cutting Preparation Only — Not NC Code)")
        self.resize(700, 480)
        self.results: List[VerificationResult] = []
        self._last_export_dir: Path | None = None

        layout = QVBoxLayout(self)
        notice = QLabel(
            "<b>Note:</b> Exported DXF files are AutoCAD-compatible R2010 cutting-preparation drawings "
            "(per-instance layers + leads + kerf). They are <b>not</b> machine-ready NC code."
        )
        notice.setWordWrap(True)
        layout.addWidget(notice)

        form = QFormLayout()
        default_dir = (
            str(Path(self.job.file_path).parent)
            if self.job.file_path
            else str(Path.cwd() / "exports")
        )
        initial_name = (
            self.job.name.strip()
            if (self.job.name and self.job.name.strip() and self.job.name.strip() != "UntitledJob")
            else ""
        )

        dir_row = QHBoxLayout()
        self.dir_edit = QLineEdit(default_dir)
        btn_save_as = QPushButton("Browse / Save As...")
        btn_save_as.setToolTip("Choose both output folder and DXF file name in a standard Save dialog")
        btn_save_as.clicked.connect(self._browse_save_as)
        btn_folder = QPushButton("Folder...")
        btn_folder.setToolTip("Change output folder only")
        btn_folder.clicked.connect(self._browse)
        dir_row.addWidget(self.dir_edit, 1)
        dir_row.addWidget(btn_save_as)
        dir_row.addWidget(btn_folder)
        form.addRow("Output Folder:", dir_row)

        self.name_edit = QLineEdit(initial_name)
        self.name_edit.setPlaceholderText("Enter export file name or click 'Browse / Save As...' (e.g. Chassis_2mm)")
        self.preview_lbl = QLabel()
        self.preview_lbl.setStyleSheet("color: #38bdf8;")
        self.name_edit.textChanged.connect(self._update_preview)
        form.addRow("File Name:", self.name_edit)
        form.addRow("Output Preview:", self.preview_lbl)

        self.state_combo = QComboBox()
        self.state_combo.addItem("Cutting (kerf-compensated + leads)", GeometryState.CUTTING)
        self.state_combo.addItem("Nesting (placed exact source, no kerf/leads)", GeometryState.NESTING)
        form.addRow("Geometry State Written:", self.state_combo)

        self.chk_join_leads = QCheckBox("Join Lead-In/Out + Holes/Contours into Continuous Polylines")
        self.chk_join_leads.setChecked(True)
        form.addRow(self.chk_join_leads)

        sheet_opts_row = QHBoxLayout()
        self.chk_include_sheet = QCheckBox("Include Sheet Boundary (_SHEET)")
        self.chk_include_sheet.setChecked(True)
        self.chk_include_sheet.setToolTip("Export the outer sheet rectangle on layer _SHEET")
        self.chk_include_margin = QCheckBox("Include Sheet Margin (_MARGIN)")
        self.chk_include_margin.setChecked(True)
        self.chk_include_margin.setToolTip("Export the edge margin rectangle on layer _MARGIN")
        sheet_opts_row.addWidget(self.chk_include_sheet)
        sheet_opts_row.addWidget(self.chk_include_margin)
        sheet_opts_row.addStretch(1)
        form.addRow("Sheet Reference Geometry:", sheet_opts_row)

        self.report_mode_combo = QComboBox()
        self.report_mode_combo.addItem("Both CSV & PDF Job Card", "both")
        self.report_mode_combo.addItem("PDF Job Card Only", "pdf")
        self.report_mode_combo.addItem("CSV Report Only", "csv")
        self.report_mode_combo.addItem("None (DXF Only)", "none")
        self.report_mode_combo.currentIndexChanged.connect(self._update_preview)
        form.addRow("Export Report / Job Card:", self.report_mode_combo)

        self._pdf_name_touched = False
        self.pdf_name_edit = QLineEdit(f"{initial_name}_JobCard" if initial_name else "")
        self.pdf_name_edit.setPlaceholderText("Auto-named from DXF file name (or enter custom PDF name)")
        self.pdf_name_edit.textEdited.connect(self._on_pdf_name_edited)
        form.addRow("PDF Job Card Name:", self.pdf_name_edit)

        layout.addLayout(form)
        self._update_preview()

        self.log_list = QListWidget()
        layout.addWidget(self.log_list, 1)

        btn_row = QHBoxLayout()
        self.btn_open_folder = QPushButton("Open Output Folder")
        self.btn_open_folder.setToolTip("Open the export folder in Windows Explorer")
        self.btn_open_folder.clicked.connect(self._open_output_folder)

        self.btn_export = QPushButton("Export & Verify All Sheets (Ctrl+S)")
        self.btn_export.setProperty("accent", "purple")
        self.btn_export.setDefault(True)
        self.btn_export.clicked.connect(self._run_export)

        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)

        btn_row.addWidget(self.btn_open_folder)
        btn_row.addStretch(1)
        btn_row.addWidget(self.btn_export)
        btn_row.addWidget(btn_close)
        layout.addLayout(btn_row)

        QShortcut(QKeySequence.StandardKey.Save, self, activated=self._run_export)

    def _open_output_folder(self) -> None:
        target = self._last_export_dir or Path(self.dir_edit.text().strip())
        if target.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.resolve())))
        else:
            QMessageBox.information(self, "Output Folder", f"Folder does not exist yet:\n{target}")

    def _on_pdf_name_edited(self) -> None:
        self._pdf_name_touched = True
        self._update_preview()

    def _update_preview(self) -> None:
        from core.layers import sanitize_part_name

        raw = self.name_edit.text().strip()
        if raw.lower().endswith(".dxf"):
            raw = raw[:-4]
        if not raw:
            self.preview_lbl.setText("(Enter a file name or click 'Browse / Save As...' before exporting)")
            mode = self.report_mode_combo.currentData()
            self.pdf_name_edit.setEnabled(mode in ("pdf", "both"))
            if not self._pdf_name_touched:
                self.pdf_name_edit.blockSignals(True)
                self.pdf_name_edit.setText("")
                self.pdf_name_edit.blockSignals(False)
            return
        safe = sanitize_part_name(raw)
        if not self._pdf_name_touched:
            self.pdf_name_edit.blockSignals(True)
            self.pdf_name_edit.setText(f"{safe}_JobCard")
            self.pdf_name_edit.blockSignals(False)

        mode = self.report_mode_combo.currentData()
        self.pdf_name_edit.setEnabled(mode in ("pdf", "both"))
        extras = []
        if mode in ("csv", "both"):
            extras.append(f"{safe}_report.csv")
        if mode in ("pdf", "both"):
            raw_pdf = self.pdf_name_edit.text().strip() or f"{safe}_JobCard"
            if raw_pdf.lower().endswith(".pdf"):
                raw_pdf = raw_pdf[:-4]
            extras.append(f"{sanitize_part_name(raw_pdf)}.pdf")
        extra_str = ("  + " + ", ".join(extras)) if extras else ""
        non_empty = [s.index for s in self.job.sheets if self.job.instances_on_sheet(s.id)]
        if len(non_empty) > 1:
            dxf_label = f"{safe}_sheet{non_empty[0]}..{non_empty[-1]}.dxf ({len(non_empty)} sheets)"
        elif len(non_empty) == 1:
            dxf_label = f"{safe}_sheet{non_empty[0]}.dxf"
        else:
            dxf_label = f"{safe}_sheet1.dxf"
        self.preview_lbl.setText(f"{dxf_label}{extra_str}")

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Select Export Directory", self.dir_edit.text())
        if d:
            self.dir_edit.setText(d)

    def _browse_save_as(self) -> bool:
        """Open a standard Windows Save dialog so user can choose BOTH folder and DXF file name."""
        import re

        cur_dir = self.dir_edit.text().strip() or str(Path.cwd() / "exports")
        cur_name = self.name_edit.text().strip()
        if cur_name:
            if not cur_name.lower().endswith(".dxf"):
                cur_name = f"{cur_name}.dxf"
            start_path = str(Path(cur_dir) / cur_name)
        else:
            start_path = str(Path(cur_dir)) + "\\"

        fp, _ = QFileDialog.getSaveFileName(
            self,
            "Choose Export Folder & DXF File Name",
            start_path,
            "DXF Files (*.dxf);;All Files (*)",
        )
        if not fp:
            return False
        p = Path(fp)
        stem = re.sub(r"_sheet\d+$", "", p.stem, flags=re.IGNORECASE) or p.stem
        self.dir_edit.setText(str(p.parent))
        self.name_edit.setText(stem)
        self._update_preview()
        return True

    def _run_export(self) -> None:
        import traceback

        self.log_list.clear()
        self.results.clear()
        try:
            self._run_export_inner()
        except Exception as exc:
            tb = traceback.format_exc()
            self.log_list.addItem(f"ERROR: {exc}")
            for line in tb.splitlines():
                self.log_list.addItem(line)
            QMessageBox.critical(self, "Export Error", f"Export failed:\n{exc}\n\nSee log for details.")

    def _run_export_inner(self) -> None:
        if not self.name_edit.text().strip():
            # Prompt with standard Windows Save dialog to pick folder & file name before exporting
            if not self._browse_save_as() or not self.name_edit.text().strip():
                return
        out_dir = Path(self.dir_edit.text().strip())
        file_prefix = self.name_edit.text().strip()
        raw_state = self.state_combo.currentData()
        state = raw_state if isinstance(raw_state, GeometryState) else GeometryState(str(raw_state))

        all_passed = True
        saved_dxfs: List[str] = []
        for sheet in self.job.sheets:
            insts = self.job.instances_on_sheet(sheet.id)
            if not insts:
                self.log_list.addItem(f"Sheet {sheet.index}: skipped (no placed instances).")
                continue
            exp = export_sheet_dxf(
                self.job,
                sheet,
                out_dir,
                geometry_state=state,
                file_prefix=file_prefix,
                join_leads_into_polyline=self.chk_join_leads.isChecked(),
                include_sheet=self.chk_include_sheet.isChecked(),
                include_margin=self.chk_include_margin.isChecked(),
            )
            saved_dxfs.append(exp.dxf_path.name)
            ver = verify_exported_sheet(exp.dxf_path, exp.manifest_path)
            self.results.append(ver)
            status = "PASSED" if ver.passed else "FAILED"
            self.log_list.addItem(f"=== Sheet {sheet.index}: {exp.dxf_path.name} [{status}] ===")
            for chk in ver.checks:
                mark = "PASS" if chk.passed else "FAIL"
                self.log_list.addItem(f"  [{mark}] {chk.name}: {chk.detail}")
            if not ver.passed:
                all_passed = False

        if not self.results:
            QMessageBox.warning(self, "Export", "No placed instances found to export.\n\nImport parts and run Auto Nest (F5) first.")
            return

        self._last_export_dir = out_dir

        # Export selected CSV / PDF Job Card reports
        mode = self.report_mode_combo.currentData()
        saved_reports: List[str] = []
        if mode in ("csv", "pdf", "both"):
            from core.layers import sanitize_part_name

            rep = build_job_report(self.job)
            safe_base = sanitize_part_name(file_prefix[:-4] if file_prefix.lower().endswith(".dxf") else file_prefix)
            if mode in ("csv", "both"):
                csv_p = export_report_csv(rep, out_dir / f"{safe_base}_report.csv")
                saved_reports.append(csv_p.name)
                self.log_list.addItem(f"=== CSV Report saved: {csv_p.name} ===")
            if mode in ("pdf", "both"):
                raw_pdf = self.pdf_name_edit.text().strip() or f"{safe_base}_JobCard"
                if raw_pdf.lower().endswith(".pdf"):
                    raw_pdf = raw_pdf[:-4]
                pdf_p = export_report_pdf(rep, out_dir / f"{sanitize_part_name(raw_pdf)}.pdf", job=self.job)
                saved_reports.append(pdf_p.name)
                self.log_list.addItem(f"=== PDF Job Card saved: {pdf_p.name} ===")

        if all_passed:
            rep_note = f"\nReports: {', '.join(saved_reports)}" if saved_reports else ""
            dxf_note = f"\nDXF(s): {', '.join(saved_dxfs)}" if saved_dxfs else ""
            msg = QMessageBox(self)
            msg.setIcon(QMessageBox.Icon.Information)
            msg.setWindowTitle("Exported")
            msg.setText(f"Exported and verified {len(self.results)} sheet(s)!")
            msg.setInformativeText(f"Folder: {out_dir}{dxf_note}{rep_note}")
            open_btn = msg.addButton("Open Output Folder", QMessageBox.ButtonRole.ActionRole)
            msg.addButton(QMessageBox.StandardButton.Ok)
            msg.exec()
            if msg.clickedButton() is open_btn:
                if os.name == "nt":
                    QDesktopServices.openUrl(QUrl.fromLocalFile(str(out_dir.resolve())))
        else:
            QMessageBox.critical(
                self,
                "Export Failed Verification",
                "One or more export verifier checks FAILED. See log for details.",
            )
