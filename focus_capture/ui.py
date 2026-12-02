"""バー（FC-DD-001 の F-012）。メインスレッドの tkinter で動く。"""

from __future__ import annotations

import os
import tkinter as tk
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from tkinter import simpledialog
from typing import Protocol

from focus_capture.storage import MODE_AUTO, MODE_MANUAL, MODE_STOP, MODES, Storage, StorageError

MODE_COLORS = {MODE_STOP: "#757575", MODE_MANUAL: "#1565c0", MODE_AUTO: "#c62828"}
FOREGROUND = "#ffffff"
NOTICE_EVENT = "<<WorkerNotice>>"


class Notice(Protocol):
    @property
    def kind(self) -> str: ...

    @property
    def message(self) -> str: ...

    @property
    def file_name(self) -> str | None: ...


@dataclass(frozen=True)
class BarActions:
    """バーの操作を受け取る処理。app が組み立てて渡す。"""

    change_mode: Callable[[str, str, str, str], None]  # 変更前、変更後、案件ID、手順名
    change_step: Callable[[str], None]
    capture: Callable[[], None]
    delete_last: Callable[[], None]
    request_report: Callable[[str, date], None]
    drain_notices: Callable[[], Sequence[Notice]]


class Bar:
    def __init__(self, root: tk.Tk, storage: Storage, actions: BarActions) -> None:
        self.root = root
        self.storage = storage
        self.actions = actions
        self.mode = MODE_STOP
        self.collapsed = False

        root.title("focus-capture")
        root.attributes("-topmost", True)
        root.attributes("-toolwindow", True)
        root.resizable(False, False)

        self.mode_var = tk.StringVar(value=MODE_STOP)
        self.case_var = tk.StringVar()
        self.step_var = tk.StringVar()
        self.last_var = tk.StringVar(value="直近の保存: なし")
        self.status_var = tk.StringVar()

        self.full = tk.Frame(root, padx=6, pady=4)
        self.strip = tk.Label(root, padx=8, pady=2, cursor="hand2")
        self.strip.bind("<Button-1>", lambda _event: self.expand())

        top = tk.Frame(self.full)
        top.pack(fill="x")
        self.radios = [
            tk.Radiobutton(
                top,
                text=mode,
                value=mode,
                variable=self.mode_var,
                command=self._on_mode_selected,
                indicatoron=True,
            )
            for mode in MODES
        ]
        for radio in self.radios:
            radio.pack(side="left")
        tk.Button(top, text="▲", width=2, command=self.collapse).pack(side="right")

        form = tk.Frame(self.full)
        form.pack(fill="x", pady=(4, 0))
        self.case_label = tk.Label(form, text="案件ID")
        self.case_label.grid(row=0, column=0, sticky="w")
        self.case_entry = tk.Entry(form, textvariable=self.case_var, width=24)
        self.case_entry.grid(row=0, column=1, sticky="we", padx=4)
        self.step_label = tk.Label(form, text="手順名")
        self.step_label.grid(row=1, column=0, sticky="w")
        tk.Entry(form, textvariable=self.step_var, width=24).grid(
            row=1, column=1, sticky="we", padx=4
        )
        self.step_var.trace_add("write", lambda *_args: actions.change_step(self.step_var.get()))

        self.last_label = tk.Label(self.full, textvariable=self.last_var, anchor="w")
        self.last_label.pack(fill="x", pady=(4, 0))
        self.status_label = tk.Label(
            self.full, textvariable=self.status_var, anchor="w", wraplength=320, justify="left"
        )
        self.status_label.pack(fill="x")

        buttons = tk.Frame(self.full)
        buttons.pack(fill="x", pady=(4, 0))
        self.capture_button = tk.Button(
            buttons, text="撮影", command=actions.capture, state="disabled"
        )
        self.capture_button.pack(side="left", padx=(0, 4))
        tk.Button(buttons, text="直前の1枚を削除", command=actions.delete_last).pack(side="left")
        tk.Button(buttons, text="HTMLレポート出力", command=self._on_report).pack(
            side="left", padx=4
        )
        tk.Button(buttons, text="保存先フォルダを開く", command=self._open_folder).pack(side="left")

        self.backgrounds: list[tk.Misc] = [
            self.full,
            top,
            form,
            buttons,
            self.case_label,
            self.step_label,
            self.last_label,
            self.status_label,
            self.strip,
            *self.radios,
        ]
        self.full.pack(fill="both")
        root.bind(NOTICE_EVENT, lambda _event: self._on_notices())
        self._apply_colors()

    # 表示 ----------------------------------------------------------------------
    def _apply_colors(self) -> None:
        color = MODE_COLORS[self.mode]
        for widget in self.backgrounds:
            widget["bg"] = color
        for widget in [self.case_label, self.step_label, self.last_label, self.status_label]:
            widget.configure(fg=FOREGROUND)
        self.strip.configure(fg=FOREGROUND, text=f"■ {self.mode}")
        for radio in self.radios:
            radio.configure(
                fg=FOREGROUND,
                selectcolor=color,
                activebackground=color,
                activeforeground=FOREGROUND,
            )

    def show_status(self, message: str) -> None:
        self.status_var.set(message)

    def collapse(self) -> None:
        if self.collapsed:
            return
        self.full.pack_forget()
        self.strip.pack(fill="x")
        self.collapsed = True

    def expand(self) -> None:
        if not self.collapsed:
            return
        self.strip.pack_forget()
        self.full.pack(fill="both")
        self.collapsed = False

    # 操作 ----------------------------------------------------------------------
    def _on_mode_selected(self) -> None:
        """モードの切り替え（FC-DD-001 の 3.2 の表 A）。"""
        new_mode = self.mode_var.get()
        old_mode = self.mode
        if new_mode == old_mode:
            return
        case_id = self.case_var.get().strip()
        if new_mode != MODE_STOP:
            try:
                Storage.case_folder(case_id)
            except StorageError:
                self.mode_var.set(old_mode)
                self.show_status("案件IDを入力してください")
                return
        self.mode = new_mode
        self.case_var.set(case_id)
        self.case_entry.configure(state="normal" if new_mode == MODE_STOP else "disabled")
        self.capture_button.configure(state="disabled" if new_mode == MODE_STOP else "normal")
        self._apply_colors()
        self.show_status("")
        self.actions.change_mode(old_mode, new_mode, case_id, self.step_var.get())

    def _on_report(self) -> None:
        case_id = self.case_var.get().strip()
        try:
            Storage.case_folder(case_id)
        except StorageError:
            self.show_status("案件IDを入力してください")
            return
        text = simpledialog.askstring(
            "HTMLレポート出力",
            "日付（YYYY-MM-DD）",
            initialvalue=f"{date.today():%Y-%m-%d}",
            parent=self.root,
        )
        if text is None:
            return
        try:
            day = datetime.strptime(text.strip(), "%Y-%m-%d").date()
        except ValueError:
            self.show_status("日付は YYYY-MM-DD で入力してください")
            return
        self.actions.request_report(case_id, day)

    def _open_folder(self) -> None:
        case_id = self.case_var.get().strip()
        candidates: list[Path] = []
        try:
            candidates += [
                self.storage.day_dir(case_id, date.today()),
                self.storage.case_dir(case_id),
            ]
        except StorageError:
            pass
        candidates.append(self.storage.save_root)
        for folder in candidates:
            if folder.is_dir():
                os.startfile(folder)
                return
        self.show_status("保存先フォルダがまだありません")

    def _on_notices(self) -> None:
        for notice in self.actions.drain_notices():
            if notice.kind in ("saved", "deleted") and notice.file_name:
                prefix = "直近の保存" if notice.kind == "saved" else "削除"
                self.last_var.set(f"{prefix}: {notice.file_name}")
            self.show_status(notice.message)
