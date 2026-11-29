"""DXSpider Filters desktop application. Run with python dxspider.py."""
import json
import queue
import re
import sys
import threading
import tkinter as tk
from http.client import HTTPException
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter.scrolledtext import ScrolledText

from capture import capture_configuration
from library import NAME, defaults, expand, export_scripts, fetch_scripts, read_scripts, save, settings_file
from macro_completion import MacroCompletion
from node_address import format_address, validate_address
from session import apply_commands


class App:
    def __init__(self, root, config, path):
        self.root, self.config, self.path = root, config, path
        self.current = None
        self.original = ""
        self.running = False
        self.events = queue.Queue()
        root.title("DXSpider Filters")
        root.geometry("840x650")
        root.minsize(620, 500)
        frame = ttk.Frame(root, padding=16)
        frame.pack(fill="both", expand=True)
        header = ttk.Frame(frame)
        header.pack(fill="x", pady=(0, 12))
        self.destination = ttk.Label(header)
        self.destination.pack(side="left")
        self.show_destination()
        ttk.Button(header, text="Settings", command=self.settings).pack(side="right")
        bar = ttk.Frame(frame)
        bar.pack(fill="x")
        ttk.Label(bar, text="Script").pack(side="left", padx=(0, 6))
        self.choice = ttk.Combobox(bar, state="readonly", width=22)
        self.choice.pack(side="left")
        self.choice.bind("<<ComboboxSelected>>", lambda _: self.select(self.choice.get()))
        for label, action in [("New", lambda: self.select(None)), ("Save", self.save_script),
                              ("Save as…", lambda: self.save_script(True))]:
            ttk.Button(bar, text=label, command=action).pack(side="left", padx=(5, 0))
        self.delete_button = ttk.Button(bar, text="Delete…", command=self.delete_script)
        self.delete_button.pack(side="left", padx=(5, 0))
        self.editor = ScrolledText(frame, wrap="none", height=12, undo=True)
        self.editor.pack(fill="both", expand=True, pady=8)
        self.completion = MacroCompletion(self.editor, lambda: ["OPERATOR", *self.config["macros"]])
        actions = ttk.Frame(frame)
        actions.pack(fill="x")
        ttk.Button(actions, text="Preview", command=self.preview).pack(side="left", padx=(0, 6))
        self.apply_button = ttk.Button(actions, text="Apply", command=self.apply)
        self.apply_button.pack(side="left")
        right_actions = ttk.Frame(actions)
        right_actions.pack(side="right")
        ttk.Button(right_actions, text="Copy expanded commands", command=self.copy).pack(side="left", padx=(0, 6))
        self.capture_button = ttk.Button(right_actions, text="Capture from node",
                                         command=lambda: self.start_session(capture=True))
        self.capture_button.pack(side="left")
        self.status = ttk.Label(frame, text="Offline")
        self.status.pack(anchor="w", pady=(12, 4))
        self.output = ScrolledText(frame, height=8, wrap="word", state="disabled")
        self.output.pack(fill="both", expand=True)
        self.select(next(iter(config["scripts"]), None))
        root.protocol("WM_DELETE_WINDOW", self.close)

    def show_destination(self):
        c = self.config
        self.destination.config(text=f"{c['call'] or 'Set callsign'}  @  {format_address(c['host'], c['port'])}")

    def content(self):
        return self.editor.get("1.0", "end-1c")

    def can_discard(self):
        return self.content() == self.original or messagebox.askyesno(
            "Unsaved script", "Discard the edits to this script?", parent=self.root)

    def select(self, name):
        if not self.can_discard():
            self.choice.set(self.current or "")
            return
        self.load_script(name)

    def load_script(self, name, draft=None):
        self.completion.hide()
        self.current = name
        self.original = self.config["scripts"].get(name, "")
        self.editor.delete("1.0", "end")
        self.editor.insert("1.0", self.original if draft is None else draft)
        self.editor.edit_reset()
        self.choice.configure(values=sorted(self.config["scripts"], key=str.casefold))
        self.choice.set(name or "")
        self.delete_button.state(["disabled" if name is None else "!disabled"])

    def delete_script(self):
        name = self.current
        if name is None:
            return
        question = f"Delete “{name}” from your local script library?"
        if self.content() != self.original:
            question += "\nThis also discards your unsaved edits to this script."
        if messagebox.askyesno("Delete script", question, default="no", parent=self.root):
            remaining = self.config["scripts"].copy()
            del remaining[name]
            if self.persist(scripts=remaining):
                self.load_script(next(iter(remaining), None))

    def persist(self, **changes):
        updated = {**self.config, **changes}
        try:
            save(updated, self.path)
        except OSError as exc:
            messagebox.showerror("Could not save settings", str(exc))
            return False
        self.config = updated
        return True

    def save_script(self, as_new=False):
        name = self.current
        if as_new or not name:
            name = simpledialog.askstring("Save script", "Script name", parent=self.root)
            if not name or not name.strip():
                return
            name = name.strip()
            if name in self.config["scripts"] and not messagebox.askyesno(
                    "Replace script", f"Replace {name} in the library?"):
                return
        body = self.content()
        if self.persist(scripts={**self.config["scripts"], name: body}):
            self.original = body
            self.select(name)

    def commands(self):
        try:
            return expand(self.content(), self.config)
        except ValueError as exc:
            messagebox.showerror("Script needs attention", str(exc))

    def log(self, text, clear=False):
        self.output.configure(state="normal")
        if clear:
            self.output.delete("1.0", "end")
        self.output.insert("end", text + "\n")
        self.output.see("end")
        self.output.configure(state="disabled")

    def preview(self):
        if self.running:
            return
        commands = self.commands()
        if commands:
            self.status.configure(text="Expanded commands")
            self.log("\n".join(commands), clear=True)

    def copy(self):
        commands = self.commands()
        if commands:
            self.root.clipboard_clear()
            self.root.clipboard_append("\n".join(commands))
            if not self.running:
                self.status.configure(text="Expanded commands copied")

    def apply(self):
        self.start_session(capture=False)

    def start_session(self, capture):
        if self.running:
            return
        if not self.config["call"]:
            messagebox.showinfo("Callsign required", "Enter your login callsign in Settings.")
            self.settings()
            return
        if not capture:
            commands = self.commands()
            if not commands:
                return
        c = self.config
        self.running = True
        self.apply_button.state(["disabled"])
        self.capture_button.state(["disabled"])
        self.status.configure(text="Reading configuration…" if capture else "Applying script…")
        self.log(f"{c['call']} @ {format_address(c['host'], c['port'])}", clear=True)

        def work():
            def report(msg):
                self.events.put(("log", msg))

            try:
                if capture:
                    script = capture_configuration(c["host"], c["port"], c["call"], report)
                    self.events.put(("captured", script))
                    return
                result = apply_commands(c["host"], c["port"], c["call"], commands, report)
            except Exception as exc:
                result = f"Stopped · {exc}"
            self.events.put(("done", result))

        threading.Thread(target=work, daemon=True).start()
        self.root.after(40, self.poll)

    def poll(self):
        while True:
            try:
                kind, value = self.events.get_nowait()
            except queue.Empty:
                self.root.after(40, self.poll)
                return
            if kind in ("done", "captured"):
                self.running = False
                self.apply_button.state(["!disabled"])
                self.capture_button.state(["!disabled"])
                if kind == "captured":
                    if self.can_discard():
                        self.load_script(None, draft=value)
                        value = "Captured configuration · disconnected"
                    else:
                        self.log("Captured script\n" + value)
                        value = "Capture in transcript · disconnected"
                self.status.configure(text=value)
                return
            self.log(value)

    def close(self):
        if self.running and not messagebox.askyesno("Session in progress", "Exit during this session?"):
            return
        if self.can_discard():
            self.root.destroy()

    def settings(self):
        Settings(self)


class Settings:
    def __init__(self, app):
        self.app = app
        self.window = tk.Toplevel(app.root)
        self.window.title("Settings")
        self.window.transient(app.root)
        self.window.grab_set()
        panel = ttk.Frame(self.window, padding=16)
        panel.pack(fill="both", expand=True)
        self.fields = {}
        address = format_address(app.config["host"], app.config["port"])
        for row, (key, label, value) in enumerate([("address", "Node address", address),
                                                   ("call", "Login callsign", app.config["call"])]):
            ttk.Label(panel, text=label).grid(row=row, column=0, sticky="w")
            entry = ttk.Entry(panel, width=35)
            entry.grid(row=row, column=1, sticky="ew", pady=2)
            entry.insert(0, value)
            self.fields[key] = entry
        ttk.Label(panel, text="Use host:port or [IPv6]:port. The default port is 23.").grid(
            row=2, columnspan=2, sticky="w")
        ttk.Label(panel, text="Macros  ·  $OPERATOR defaults to the login callsign").grid(
            row=3, columnspan=2, sticky="w", pady=(12, 4))
        self.macros = dict(app.config["macros"])
        self.table = ttk.Treeview(panel, columns=("name", "value"), show="headings", height=6)
        for col, width in [("name", 125), ("value", 270)]:
            self.table.heading(col, text=col.title())
            self.table.column(col, width=width)
        self.table.grid(row=4, columnspan=2, sticky="nsew")
        self.table.bind("<Double-1>", lambda _: self.edit(False))
        self.refresh()
        actions = ttk.Frame(panel)
        actions.grid(row=5, columnspan=2, sticky="ew", pady=(8, 0))
        for label, action in [("Add", lambda: self.edit(True)), ("Edit", lambda: self.edit(False)),
                              ("Remove", self.remove)]:
            ttk.Button(actions, text=label, command=action).pack(side="left")
        self.save_button = ttk.Button(actions, text="Save settings", command=self.commit)
        self.save_button.pack(side="right")
        library = ttk.LabelFrame(panel, text="Script library", padding=8)
        library.grid(row=6, columnspan=2, sticky="ew", pady=(16, 0))
        ttk.Label(library, text="Share saved scripts. Macro values and node settings are not included.").pack(anchor="w")
        sharing = ttk.Frame(library)
        sharing.pack(fill="x", pady=(8, 0))
        export_button = ttk.Button(sharing, text="Export scripts…", command=self.export_scripts)
        file_button = ttk.Button(sharing, text="Import from file…", command=self.import_scripts)
        self.url_button = ttk.Button(sharing, text="Import from URL…", command=self.import_scripts_from_url)
        self.share_buttons = (export_button, file_button, self.url_button)
        export_button.pack(side="left")
        for button in (file_button, self.url_button):
            button.pack(side="left", padx=(8, 0))
        panel.columnconfigure(1, weight=1)
        panel.rowconfigure(4, weight=1)

    def export_scripts(self):
        scripts = self.app.config["scripts"]
        if not scripts:
            messagebox.showinfo("Export scripts", "There are no saved scripts to export.", parent=self.window)
            return
        ScriptExport(self, scripts)

    def import_scripts(self):
        filename = filedialog.askopenfilename(
            parent=self.window, title="Import scripts",
            filetypes=[("DXSpider scripts", "*.json"), ("All files", "*")])
        if not filename:
            return
        try:
            scripts = read_scripts(Path(filename))
        except (OSError, ValueError, RecursionError) as exc:
            messagebox.showerror("Could not import scripts", str(exc), parent=self.window)
            return
        self.choose_import(scripts)

    def import_scripts_from_url(self):
        url = simpledialog.askstring("Import from URL", "URL of a DXSpider scripts export file",
                                     parent=self.window)
        if not url or not url.strip():
            return
        for button in self.share_buttons:
            button.state(["disabled"])
        self.url_button.configure(text="Downloading…")
        result = queue.Queue()

        def download():
            try:
                result.put(fetch_scripts(url.strip()))
            except (OSError, ValueError, HTTPException, RecursionError) as exc:
                result.put(exc)

        def finish():
            if not self.window.winfo_exists():
                return
            try:
                scripts = result.get_nowait()
            except queue.Empty:
                self.app.root.after(50, finish)
                return
            for button in self.share_buttons:
                button.state(["!disabled"])
            self.url_button.configure(text="Import from URL…")
            if isinstance(scripts, Exception):
                messagebox.showerror("Could not import scripts", str(scripts), parent=self.window)
                return
            self.choose_import(scripts)

        threading.Thread(target=download, daemon=True).start()
        self.app.root.after(50, finish)

    def choose_import(self, scripts):
        if not scripts:
            messagebox.showinfo("Import scripts", "This export contains no scripts.", parent=self.window)
            return
        ScriptImport(self, scripts)

    def refresh(self):
        self.table.delete(*self.table.get_children())
        for name, value in self.macros.items():
            self.table.insert("", "end", iid=name, values=(name, value))

    def remove(self):
        for name in self.table.selection():
            del self.macros[name]
        self.refresh()

    def edit(self, add):
        if add:
            name = simpledialog.askstring("New macro", "Macro name (without $)", parent=self.window)
            if name is None:
                return
            name = name.strip()
            if not NAME.fullmatch(name) or name in self.macros:
                messagebox.showerror("Macro name", "Use a unique name with letters, digits, or underscores, starting with a letter or underscore.", parent=self.window)
                return
        else:
            selected = self.table.selection()
            if not selected:
                return
            name = selected[0]
        value = simpledialog.askstring("Macro value", f"Literal text for ${name}",
                                       initialvalue=self.macros.get(name, ""), parent=self.window)
        if value is not None and value.strip():
            self.macros[name] = value.strip()
            self.refresh()

    def commit(self):
        call = self.fields["call"].get().strip()
        if not re.fullmatch(r"[A-Za-z0-9/\-]+", call):
            messagebox.showerror("Node settings", "Enter your login callsign.", parent=self.window)
            return
        address = self.fields["address"].get()
        for field in (*self.fields.values(), self.save_button):
            field.state(["disabled"])
        self.save_button.configure(text="Checking address…")
        result = queue.Queue()

        def check():
            try:
                result.put(validate_address(address))
            except ValueError as exc:
                result.put(exc)

        def finish():
            try:
                endpoint = result.get_nowait()
            except queue.Empty:
                self.window.after(50, finish)
                return
            for field in (*self.fields.values(), self.save_button):
                field.state(["!disabled"])
            self.save_button.configure(text="Save settings")
            if isinstance(endpoint, ValueError):
                messagebox.showerror("Node settings", str(endpoint), parent=self.window)
                return
            host, port = endpoint
            if self.app.persist(host=host, port=port, call=call.upper(), macros=self.macros):
                self.app.show_destination()
                self.window.destroy()

        threading.Thread(target=check, daemon=True).start()
        self.window.after(50, finish)


class ScriptSelection:
    def __init__(self, settings, scripts, action, overwrites=()):
        self.settings, self.scripts = settings, scripts
        self.action = action
        self.window = tk.Toplevel(settings.window)
        self.window.title(f"Select scripts to {action.lower()}")
        self.window.transient(settings.window)
        self.window.geometry("520x440")
        self.window.minsize(400, 300)
        self.window.grab_set()
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Escape>", lambda _: self.close())
        panel = ttk.Frame(self.window, padding=16)
        panel.pack(fill="both", expand=True)
        if overwrites:
            ttk.Label(panel, text="* — overwrites an existing script with the same name.").pack(anchor="w")
        controls = ttk.Frame(panel)
        controls.pack(fill="x", pady=8)
        ttk.Button(controls, text="Select all", command=lambda: self.select_all(True)).pack(side="left")
        ttk.Button(controls, text="Deselect all", command=lambda: self.select_all(False)).pack(side="left", padx=8)
        listing = ttk.Frame(panel)
        listing.pack(fill="both", expand=True)
        canvas = tk.Canvas(listing, highlightthickness=0)
        scroll = ttk.Scrollbar(listing, orient="vertical", command=canvas.yview)
        horizontal = ttk.Scrollbar(listing, orient="horizontal", command=canvas.xview)
        canvas.configure(yscrollcommand=scroll.set, xscrollcommand=horizontal.set)
        scroll.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        canvas.grid(row=0, column=0, sticky="nsew")
        listing.rowconfigure(0, weight=1)
        listing.columnconfigure(0, weight=1)
        rows = ttk.Frame(canvas)
        item = canvas.create_window((0, 0), window=rows, anchor="nw")
        rows.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(
            item, width=max(event.width, rows.winfo_reqwidth())))
        self.window.bind("<MouseWheel>", lambda event: canvas.yview_scroll(
            -1 if event.delta > 0 else 1, "units"))
        self.window.bind("<Button-4>", lambda _: canvas.yview_scroll(-1, "units"))
        self.window.bind("<Button-5>", lambda _: canvas.yview_scroll(1, "units"))
        self.selected = {}
        for name in sorted(scripts, key=str.casefold):
            variable = tk.BooleanVar(self.window, value=True)
            self.selected[name] = variable
            label = name + " *" if name in overwrites else name
            button = ttk.Checkbutton(rows, text=label, variable=variable, command=self.update_count)
            button.pack(anchor="w", fill="x", pady=2)
            button.bind("<FocusIn>", lambda _, widget=button: canvas.yview_moveto(
                widget.winfo_y() / max(1, rows.winfo_height())))
        actions = ttk.Frame(panel)
        actions.pack(fill="x", pady=(12, 0))
        ttk.Button(actions, text="Cancel", command=self.close).pack(side="right")
        self.action_button = ttk.Button(actions, command=self.commit)
        self.action_button.pack(side="right", padx=8)
        self.update_count()

    def select_all(self, value):
        for variable in self.selected.values():
            variable.set(value)
        self.update_count()

    def update_count(self):
        count = sum(variable.get() for variable in self.selected.values())
        self.action_button.configure(text=f"{self.action} {count} script{'s' if count != 1 else ''}")
        self.action_button.state(["!disabled" if count else "disabled"])

    def close(self):
        self.window.destroy()
        self.settings.window.grab_set()

    def selected_scripts(self):
        return {name: body for name, body in self.scripts.items() if self.selected[name].get()}


class ScriptExport(ScriptSelection):
    def __init__(self, settings, scripts):
        super().__init__(settings, scripts, "Export")

    def commit(self):
        selected = self.selected_scripts()
        if not selected:
            return
        filename = filedialog.asksaveasfilename(
            parent=self.window, title="Export selected scripts", defaultextension=".json",
            initialfile="dxspider-scripts.json", filetypes=[("DXSpider scripts", "*.json"), ("All files", "*")])
        if not filename:
            return
        try:
            export_scripts(selected, Path(filename))
        except OSError as exc:
            messagebox.showerror("Could not export scripts", str(exc), parent=self.window)
            return
        self.close()
        count = len(selected)
        messagebox.showinfo("Scripts exported", f"Exported {count} script{'s' if count != 1 else ''}.",
                            parent=self.settings.window)


class ScriptImport(ScriptSelection):
    def __init__(self, settings, scripts):
        super().__init__(settings, scripts, "Import", scripts.keys() & settings.app.config["scripts"].keys())

    def commit(self):
        selected = self.selected_scripts()
        if not selected:
            return
        app = self.settings.app
        draft = app.content() if app.content() != app.original else None
        if app.persist(scripts={**app.config["scripts"], **selected}):
            app.load_script(app.current, draft=draft)
            self.close()
            count = len(selected)
            messagebox.showinfo("Scripts imported", f"Imported {count} script{'s' if count != 1 else ''}.",
                                parent=self.settings.window)


def main():
    root = tk.Tk()
    path = settings_file()
    if sys.argv[1:] == ["--smoke-test"]:
        root.withdraw()
        app = App(root, defaults(), path)
        root.update_idletasks()
        if not app.content().startswith("clear/spots all"):
            raise RuntimeError("The packaged editor did not load its starter script.")
        root.destroy()
        return
    try:
        config = json.loads(path.read_text(encoding="utf-8")) if path.exists() else defaults()
        App(root, config, path)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        messagebox.showerror("Could not open DXSpider Filters", str(exc), parent=root)
        root.destroy()
        return
    root.mainloop()


if __name__ == "__main__":
    main()
