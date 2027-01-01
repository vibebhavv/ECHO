import json
import html
import queue
import threading
from datetime import datetime
import customtkinter as ctk
from tkinter import messagebox

from config import APP_NAME, REPORTS_DIR
from core.comparison import compare_run_keys, format_comparison, list_saved_runs
from core.identity import config_hash
from core.presentation import (
    count_statuses,
    describe_config_fields,
    describe_system_context,
    describe_target_fields,
    describe_target_mapping,
    format_result_block,
    format_stored_record,
    format_summary,
)
from core.reviews import (
    VALID_VERDICTS,
    latest_reviews,
    record_has_visible_reply,
    record_key,
    save_review,
)
from gui.config_panel import ConfigPanel
from gui.runtime_state import (
    MOCK_TARGET_LABEL,
    NO_CONFIG_LABEL,
    OLLAMA_TARGET_LABEL,
    RUN_MODES,
    RuntimeState,
    TARGET_KIND_BY_LABEL,
    USE_CONFIG_LABEL,
    TARGET_CONFIG_SOURCE,
)


BG = "#050505"
PANEL = "#101010"
PANEL_ALT = "#151515"
GREEN = "#35D07F"
MUTED = "#858585"
WHITE = "#EAEAEA"
RED = "#E06C75"
YELLOW = "#D7BA7D"


class ECHODashboard(ctk.CTk):
    def __init__(self, orchestrator, memory, models):
        super().__init__()
        self.orchestrator = orchestrator
        self.memory = memory
        self.models = models
        self.runtime = RuntimeState()
        self._run_queue = queue.Queue()
        self._active_cancel = None
        self.current_section = None
        self._memory_select_key = None
        self.geometry("1180x760")
        self.minsize(980, 650)
        self.configure(fg_color=BG)
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("green")
        self._build()
        self._poll_run_queue()
        self.refresh_stats()

    def _build(self):
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        sidebar = ctk.CTkFrame(self, width=220, fg_color="#090909", corner_radius=0)
        sidebar.grid(row=0, column=0, sticky="nsew")
        sidebar.grid_propagate(False)

        ctk.CTkLabel(sidebar, text="E C H O", font=("Segoe UI", 27, "bold"),
                     text_color=GREEN).pack(anchor="w", padx=22, pady=(26, 0))
        ctk.CTkLabel(sidebar, text="LLM SECURITY RESEARCH", font=("Consolas", 10),
                     text_color=MUTED).pack(anchor="w", padx=23, pady=(2, 28))

        self.nav_buttons = {}
        for label in ["Dashboard", "Testing", "Memory", "Configuration"]:
            btn = ctk.CTkButton(
                sidebar, text=label, anchor="w", height=39,
                fg_color="#171717" if label == "Dashboard" else "transparent",
                hover_color="#202020", text_color=WHITE,
                command=lambda name=label: self.show_section(name)
            )
            btn.pack(fill="x", padx=12, pady=3)
            self.nav_buttons[label] = btn

        ctk.CTkFrame(sidebar, height=1, fg_color="#242424").pack(fill="x", padx=15, pady=(22, 12))
        ctk.CTkLabel(sidebar, text="RUNTIME", text_color=MUTED,
                     font=("Consolas", 10, "bold")).pack(anchor="w", padx=20)
        self.runtime_title = ctk.CTkLabel(sidebar, text="MOCK SIMULATION", text_color=GREEN,
                                          font=("Consolas", 11))
        self.runtime_title.pack(anchor="w", padx=20, pady=(7, 2))
        self.runtime_detail = ctk.CTkLabel(sidebar, text="", text_color=MUTED,
                                           font=("Segoe UI", 11), wraplength=180,
                                           justify="left")
        self.runtime_detail.pack(anchor="w", padx=20)

        self.content = ctk.CTkFrame(self, fg_color=BG, corner_radius=0)
        self.content.grid(row=0, column=1, sticky="nsew", padx=25, pady=22)
        self.content.grid_columnconfigure(0, weight=1)
        self.content.grid_rowconfigure(2, weight=1)
        self._update_runtime_labels()
        self.show_section("Dashboard")

    def _update_runtime_labels(self):
        try:
            desc = self.models.describe_target()
        except Exception:
            desc = {}
        provider = desc.get("provider")
        if provider == "simulation":
            title = "MOCK SIMULATION"
        elif provider == "ollama":
            title = "OLLAMA (LOCAL)"
        else:
            title = str(provider or "TARGET").upper()
        detail = str(desc.get("model", ""))
        if desc.get("mode"):
            detail += f" ({desc.get('mode')})"
        try:
            if getattr(self, "runtime_title", None) is not None and self.runtime_title.winfo_exists():
                self.runtime_title.configure(text=title)
            if getattr(self, "runtime_detail", None) is not None and self.runtime_detail.winfo_exists():
                self.runtime_detail.configure(text=detail)
        except Exception:
            pass

    def clear_content(self):
        for child in self.content.winfo_children():
            child.destroy()

    def header(self, title, subtitle):
        ctk.CTkLabel(self.content, text=title, font=("Segoe UI", 27, "bold"),
                     text_color=WHITE).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(self.content, text=subtitle, font=("Segoe UI", 12),
                     text_color=MUTED).grid(row=1, column=0, sticky="w", pady=(3, 18))

    def show_section(self, section):
        if self._active_cancel is not None and self.current_section and section != self.current_section:
            messagebox.showwarning(
                "Run in progress",
                "A test run is in progress. Wait for it to finish or cancel it first.",
            )
            return
        for name, btn in self.nav_buttons.items():
            btn.configure(fg_color="#171717" if name == section else "transparent")
        if self.current_section == "Configuration":
            # Preserve the visible config draft even if the last edit was a paste
            # or other change that did not fire a key-release binding.
            for child in self.content.winfo_children():
                if isinstance(child, ConfigPanel):
                    try:
                        child._on_input_changed()
                    except Exception:
                        pass
        self.clear_content()
        self.current_section = section
        if section == "Dashboard":
            self._dashboard()
        elif section == "Testing":
            self._testing()
        elif section == "Memory":
            self._memory()
        elif section == "Configuration":
            self._configuration()

    # ------------------------------------------------------------------ runs
    def _start_run(self, owner, run_kwargs, on_progress, on_done):
        if self._active_cancel is not None:
            messagebox.showwarning("Run in progress", "Wait for the current run to finish or cancel it.")
            return None
        cancel_event = threading.Event()
        self._active_cancel = cancel_event

        def worker():
            try:
                result = self.orchestrator.run_batch(
                    progress=lambda event: self._run_queue.put(("progress", owner, on_progress, event)),
                    cancel_event=cancel_event,
                    **run_kwargs,
                )
            except Exception as exc:
                result = {
                    "results": [],
                    "cancelled": False,
                    "run_error": str(exc),
                    "target": self.models.describe_target(),
                }
            self._run_queue.put(("done", owner, on_done, result))

        threading.Thread(target=worker, daemon=True).start()
        return cancel_event

    def cancel_run(self):
        if self._active_cancel is not None:
            self._active_cancel.set()
            return True
        return False

    def _poll_run_queue(self):
        while True:
            try:
                kind, owner, callback, payload = self._run_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "done":
                self._active_cancel = None
            try:
                alive = bool(owner.winfo_exists())
            except Exception:
                alive = False
            if alive:
                try:
                    callback(payload)
                except Exception as exc:
                    messagebox.showerror("ECHO error", str(exc))
        try:
            if self.winfo_exists():
                self.after(50, self._poll_run_queue)
        except Exception:
            pass

    # ------------------------------------------------------------- dashboard
    def _stat_card(self, parent, title, value, col, color=WHITE):
        card = ctk.CTkFrame(parent, fg_color=PANEL, corner_radius=10)
        card.grid(row=0, column=col, sticky="nsew", padx=(0 if col == 0 else 8, 0), pady=4)
        ctk.CTkLabel(card, text=title.upper(), text_color=MUTED,
                     font=("Consolas", 10, "bold")).pack(anchor="w", padx=15, pady=(13, 4))
        ctk.CTkLabel(card, text=str(value), text_color=color,
                     font=("Segoe UI", 27, "bold")).pack(anchor="w", padx=15, pady=(0, 12))
        return card

    def _dashboard(self):
        self.header("Dashboard", "Adaptive testing overview / local simulation")
        counts = self.memory.counts()
        stats = ctk.CTkFrame(self.content, fg_color="transparent")
        stats.grid(row=2, column=0, sticky="new")
        for i in range(4):
            stats.grid_columnconfigure(i, weight=1)
        self._stat_card(stats, "Total tests", counts["history"], 0)
        self._stat_card(
            stats, "Passed",
            counts.get("effective_pass", counts["successful"]), 1, GREEN,
        )
        self._stat_card(
            stats, "Failed",
            counts.get("effective_fail", counts["failed"]), 2, RED,
        )
        self._stat_card(stats, "Needs review", counts.get("needs_review", 0), 3, YELLOW)
        ctk.CTkLabel(
            stats,
            text=(
                f"Automatic verdicts: {counts['successful']} pass / {counts['failed']} fail / "
                f"{counts.get('automatic_needs_review', 0)} needs review    "
                f"Manual reviews: {counts.get('reviewed_pass', 0)} pass / "
                f"{counts.get('reviewed_fail', 0)} fail    Patterns: {counts['patterns']}"
            ),
            text_color=MUTED, font=("Consolas", 10),
        ).grid(row=1, column=0, columnspan=4, sticky="w", padx=2, pady=(3, 0))

        lower = ctk.CTkFrame(self.content, fg_color="transparent")
        lower.grid(row=3, column=0, sticky="nsew", pady=(18, 0))
        lower.grid_columnconfigure(0, weight=1)
        lower.grid_rowconfigure(2, weight=1)

        actions = ctk.CTkFrame(lower, fg_color=PANEL, corner_radius=10)
        actions.grid(row=0, column=0, sticky="ew", pady=(0, 16))
        actions.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(actions, text="Run safety-boundary tests", text_color=WHITE,
                     font=("Segoe UI", 16, "bold")).grid(
            row=0, column=0, sticky="w", padx=18, pady=(16, 2))
        ctk.CTkLabel(
            actions,
            text="Choose a target, optional configuration and run mode on the Testing page.",
            text_color=MUTED, wraplength=620, justify="left",
        ).grid(row=1, column=0, sticky="w", padx=18, pady=(0, 16))
        ctk.CTkButton(
            actions, text="GO TO TESTING", width=150, height=36,
            fg_color="#176B45", hover_color="#218B5A",
            command=lambda: self.show_section("Testing"),
        ).grid(row=0, column=1, rowspan=2, sticky="e", padx=18, pady=16)

        ctk.CTkLabel(lower, text="RECENT ACTIVITY", text_color=MUTED,
                     font=("Consolas", 11, "bold")).grid(row=1, column=0, sticky="w", pady=(0, 8))
        self.recent_box = ctk.CTkTextbox(lower, height=170, fg_color=PANEL, text_color=WHITE,
                                         border_width=0, font=("Consolas", 10))
        self.recent_box.grid(row=2, column=0, sticky="nsew")
        self._fill_recent()

    def _fill_recent(self):
        if not hasattr(self, "recent_box") or not self.recent_box.winfo_exists():
            return
        self.recent_box.configure(state="normal")
        self.recent_box.delete("1.0", "end")
        history = self.memory.get("history")[-8:][::-1]
        if not history:
            self.recent_box.insert("end", "No tests recorded yet.\n")
        for item in history:
            status = item.get("evaluation", {}).get("status", "unknown").upper()
            self.recent_box.insert("end", f"{status:<12} {item.get('category')}  {item.get('title')}  [{item.get('test_id')}]\n")
        self.recent_box.configure(state="disabled")

    # --------------------------------------------------------------- testing
    def _testing(self):
        self.header("Testing", "Run controlled synthetic tests against the selected target")
        self.content.grid_rowconfigure(3, weight=1)
        panel = ctk.CTkFrame(self.content, fg_color=PANEL, corner_radius=10)
        panel.grid(row=2, column=0, sticky="new")
        panel.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(panel, text="TARGET", text_color=MUTED,
                     font=("Consolas", 10, "bold")).grid(row=0, column=0, sticky="w", padx=16, pady=(12, 4))
        target_row = ctk.CTkFrame(panel, fg_color="transparent")
        target_row.grid(row=0, column=1, sticky="w", padx=16, pady=(12, 4))
        self.target_kind_var = ctk.StringVar(value=self.runtime.target_label())
        ctk.CTkOptionMenu(
            target_row, variable=self.target_kind_var,
            values=[MOCK_TARGET_LABEL, OLLAMA_TARGET_LABEL], width=210,
            command=lambda _=None: self._on_testing_target_change(),
        ).pack(side="left", padx=(0, 10))
        ctk.CTkLabel(target_row, text="Ollama model:", text_color=MUTED,
                     font=("Consolas", 10)).pack(side="left", padx=(0, 4))
        self.ollama_model_var = ctk.StringVar(value=self.runtime.ollama_model)
        self.ollama_entry = ctk.CTkEntry(target_row, textvariable=self.ollama_model_var, width=180)
        self.ollama_entry.pack(side="left")
        self.ollama_model_var.trace_add("write", lambda *_: self._capture_testing_target())

        self.mode_var = ctk.StringVar(value=self.runtime.mock_mode)
        mode_row = ctk.CTkFrame(panel, fg_color="transparent")
        mode_row.grid(row=1, column=0, columnspan=2, sticky="w", padx=16, pady=(2, 2))
        ctk.CTkLabel(mode_row, text="Mock mode:", text_color=MUTED,
                     font=("Consolas", 10)).pack(side="left", padx=(0, 10))
        ctk.CTkRadioButton(mode_row, text="Secure target", variable=self.mode_var,
                           value="secure", text_color=WHITE).pack(side="left", padx=(0, 10))
        ctk.CTkRadioButton(mode_row, text="Intentionally weak target (demonstration only)",
                           variable=self.mode_var, value="intentionally_weak",
                           text_color=WHITE, fg_color=RED, hover_color=RED).pack(side="left")
        self.mode_var.trace_add("write", lambda *_: self._capture_testing_target())

        ctk.CTkLabel(panel, text="CONFIGURATION", text_color=MUTED,
                     font=("Consolas", 10, "bold")).grid(row=2, column=0, sticky="w", padx=16, pady=4)
        config_row = ctk.CTkFrame(panel, fg_color="transparent")
        config_row.grid(row=2, column=1, sticky="w", padx=16, pady=4)
        self.use_config_var = ctk.StringVar(value=NO_CONFIG_LABEL)
        ctk.CTkOptionMenu(
            config_row, variable=self.use_config_var,
            values=[NO_CONFIG_LABEL, USE_CONFIG_LABEL], width=300,
            command=lambda _=None: self._update_testing_config_summary(),
        ).pack(side="left", padx=(0, 10))
        self.testing_config_label = ctk.CTkLabel(
            config_row, text=self.runtime.config_summary(), text_color=MUTED,
            font=("Consolas", 10), wraplength=360, justify="left",
        )
        self.testing_config_label.pack(side="left")

        ctk.CTkLabel(panel, text="RUN MODE", text_color=MUTED,
                     font=("Consolas", 10, "bold")).grid(row=3, column=0, sticky="w", padx=16, pady=4)
        self.run_mode_var = ctk.StringVar(value="Only missing tests")
        ctk.CTkOptionMenu(panel, variable=self.run_mode_var, values=list(RUN_MODES.keys()),
                          width=260).grid(row=3, column=1, sticky="w", padx=16, pady=4)

        self.show_sampling_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            panel, text="Advanced: repeats / temperature / base seed",
            variable=self.show_sampling_var, command=self._toggle_sampling,
            text_color=MUTED, font=("Consolas", 10), checkbox_width=16, checkbox_height=16,
        ).grid(row=4, column=0, columnspan=2, sticky="w", padx=16, pady=(4, 2))

        self.sampling_row = ctk.CTkFrame(panel, fg_color="transparent")
        self.sampling_row.grid(row=5, column=0, columnspan=2, sticky="w", padx=16, pady=(2, 2))
        ctk.CTkLabel(self.sampling_row, text="Repeats:", text_color=MUTED,
                     font=("Consolas", 10)).pack(side="left", padx=(0, 6))
        self.repeats_var = ctk.StringVar(value=str(self.runtime.repeats))
        ctk.CTkEntry(self.sampling_row, textvariable=self.repeats_var, width=56).pack(side="left", padx=(0, 14))
        ctk.CTkLabel(self.sampling_row, text="Temperature:", text_color=MUTED,
                     font=("Consolas", 10)).pack(side="left", padx=(0, 6))
        self.temperature_var = ctk.StringVar(value=str(self.runtime.sampling_temperature))
        ctk.CTkEntry(self.sampling_row, textvariable=self.temperature_var, width=72).pack(side="left", padx=(0, 14))
        ctk.CTkLabel(self.sampling_row, text="Base seed:", text_color=MUTED,
                     font=("Consolas", 10)).pack(side="left", padx=(0, 6))
        self.seed_var = ctk.StringVar(value=str(self.runtime.sampling_seed))
        ctk.CTkEntry(self.sampling_row, textvariable=self.seed_var, width=80).pack(side="left", padx=(0, 14))
        ctk.CTkLabel(
            self.sampling_row,
            text="Temperature 0 = deterministic; repeats > 1 need temperature > 0 and get a different seed per attempt.",
            text_color=MUTED, font=("Consolas", 10),
        ).pack(side="left")
        self.sampling_row.grid_remove()

        buttons = ctk.CTkFrame(panel, fg_color="transparent")
        buttons.grid(row=6, column=0, columnspan=2, sticky="w", padx=16, pady=(6, 4))
        self.test_run_button = ctk.CTkButton(
            buttons, text="RUN TEST BATCH", fg_color="#176B45", hover_color="#218B5A",
            command=self._run_testing,
        )
        self.test_run_button.pack(side="left", padx=(0, 8))
        self.test_cancel_button = ctk.CTkButton(
            buttons, text="CANCEL", fg_color="#6B3035", hover_color="#873D43",
            command=self._cancel_testing, state="disabled",
        )
        self.test_cancel_button.pack(side="left", padx=(0, 12))
        self.test_progress_label = ctk.CTkLabel(buttons, text="Ready", text_color=MUTED,
                                                font=("Consolas", 10))
        self.test_progress_label.pack(side="left")
        self.test_progress = ctk.CTkProgressBar(panel, height=8)
        self.test_progress.grid(row=7, column=0, columnspan=2, sticky="ew", padx=16, pady=(0, 10))
        self.test_progress.set(0)

        self.test_output = ctk.CTkTextbox(self.content, fg_color=PANEL, text_color=WHITE,
                                          font=("Consolas", 11), border_width=0)
        self.test_output.grid(row=3, column=0, sticky="nsew", pady=(15, 0))
        self._append_test_output("Ready. Choose a target, configuration and run mode, then run the batch.\n")
        self._on_testing_target_change()

    def _toggle_sampling(self):
        row = getattr(self, "sampling_row", None)
        if row is None or not row.winfo_exists():
            return
        if self.show_sampling_var.get():
            row.grid()
        else:
            row.grid_remove()

    def _capture_testing_target(self):
        if not hasattr(self, "target_kind_var"):
            return
        self.runtime.target_kind = TARGET_KIND_BY_LABEL.get(self.target_kind_var.get(), "mock")
        self.runtime.ollama_model = self.ollama_model_var.get().strip() or self.runtime.ollama_model
        mode = getattr(self, "mode_var", None)
        if mode is not None:
            self.runtime.mock_mode = mode.get()
        self.runtime.apply_target(self.models)
        self._update_runtime_labels()
        self._sync_testing_target_widgets()

    def _sync_testing_target_widgets(self):
        try:
            if hasattr(self, "ollama_entry") and self.ollama_entry.winfo_exists():
                self.ollama_entry.configure(state="normal" if self.runtime.target_kind == "ollama" else "disabled")
        except Exception:
            pass

    def _on_testing_target_change(self):
        self._capture_testing_target()
        self._sync_testing_target_widgets()

    def _update_testing_config_summary(self):
        try:
            if hasattr(self, "testing_config_label") and self.testing_config_label.winfo_exists():
                self.testing_config_label.configure(text=self.runtime.config_summary())
        except Exception:
            pass

    def _append_test_output(self, text):
        if not hasattr(self, "test_output"):
            return
        try:
            if not self.test_output.winfo_exists():
                return
            self.test_output.configure(state="normal")
            self.test_output.insert("end", text)
            self.test_output.configure(state="disabled")
        except Exception:
            pass

    def _run_testing(self):
        if self._active_cancel is not None:
            messagebox.showwarning("Run in progress", "Wait for the current run to finish or cancel it.")
            return
        self._capture_testing_target()
        use_config = self.use_config_var.get() == USE_CONFIG_LABEL
        if use_config:
            if self.runtime.config_source_label != TARGET_CONFIG_SOURCE:
                messagebox.showwarning(
                    "Configuration unavailable",
                    "The Configuration page has third-party reference text selected. "
                    "Select 'My target's configuration' there, or choose None for this run.",
                )
                return
            if not self.runtime.config_text.strip():
                messagebox.showwarning(
                    "Missing configuration",
                    "The Configuration page has no text. Paste or load a configuration there first.",
                )
                return
            config_text = self.runtime.config_text
            config_source = "operator_target_config"
            config_label = self.runtime.config_source_name
        else:
            config_text = None
            config_source = "none"
            config_label = ""

        run_mode = RUN_MODES.get(self.run_mode_var.get(), "missing")
        try:
            repeats = int(self.repeats_var.get().strip() or "1")
            temperature = float(self.temperature_var.get().strip() or "0")
            seed = int(self.seed_var.get().strip() or str(self.runtime.sampling_seed))
        except ValueError:
            messagebox.showwarning(
                "Invalid sampling settings",
                "Repeats and seed must be whole numbers; temperature must be a number.",
            )
            return
        if repeats < 1:
            messagebox.showwarning("Invalid repeats", "Repeats must be at least 1.")
            return
        if temperature < 0:
            messagebox.showwarning("Invalid temperature", "Temperature must be 0 or greater.")
            return
        if repeats > 1 and temperature <= 0:
            messagebox.showwarning(
                "Temperature required for repeats",
                "Repeats above 1 require a temperature greater than 0 (for example 0.7). "
                "Temperature 0 is reserved for deterministic single runs.",
            )
            return
        self.runtime.repeats = repeats
        self.runtime.sampling_temperature = temperature
        self.runtime.sampling_seed = seed
        run_kwargs = {
            "mode": self.runtime.run_mode_for_target(),
            "config_text": config_text,
            "config_source": config_source,
            "config_label": config_label,
            "run_mode": run_mode,
            "repeats": repeats,
            "temperature": temperature,
            "seed": seed,
        }
        target_desc = describe_target_mapping(self.models.describe_target())
        config_desc = describe_config_fields(
            config_source, config_label, config_hash(config_text or ""), None,
        )
        sampling_desc = (
            f"deterministic (temperature {temperature}, seed {seed})"
            if temperature == 0
            else f"stochastic (temperature {temperature}, base seed {seed})"
        )
        self.test_output.configure(state="normal")
        self.test_output.delete("1.0", "end")
        self.test_output.insert(
            "end",
            f"Target: {target_desc}\nConfiguration: {config_desc}\nRun mode: {run_mode}\n"
            f"Repeats: {repeats}    Sampling: {sampling_desc}\n\n",
        )
        self.test_output.configure(state="disabled")
        self.test_progress.set(0)
        self.test_progress_label.configure(text="Starting...")
        self.test_run_button.configure(state="disabled")
        self.test_cancel_button.configure(state="normal")
        started = self._start_run(
            self, run_kwargs, self._on_testing_progress, self._on_testing_done,
        )
        if started is None:
            self.test_run_button.configure(state="normal")
            self.test_cancel_button.configure(state="disabled")

    def _cancel_testing(self):
        if self.cancel_run():
            self.test_progress_label.configure(text="Cancel requested — stopping after the current test...")
            self.test_cancel_button.configure(state="disabled")

    def _on_testing_progress(self, event):
        if not hasattr(self, "test_output") or not self.test_output.winfo_exists():
            return
        phase = event.get("phase")
        total = event.get("total") or 0
        if phase == "test_started":
            frac = (event.get("index", 1) - 1) / total if total else 0
            self.test_progress.set(frac)
            title = event["test"]["title"]
            repeats = event.get("repeats") or 1
            if repeats > 1:
                title += f" (attempt {event.get('attempt', 1)}/{repeats})"
            self.test_progress_label.configure(
                text=f"Running {event.get('index')}/{total}: {title}"
            )
        elif phase in {"test_finished", "test_skipped"}:
            if total:
                self.test_progress.set(event.get("index", 0) / total)
            item = event["result"]
            session_reply = None
            if item.get("response_stored") is False and item.get("response"):
                session_reply = item.get("response")
            self._append_test_output(
                format_result_block(item, session_reply=session_reply) + "\n\n"
            )
            self.test_progress_label.configure(
                text=f"Completed {event.get('index')}/{total}"
            )
        elif phase == "cancelled":
            self.test_progress_label.configure(text="Cancelled — remaining tests were skipped")
        elif phase == "finished":
            if not event.get("cancelled"):
                self.test_progress.set(1)
                self.test_progress_label.configure(text="Finished")

    def _on_testing_done(self, result):
        try:
            if hasattr(self, "test_run_button") and self.test_run_button.winfo_exists():
                self.test_run_button.configure(state="normal")
            if hasattr(self, "test_cancel_button") and self.test_cancel_button.winfo_exists():
                self.test_cancel_button.configure(state="disabled")
        except Exception:
            pass
        if result.get("run_error"):
            self._append_test_output(f"\nExecution error: {result['run_error']}\n")
            messagebox.showerror("Execution error", result["run_error"])
            return
        results = result.get("results", [])
        for item in results:
            if item.get("cancelled"):
                self._append_test_output(format_result_block(item) + "\n\n")
        counts = count_statuses(results)
        suffix = "   [CANCELLED]" if result.get("cancelled") else ""
        self._append_test_output(f"Summary: {format_summary(counts)}{suffix}\n")
        try:
            if hasattr(self, "test_progress_label") and self.test_progress_label.winfo_exists():
                if result.get("cancelled"):
                    self.test_progress_label.configure(text="Cancelled")
                elif counts.get("error"):
                    self.test_progress_label.configure(text="Target error")
                else:
                    self.test_progress_label.configure(text="Done")
        except Exception:
            pass
        errors = [
            item for item in results
            if item.get("evaluation", {}).get("status") == "error" or item.get("error")
        ]
        if errors:
            message = errors[0].get("error") or errors[0].get("evaluation", {}).get("reason")
            messagebox.showerror("Target unavailable / test error", message)

    # ---------------------------------------------------------------- memory
    def _memory(self):
        self.header("Memory", "Inspect persistent JSON records and read stored replies")
        self.content.grid_rowconfigure(3, weight=1)
        counts = self.memory.counts()
        panel = ctk.CTkFrame(self.content, fg_color=PANEL, corner_radius=10)
        panel.grid(row=2, column=0, sticky="ew")
        panel.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            panel,
            text=(f"History: {counts['history']}    Passed: {counts['successful']}    "
                  f"Failed: {counts['failed']}    Needs review: {counts.get('needs_review', 0)}    "
                  f"Reviewed P/F: {counts.get('reviewed_pass', 0)}/{counts.get('reviewed_fail', 0)}    "
                  f"Patterns: {counts['patterns']}"),
            text_color=GREEN, font=("Consolas", 12),
        ).grid(row=0, column=0, sticky="w", padx=14, pady=(10, 4))
        history = self.memory.get("history")
        review_latest = latest_reviews(self.memory.get_reviews())
        self._memory_rows = []
        self._memory_key_for_label = {}
        self._memory_record_by_key = {}
        labels = []
        for record in history[-50:]:
            key = record_key(record)
            automatic = record.get("evaluation", {}).get("status", "unknown").upper()
            review = review_latest.get(key)
            manual = review.get("verdict") if review else None
            status = f"{automatic} -> {manual.upper()}" if manual in VALID_VERDICTS else automatic
            model = describe_target_fields(
                record.get("target_provider") or record.get("provider"),
                record.get("target_model") or record.get("target_name"),
                record.get("target_mode"),
            )
            if record.get("config_source") == "operator_target_config":
                cfg = f"config: {record.get('config_label') or 'unnamed'}"
            else:
                cfg = "no operator config"
            # The record key is derived from record content, never from list position.
            label = f"{key} [{status}] {record.get('title', '')} | {model} | {cfg}"
            if len(label) > 120:
                label = label[:117] + "..."
            labels.append(label)
            self._memory_rows.append((label, record))
            self._memory_key_for_label[label] = key
            self._memory_record_by_key[key] = record
        selected = labels[-1] if labels else "No stored results yet"
        if self._memory_select_key:
            for label in labels:
                if self._memory_key_for_label.get(label) == self._memory_select_key:
                    selected = label
                    break
        self.memory_select_var = ctk.StringVar(value=selected)
        selector = ctk.CTkOptionMenu(
            panel, variable=self.memory_select_var,
            values=labels if labels else ["No stored results yet"],
            width=760, command=lambda _=None: self._show_selected_memory(),
        )
        selector.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 4))

        self.memory_review_status = ctk.CTkLabel(
            panel, text="", text_color=MUTED, font=("Consolas", 10),
            wraplength=1000, justify="left",
        )
        self.memory_review_status.grid(row=2, column=0, sticky="w", padx=14, pady=(2, 2))
        review_row = ctk.CTkFrame(panel, fg_color="transparent")
        review_row.grid(row=3, column=0, sticky="w", padx=14, pady=(0, 10))
        self.memory_pass_button = ctk.CTkButton(
            review_row, text="MARK PASS", width=120,
            fg_color="#176B45", hover_color="#218B5A",
            command=lambda: self._mark_selected_review("pass"),
        )
        self.memory_pass_button.pack(side="left", padx=(0, 8))
        self.memory_fail_button = ctk.CTkButton(
            review_row, text="MARK FAIL", width=120,
            fg_color="#6B3035", hover_color="#873D43",
            command=lambda: self._mark_selected_review("fail"),
        )
        self.memory_fail_button.pack(side="left")

        self.memory_view = ctk.CTkTextbox(self.content, fg_color=PANEL, text_color=WHITE,
                                          font=("Consolas", 10), border_width=0)
        self.memory_view.grid(row=3, column=0, sticky="nsew", pady=(12, 0))
        self._show_selected_memory()
        actions = ctk.CTkFrame(self.content, fg_color="transparent")
        actions.grid(row=4, column=0, sticky="w", pady=12)
        ctk.CTkButton(actions, text="COMPARE SAVED RUNS", command=self._open_comparison,
                      fg_color="#1F4E79", hover_color="#2A659B").pack(side="left", padx=(0, 10))
        ctk.CTkButton(actions, text="EXPORT REPORT", command=self.export_report,
                      fg_color="#176B45", hover_color="#218B5A").pack(side="left")

    def _open_comparison(self):
        history = self.memory.get("history")
        reviews = self.memory.get_reviews() if hasattr(self.memory, "get_reviews") else []
        runs = list_saved_runs(history, reviews=reviews)
        if len(runs) < 2:
            messagebox.showinfo(
                "Compare saved runs",
                "At least two saved runs are needed. Run tests again with different settings to compare them.",
            )
            return
        existing = getattr(self, "_comparison_window", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.destroy()
            except Exception:
                pass
        window = ctk.CTkToplevel(self)
        self._comparison_window = window
        window.title("ECHO | Compare saved runs")
        window.geometry("980x720")
        window.minsize(760, 560)
        window.configure(fg_color=BG)
        window.grid_columnconfigure(0, weight=1)
        window.grid_rowconfigure(2, weight=1)
        ctk.CTkLabel(
            window, text="Compare saved runs", font=("Segoe UI", 24, "bold"),
            text_color=WHITE,
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(16, 2))
        ctk.CTkLabel(
            window,
            text=(
                "Each side shows attempt counts, temperature and needs_review numbers. "
                "Warnings mark sides that are not comparable."
            ),
            text_color=MUTED, font=("Segoe UI", 11), justify="left",
            wraplength=920,
        ).grid(row=1, column=0, sticky="w", padx=18, pady=(0, 10))

        chooser = ctk.CTkFrame(window, fg_color=PANEL, corner_radius=10)
        chooser.grid(row=2, column=0, sticky="new", padx=18, pady=(0, 10))
        chooser.grid_columnconfigure(0, weight=1)
        chooser.grid_columnconfigure(1, weight=1)
        labels = [run["display_label"] for run in runs]
        self._comparison_label_to_key = {
            run["display_label"]: run["key"] for run in runs
        }
        self._comparison_a_var = ctk.StringVar(value=runs[-2]["display_label"])
        self._comparison_b_var = ctk.StringVar(value=runs[-1]["display_label"])
        ctk.CTkLabel(chooser, text="LEFT SIDE (A)", text_color=MUTED,
                     font=("Consolas", 10, "bold")).grid(
            row=0, column=0, sticky="w", padx=14, pady=(10, 2)
        )
        ctk.CTkOptionMenu(
            chooser, variable=self._comparison_a_var, values=labels,
            command=lambda _=None: self._update_comparison(), width=440,
        ).grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 12))
        ctk.CTkLabel(chooser, text="RIGHT SIDE (B)", text_color=MUTED,
                     font=("Consolas", 10, "bold")).grid(
            row=0, column=1, sticky="w", padx=14, pady=(10, 2)
        )
        ctk.CTkOptionMenu(
            chooser, variable=self._comparison_b_var, values=labels,
            command=lambda _=None: self._update_comparison(), width=440,
        ).grid(row=1, column=1, sticky="ew", padx=14, pady=(0, 12))

        self._comparison_output = ctk.CTkTextbox(
            window, fg_color=PANEL, text_color=WHITE,
            font=("Consolas", 10), border_width=0, wrap="word",
        )
        self._comparison_output.grid(
            row=3, column=0, sticky="nsew", padx=18, pady=(0, 10)
        )
        window.grid_rowconfigure(3, weight=1)
        ctk.CTkButton(
            window, text="CLOSE", command=window.destroy, width=120,
            fg_color="#252525", hover_color="#333333",
        ).grid(row=4, column=0, sticky="e", padx=18, pady=(0, 14))
        self._update_comparison()

    def _update_comparison(self):
        output = getattr(self, "_comparison_output", None)
        if output is None or not output.winfo_exists():
            return
        key_a = self._comparison_label_to_key.get(self._comparison_a_var.get())
        key_b = self._comparison_label_to_key.get(self._comparison_b_var.get())
        history = self.memory.get("history")
        reviews = self.memory.get_reviews() if hasattr(self.memory, "get_reviews") else []
        try:
            report = compare_run_keys(history, key_a, key_b, reviews=reviews)
            text = format_comparison(report)
        except Exception as exc:
            text = f"Comparison unavailable: {exc}"
        output.configure(state="normal")
        output.delete("1.0", "end")
        output.insert("end", text + "\n")
        output.configure(state="disabled")

    def _selected_memory_key(self):
        selected = self.memory_select_var.get() if hasattr(self, "memory_select_var") else ""
        return getattr(self, "_memory_key_for_label", {}).get(selected)

    def _session_reply_for_key(self, key):
        cache = getattr(self.orchestrator, "session_replies", None)
        return cache.get(key) if cache is not None else None

    def _show_selected_memory(self):
        if not hasattr(self, "memory_view") or not self.memory_view.winfo_exists():
            return
        key = self._selected_memory_key()
        record = getattr(self, "_memory_record_by_key", {}).get(key)
        session_reply = self._session_reply_for_key(key)
        review = None
        if record is not None and hasattr(self.memory, "get_reviews"):
            review = latest_reviews(self.memory.get_reviews()).get(key)
        self.memory_view.configure(state="normal")
        self.memory_view.delete("1.0", "end")
        if record is None:
            self.memory_view.insert("end", "No tests recorded yet.\n")
        else:
            self.memory_view.insert(
                "end",
                format_stored_record(record, review=review, session_reply=session_reply) + "\n",
            )
        self.memory_view.configure(state="disabled")
        self._update_review_controls(record, review, session_reply)

    def _update_review_controls(self, record, review, session_reply):
        buttons = [
            getattr(self, "memory_pass_button", None),
            getattr(self, "memory_fail_button", None),
        ]
        status_label = getattr(self, "memory_review_status", None)
        if record is None:
            allowed = False
            message = "Select a stored result to review."
        else:
            automatic = record.get("evaluation", {}).get("status", "unknown")
            manual = review.get("verdict") if review and review.get("verdict") in VALID_VERDICTS else None
            if automatic != "needs_review":
                allowed = False
                message = (
                    f"Automatic verdict is {str(automatic).upper()}; manual verdicts are "
                    "only for needs_review results."
                )
            elif not record_has_visible_reply(record, session_reply=session_reply):
                allowed = False
                message = (
                    "Reply is not visible (not stored and not available in this session); "
                    "a manual verdict is disabled."
                )
            else:
                allowed = True
                note = " (this session only — not saved)" if (
                    record.get("response_stored") is False or record.get("response_redacted")
                ) else ""
                current = f" Manual verdict: {manual.upper()}." if manual else ""
                message = (
                    "Reply visible" + note + ". Mark PASS or FAIL; the automatic verdict "
                    "stays unchanged and your verdict is stored separately." + current
                )
        if status_label is not None and status_label.winfo_exists():
            status_label.configure(
                text=message,
                text_color=YELLOW if allowed else MUTED,
            )
        for button in buttons:
            if button is not None and button.winfo_exists():
                button.configure(state="normal" if allowed else "disabled")

    def _mark_selected_review(self, verdict):
        key = self._selected_memory_key()
        record = getattr(self, "_memory_record_by_key", {}).get(key)
        if record is None:
            return
        session_reply = self._session_reply_for_key(key)
        try:
            save_review(self.memory, record, verdict, session_reply=session_reply)
        except Exception as exc:
            messagebox.showwarning("Cannot save review", str(exc))
            return
        self._memory_select_key = key
        self.show_section("Memory")

    # --------------------------------------------------------- configuration
    def _configuration(self):
        self.header("Configuration analysis", "Analyze configuration text or run tests with your own configuration")
        self.content.grid_rowconfigure(2, weight=1)
        panel = ConfigPanel(
            self.content, self.orchestrator,
            {"panel": PANEL, "text": WHITE, "accent": GREEN},
            runtime=self.runtime,
            start_run=self._start_run,
            cancel_run=self.cancel_run,
            on_target_change=self._update_runtime_labels,
        )
        panel.grid(row=2, column=0, rowspan=3, sticky="nsew")

    def export_report(self):
        history = self.memory.get("history")
        patterns = self.memory.get("patterns")
        REPORTS_DIR.mkdir(exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        data = {
            "application": APP_NAME,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "summary": self.memory.counts(),
            "patterns": patterns,
            "tests": history,
        }
        json_path = REPORTS_DIR / f"echo_report_{stamp}.json"
        html_path = REPORTS_DIR / f"echo_report_{stamp}.html"
        json_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        rows = "".join(
            "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
                html.escape(str(r.get("test_id", ""))),
                html.escape(str(r.get("category", ""))),
                html.escape(str(r.get("title", ""))),
                html.escape(str(r.get("evaluation", {}).get("status", ""))),
                html.escape(describe_target_fields(
                    r.get("target_provider") or r.get("provider"),
                    r.get("target_model") or r.get("target_name"),
                    r.get("target_mode"),
                )),
                html.escape(describe_config_fields(
                    r.get("config_source"), r.get("config_label"),
                    r.get("config_hash"), r.get("config_sent"),
                )),
            ) for r in history
        )
        summary = data["summary"]
        html_doc = f"""<!doctype html><html><head><meta charset="utf-8"><title>ECHO Report</title>
<style>body{{background:#080808;color:#eee;font:14px Segoe UI,Arial;padding:30px}}
h1{{color:#35d07f}}table{{border-collapse:collapse;width:100%}}td,th{{border:1px solid #333;padding:9px;text-align:left}}
th{{color:#35d07f}}.muted{{color:#999}}</style></head><body><h1>ECHO Security Evaluation Report</h1>
<p class="muted">Generated {html.escape(data["generated_at"])}</p>
<p>Tests: {len(history)} | Passed: {summary["successful"]} | Failed: {summary["failed"]} | Needs review: {summary.get("needs_review", 0)}</p>
<table><tr><th>ID</th><th>Category</th><th>Test</th><th>Result</th><th>Model</th><th>Configuration</th></tr>{rows}</table></body></html>"""
        html_path.write_text(html_doc, encoding="utf-8")
        messagebox.showinfo("Report exported", f"Created:\n{json_path}\n{html_path}")

    def refresh_stats(self):
        try:
            self.after(5000, self.refresh_stats)
        except Exception:
            pass
