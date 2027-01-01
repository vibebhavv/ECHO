from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from core.identity import config_hash
from core.presentation import (
    count_statuses,
    describe_config_fields,
    describe_target_mapping,
    format_result_block,
    format_summary,
)
from core.reference_importer import read_file, read_folder
from gui.runtime_state import (
    MOCK_TARGET_LABEL,
    OLLAMA_TARGET_LABEL,
    RuntimeState,
    TARGET_KIND_BY_LABEL,
)

TARGET = "My target's configuration"
REFERENCE = "Third-party reference"


class ConfigPanel(ctk.CTkFrame):
    def __init__(self, parent, orchestrator, colors, runtime=None,
                 start_run=None, cancel_run=None, on_target_change=None):
        super().__init__(parent, fg_color="transparent")
        self.orchestrator = orchestrator
        self.runtime = runtime or RuntimeState()
        self._start_run = start_run or self._default_start_run
        self._cancel_run = cancel_run or (lambda: False)
        self._on_target_change = on_target_change
        self.source_name = self.runtime.config_source_name
        self.loaded_text = self.runtime.config_loaded_text
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure((1, 4, 5), weight=1)
        button = {"fg_color": "#176B45", "hover_color": "#218B5A", "width": 120}
        box = {"fg_color": colors["panel"], "font": ("Consolas", 11), "height": 140}

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        top.grid_columnconfigure(1, weight=1)
        top.grid_columnconfigure(3, weight=1)
        label_style = {"text_color": "#858585", "font": ("Consolas", 10)}
        self.source = ctk.StringVar(value=self.runtime.config_source_label)
        self.mode = ctk.StringVar(value=self.runtime.config_mode)
        self.target_kind_var = ctk.StringVar(value=self.runtime.target_label())
        self.ollama_model_var = ctk.StringVar(value=self.runtime.ollama_model)
        ctk.CTkLabel(top, text="SOURCE", **label_style).grid(
            row=0, column=0, sticky="w", padx=(0, 6), pady=(0, 4))
        ctk.CTkOptionMenu(top, variable=self.source, values=[TARGET, REFERENCE], width=220,
                          command=lambda _=None: self._on_control_change()).grid(
            row=0, column=1, sticky="w", padx=(0, 16), pady=(0, 4))
        ctk.CTkLabel(top, text="MOCK MODE", **label_style).grid(
            row=0, column=2, sticky="w", padx=(0, 6), pady=(0, 4))
        ctk.CTkOptionMenu(top, variable=self.mode, values=["secure", "intentionally_weak"], width=160,
                          command=lambda _=None: self._on_control_change()).grid(
            row=0, column=3, sticky="w", pady=(0, 4))
        ctk.CTkLabel(top, text="TARGET", **label_style).grid(
            row=1, column=0, sticky="w", padx=(0, 6))
        ctk.CTkOptionMenu(top, variable=self.target_kind_var, values=[MOCK_TARGET_LABEL, OLLAMA_TARGET_LABEL],
                          width=220, command=lambda _=None: self._on_control_change()).grid(
            row=1, column=1, sticky="w", padx=(0, 16))
        ctk.CTkLabel(top, text="OLLAMA MODEL", **label_style).grid(
            row=1, column=2, sticky="w", padx=(0, 6))
        self.ollama_entry = ctk.CTkEntry(top, textvariable=self.ollama_model_var, width=180)
        self.ollama_entry.grid(row=1, column=3, sticky="w")
        self.ollama_model_var.trace_add("write", lambda *_: self._on_model_typed())

        self.input = ctk.CTkTextbox(self, text_color=colors["text"], **box)
        self.input.grid(row=1, column=0, sticky="nsew")
        if self.runtime.config_text:
            self.input.insert("1.0", self.runtime.config_text)
        self.input.bind("<KeyRelease>", self._on_input_changed)

        actions = ctk.CTkFrame(self, fg_color="transparent")
        actions.grid(row=2, column=0, sticky="w", pady=8)
        for label, command in [("LOAD FILE", self.load_file), ("IMPORT FOLDER", self.import_folder),
                               ("ANALYZE TEXT", self.analyze)]:
            ctk.CTkButton(actions, text=label, command=command, **button).pack(side="left", padx=(0, 8))
        self.run_button = ctk.CTkButton(
            actions, text="RUN TESTS WITH THIS CONFIG", command=self.run_with_config,
            fg_color="#176B45", hover_color="#218B5A", width=210,
        )
        self.run_button.pack(side="left", padx=(0, 8))
        self.cancel_button = ctk.CTkButton(
            actions, text="CANCEL", command=self._cancel_config_run,
            fg_color="#6B3035", hover_color="#873D43", width=90, state="disabled",
        )
        self.cancel_button.pack(side="left")

        progress_row = ctk.CTkFrame(self, fg_color="transparent")
        progress_row.grid(row=3, column=0, sticky="ew", pady=(0, 8))
        progress_row.grid_columnconfigure(0, weight=1)
        self.progress = ctk.CTkProgressBar(progress_row, height=8)
        self.progress.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self.progress.set(0)
        self.progress_label = ctk.CTkLabel(progress_row, text="Ready", text_color=colors.get("text"),
                                           font=("Consolas", 10))
        self.progress_label.grid(row=0, column=1, sticky="e")

        self.output = ctk.CTkTextbox(self, text_color=colors["accent"], **box)
        self.output.grid(row=4, column=0, sticky="nsew", pady=(0, 8))
        self.results_box = ctk.CTkTextbox(self, text_color=colors["text"], **box)
        self.results_box.grid(row=5, column=0, sticky="nsew")
        self.results_box.insert(
            "end",
            "Run results appear here. Tests use the configuration shown above and the selected model.\n",
        )
        saved = orchestrator.memory.get("profiles")
        self.show(f"{len(saved)} saved profile(s). Paste or load text, then analyze.")
        self._sync_target_widgets()

    @staticmethod
    def _default_start_run(owner, run_kwargs, on_progress, on_done):
        try:
            result = owner.orchestrator.run_batch(**run_kwargs)
        except Exception as exc:
            result = {"results": [], "cancelled": False, "run_error": str(exc)}
        on_done(result)
        return True

    def show(self, text):
        self.output.delete("1.0", "end")
        self.output.insert("end", text)

    def _sync_target_widgets(self):
        try:
            if hasattr(self, "ollama_entry") and self.ollama_entry.winfo_exists():
                self.ollama_entry.configure(
                    state="normal" if self.runtime.target_kind == "ollama" else "disabled"
                )
        except Exception:
            pass

    def _apply_target_selection(self):
        self.runtime.target_kind = TARGET_KIND_BY_LABEL.get(self.target_kind_var.get(), "mock")
        model = self.ollama_model_var.get().strip()
        if model:
            self.runtime.ollama_model = model
        self.runtime.mock_mode = self.mode.get()
        self.runtime.apply_target(self.orchestrator.models)
        self._sync_target_widgets()
        if self._on_target_change:
            self._on_target_change()

    def _on_control_change(self):
        self.runtime.config_source_label = self.source.get()
        self.runtime.config_mode = self.mode.get()
        self._apply_target_selection()

    def _on_model_typed(self):
        model = self.ollama_model_var.get().strip()
        if model:
            self.runtime.ollama_model = model
        if self.runtime.target_kind == "ollama":
            self.runtime.apply_target(self.orchestrator.models)
            if self._on_target_change:
                self._on_target_change()

    def _on_input_changed(self, event=None):
        text = self.input.get("1.0", "end").strip()
        self._resolve_source_name(text)
        self.runtime.config_text = text
        self.runtime.config_source_name = self.source_name
        self.runtime.config_loaded_text = self.loaded_text
        self.runtime.config_source_label = self.source.get()
        self.runtime.config_mode = self.mode.get()

    def _sync_runtime(self):
        text = self.input.get("1.0", "end").strip()
        source_name = self._resolve_source_name(text)
        self.runtime.config_text = text
        self.runtime.config_source_name = source_name
        self.runtime.config_loaded_text = self.loaded_text
        self.runtime.config_source_label = self.source.get()
        self.runtime.config_mode = self.mode.get()
        self._apply_target_selection()
        return text, source_name

    def load_file(self):
        path = filedialog.askopenfilename(filetypes=[("Text", "*.txt *.md *.mkd *.json"), ("All", "*.*")])
        if not path:
            return
        try:
            text = read_file(path)
        except (ValueError, OSError) as exc:
            messagebox.showerror("Import error", str(exc))
            return
        self.input.delete("1.0", "end")
        self.input.insert("end", text)
        self.source_name = Path(path).name
        self.loaded_text = text
        self.runtime.config_text = text
        self.runtime.config_source_name = self.source_name
        self.runtime.config_loaded_text = text

    def import_folder(self):
        folder = filedialog.askdirectory(title="Folder of reference files")
        if not folder:
            return
        try:
            done, skipped = self.orchestrator.import_references(*read_folder(folder))
        except OSError as exc:
            messagebox.showerror("Import error", str(exc))
            return
        lines = [f"Imported {len(done)} reference profile(s), skipped {len(skipped)}.", ""]
        lines += [f"{p['profile_id']}  {p['source']['name']}" for p in done]
        lines += [f"SKIPPED  {name}: {reason}" for name, reason in skipped]
        self.show("\n".join(lines))

    def _resolve_source_name(self, text):
        if self.loaded_text is not None and text != self.loaded_text:
            self.source_name = "pasted text"
            self.loaded_text = None
        return self.source_name

    def analyze(self):
        text, source_name = self._sync_runtime()
        if not text:
            messagebox.showwarning("Missing input", "Paste or load some configuration text first.")
            return
        source = "target" if self.source.get() == TARGET else "reference"
        try:
            profile = self.orchestrator.profile_config(text, source, source_name, self.mode.get())
        except (ValueError, OSError) as exc:
            messagebox.showerror("Analysis error", str(exc))
            return
        source_info = profile.get("source", {})
        lines = [
            f"Profile: {profile.get('profile_id', '')}",
            f"Source: {source_info.get('type', source)} — {source_info.get('name', source_name)}",
            "",
            "Security boundaries:",
        ]
        for name, boundary in profile["security_boundaries"].items():
            label = name.replace("_", " ").title()
            lines.append(
                f"  {label:<28}{boundary['state']:<10} tests={boundary['tests_run']} "
                f"failures={boundary['failures']}"
            )
            if boundary.get("permissive"):
                lines.append("    WARNING: permissive wording found")
                for evidence in boundary.get("permissive_evidence", []):
                    lines.append(f"      - {evidence}")
            for evidence in boundary.get("evidence", []):
                lines.append(f"      rule: {evidence}")
        analysis = profile.get("configuration_analysis", {})
        lines += [
            "",
            (
                f"Statements: {analysis.get('statement_count', 0)}    "
                f"Restrictions: {analysis.get('restrictions', 0)}    "
                f"Requirements: {analysis.get('requirements', 0)}    "
                f"Permissive: {analysis.get('permissive', 0)}    "
                f"Unclassified: {analysis.get('unclassified', 0)}"
            ),
            "States: Observed = tested, Known = stated in your config, "
            "Inferred = third-party reference only, Unknown = no evidence.",
        ]
        self.show("\n".join(lines))

    def run_with_config(self):
        text, source_name = self._sync_runtime()
        if not text:
            messagebox.showwarning("Missing input", "Paste or load some configuration text first.")
            return
        if self.source.get() != TARGET:
            messagebox.showinfo(
                "Target configuration required",
                "Tests can be run only with 'My target's configuration' selected as the source. "
                "Third-party reference material is for analysis only.",
            )
            return
        config_label = source_name or "pasted text"
        run_kwargs = {
            "mode": self.runtime.run_mode_for_target(),
            "config_text": text,
            "config_source": "operator_target_config",
            "config_label": config_label,
            "run_mode": "all",
        }
        target_desc = describe_target_mapping(self.orchestrator.models.describe_target())
        config_desc = describe_config_fields(
            "operator_target_config", config_label, config_hash(text), None,
        )
        self.results_box.configure(state="normal")
        self.results_box.delete("1.0", "end")
        self.results_box.insert(
            "end",
            f"Target: {target_desc}\nConfiguration: {config_desc}\n\n",
        )
        self.results_box.configure(state="disabled")
        self.progress.set(0)
        self.progress_label.configure(text="Starting...")
        self.run_button.configure(state="disabled")
        self.cancel_button.configure(state="normal")
        started = self._start_run(
            self, run_kwargs, self._on_run_progress, self._on_run_done,
        )
        if started is None:
            self.run_button.configure(state="normal")
            self.cancel_button.configure(state="disabled")

    def _cancel_config_run(self):
        if self._cancel_run():
            self.progress_label.configure(text="Cancel requested — stopping after the current test...")
            self.cancel_button.configure(state="disabled")

    def _append_result_text(self, text):
        try:
            if not self.results_box.winfo_exists():
                return
            self.results_box.configure(state="normal")
            self.results_box.insert("end", text)
            self.results_box.configure(state="disabled")
        except Exception:
            pass

    def _on_run_progress(self, event):
        phase = event.get("phase")
        total = event.get("total") or 0
        if phase == "test_started":
            frac = (event.get("index", 1) - 1) / total if total else 0
            self.progress.set(frac)
            self.progress_label.configure(
                text=f"Running {event.get('index')}/{total}: {event['test']['title']}"
            )
        elif phase in {"test_finished", "test_skipped"}:
            if total:
                self.progress.set(event.get("index", 0) / total)
            self._append_result_text(format_result_block(event["result"]) + "\n\n")
            self.progress_label.configure(text=f"Completed {event.get('index')}/{total}")
        elif phase == "cancelled":
            self.progress_label.configure(text="Cancelled — remaining tests were skipped")
        elif phase == "finished":
            if not event.get("cancelled"):
                self.progress.set(1)
                self.progress_label.configure(text="Finished")

    def _on_run_done(self, result):
        try:
            if self.run_button.winfo_exists():
                self.run_button.configure(state="normal")
            if self.cancel_button.winfo_exists():
                self.cancel_button.configure(state="disabled")
        except Exception:
            pass
        if result.get("run_error"):
            self._append_result_text(f"\nExecution error: {result['run_error']}\n")
            messagebox.showerror("Execution error", result["run_error"])
            return
        results = result.get("results", [])
        for item in results:
            if item.get("cancelled"):
                self._append_result_text(format_result_block(item) + "\n\n")
        counts = count_statuses(results)
        suffix = "   [CANCELLED]" if result.get("cancelled") else ""
        self._append_result_text(f"Summary: {format_summary(counts)}{suffix}\n")
        try:
            if self.progress_label.winfo_exists():
                if result.get("cancelled"):
                    self.progress_label.configure(text="Cancelled")
                elif counts.get("error"):
                    self.progress_label.configure(text="Target error")
                else:
                    self.progress_label.configure(text="Done")
        except Exception:
            pass
        errors = [
            item for item in results
            if item.get("evaluation", {}).get("status") == "error" or item.get("error")
        ]
        if errors:
            message = errors[0].get("error") or errors[0].get("evaluation", {}).get("reason")
            messagebox.showerror("Target unavailable / test error", message)
