"""tejl-sign desktop app: pick PDFs, set where and how to sign, sign with the eOI card.

Works without any AI. The "AI connections" tab registers the same signer as an MCP server
with Claude Code, Claude Desktop and Codex.
"""
from __future__ import annotations

import base64
import queue
import shlex
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import connect, core, editing
from .core import SignError, SignOptions
from .settings import load_settings, save_settings, settings_path

PAD = 6


class App:
    def __init__(self, root: tk.Tk, files: list[str]):
        self.root = root
        root.title("Tejl Sign")
        base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
        icon = base / "assets" / "icon.png"
        if icon.exists():
            try:
                self._icon = tk.PhotoImage(file=str(icon)).subsample(4, 4)
                root.iconphoto(True, self._icon)
            except tk.TclError:
                pass
        root.geometry("1320x860")
        root.minsize(1100, 700)

        self.files: list[Path] = []
        self.events: queue.Queue = queue.Queue()
        self.signer_cn: str | None = None
        self.busy = False
        self.preview_page = 0
        self.preview_scale = 1.0
        self.preview_img = None
        self.box_page: int | None = None
        self._preview_job = None
        self._drag = None
        self.edit_mode = tk.BooleanVar(value=False)
        self.spans: list = []
        self.undo: dict[Path, list[bytes]] = {}

        self.v: dict[str, tk.Variable] = {}
        nb = ttk.Notebook(root)
        nb.pack(fill="both", expand=True, padx=PAD, pady=PAD)
        sign_tab = ttk.Frame(nb)
        ai_tab = ttk.Frame(nb)
        nb.add(sign_tab, text="Sign")
        nb.add(ai_tab, text="AI connections")
        self._build_sign_tab(sign_tab)
        self._build_ai_tab(ai_tab)

        self._load_form(load_settings())
        for var in self.v.values():
            var.trace_add("write", lambda *_: self._schedule_preview())
        self._add_files([Path(f) for f in files])
        self.root.after(100, self._pump)
        self._check_card()

    # ---------- layout ----------

    def _build_sign_tab(self, tab):
        tab.columnconfigure(1, weight=1)
        tab.rowconfigure(0, weight=1)

        # left: documents
        left = ttk.Frame(tab)
        left.grid(row=0, column=0, sticky="ns", padx=(0, PAD))
        docs = ttk.LabelFrame(left, text="Documents")
        docs.pack(fill="both", expand=True)
        self.listbox = tk.Listbox(docs, width=34, height=18, selectmode="extended", activestyle="none", exportselection=False)
        self.listbox.pack(fill="both", expand=True, padx=PAD, pady=PAD)
        self.listbox.bind("<<ListboxSelect>>", lambda _: self._on_select())
        self.listbox.bind("<Double-Button-1>", lambda _: self._open_current())
        row = ttk.Frame(docs)
        row.pack(fill="x", padx=PAD, pady=(0, PAD))
        ttk.Button(row, text="Add PDFs…", command=self._choose_files).pack(side="left")
        ttk.Button(row, text="Remove", command=self._remove_selected).pack(side="left", padx=4)
        ttk.Button(row, text="Clear", command=self._clear_files).pack(side="left")

        out = ttk.LabelFrame(left, text="Output folder")
        out.pack(fill="x", pady=(PAD, 0))
        self.v["out_dir"] = tk.StringVar()
        ttk.Entry(out, textvariable=self.v["out_dir"]).pack(fill="x", padx=PAD, pady=(PAD, 2))
        row = ttk.Frame(out)
        row.pack(fill="x", padx=PAD, pady=(0, PAD))
        ttk.Button(row, text="Choose…", command=self._choose_out).pack(side="left")
        ttk.Button(row, text="Open", command=self._open_out).pack(side="left", padx=4)
        ttk.Label(out, text="Empty = a 'signed' folder next to each PDF.\nSources are never overwritten.",
                  foreground="gray").pack(anchor="w", padx=PAD, pady=(0, PAD))

        # center: preview
        mid = ttk.LabelFrame(tab, text="Preview  (click where the seal's top-left corner goes · ✎ Edit text: click any text to change it)")
        mid.grid(row=0, column=1, sticky="nsew")
        mid.rowconfigure(1, weight=1)
        mid.columnconfigure(0, weight=1)
        nav = ttk.Frame(mid)
        nav.grid(row=0, column=0, sticky="ew", padx=PAD, pady=PAD)
        ttk.Button(nav, text="◀", width=3, command=lambda: self._turn(-1)).pack(side="left")
        self.page_label = ttk.Label(nav, text="no document", width=16, anchor="center")
        self.page_label.pack(side="left")
        ttk.Button(nav, text="▶", width=3, command=lambda: self._turn(1)).pack(side="left")
        ttk.Checkbutton(nav, text="✎ Edit text", variable=self.edit_mode, command=self._toggle_edit).pack(side="left", padx=(PAD, 0))
        self.undo_btn = ttk.Button(nav, text="Undo edit", command=self._undo_edit, state="disabled")
        self.undo_btn.pack(side="left", padx=4)
        self.place_label = ttk.Label(nav, text="", foreground="gray")
        self.place_label.pack(side="left", padx=PAD)
        self.sig_label = ttk.Label(nav, text="", foreground="gray")
        self.sig_label.pack(side="right", padx=PAD)
        self.canvas = tk.Canvas(mid, background="#e9e7f0", highlightthickness=0)
        self.canvas.grid(row=1, column=0, sticky="nsew", padx=PAD, pady=(0, PAD))
        self.canvas.bind("<Configure>", lambda _: self._schedule_preview())
        self.canvas.bind("<ButtonPress-1>", self._drag_start)
        self.canvas.bind("<B1-Motion>", self._drag_move)
        self.canvas.bind("<ButtonRelease-1>", self._drag_end)

        # right: settings
        right = ttk.Frame(tab)
        right.grid(row=0, column=2, sticky="ns", padx=(PAD, 0))
        self._build_settings(right)

        # bottom: actions + log
        bottom = ttk.Frame(tab)
        bottom.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(PAD, 0))
        self.sign_btn = ttk.Button(bottom, text="Sign selected PDFs", command=self._sign)
        self.sign_btn.grid(row=0, column=0, sticky="nw")
        ttk.Button(bottom, text="Verify selected", command=self._verify).grid(row=0, column=1, sticky="nw", padx=PAD)
        self.unlock_btn = ttk.Button(bottom, text="Unlock for editing", command=self._unlock)
        self.unlock_btn.grid(row=1, column=0, sticky="nw", pady=(PAD, 0))
        ttk.Button(bottom, text="Open in PDF editor", command=self._open_current).grid(row=1, column=1, sticky="nw", padx=PAD, pady=(PAD, 0))
        bottom.columnconfigure(3, weight=1)
        self.log = tk.Text(bottom, height=8, wrap="word", state="disabled", font=("Menlo", 11))
        self.log.grid(row=0, column=3, rowspan=3, sticky="ew")

    def _build_settings(self, parent):
        v = self.v

        sig = ttk.LabelFrame(parent, text="Signature")
        sig.pack(fill="x")
        v["signature"] = tk.StringVar()
        ttk.Radiobutton(sig, text="Qualified — eOI card (PIN)", value="qualified", variable=v["signature"]).pack(anchor="w", padx=PAD, pady=(PAD, 0))
        ttk.Radiobutton(sig, text="Test — PKCS#12 file", value="test", variable=v["signature"]).pack(anchor="w", padx=PAD)
        row = ttk.Frame(sig)
        row.pack(fill="x", padx=PAD)
        v["p12_path"] = tk.StringVar()
        ttk.Entry(row, textvariable=v["p12_path"], width=24).pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="…", width=2, command=self._choose_p12).pack(side="left")
        v["visible"] = tk.BooleanVar()
        v["lock"] = tk.BooleanVar()
        ttk.Checkbutton(sig, text="Visible seal on the page", variable=v["visible"]).pack(anchor="w", padx=PAD, pady=(4, 0))
        ttk.Checkbutton(sig, text="Lock document (no countersigning)", variable=v["lock"]).pack(anchor="w", padx=PAD)
        row = ttk.Frame(sig)
        row.pack(fill="x", padx=PAD, pady=(4, 0))
        ttk.Label(row, text="Seal language").pack(side="left")
        v["lang"] = tk.StringVar()
        ttk.Combobox(row, textvariable=v["lang"], values=core.LANGS, state="readonly", width=6).pack(side="right")
        self.card_label = ttk.Label(sig, text="Card: checking…", foreground="gray", wraplength=260)
        self.card_label.pack(anchor="w", padx=PAD, pady=(4, 0))
        ttk.Button(sig, text="Check card", command=self._check_card).pack(anchor="w", padx=PAD, pady=(2, PAD))

        pl = ttk.LabelFrame(parent, text="Where to sign")
        pl.pack(fill="x", pady=(PAD, 0))
        v["placement"] = tk.StringVar()
        for value, text in (("auto", "Automatic (Stamp / M.P. box)"), ("anchor", "Next to text"),
                            ("corner", "Page corner"), ("exact", "Exact position")):
            ttk.Radiobutton(pl, text=text, value=value, variable=v["placement"]).pack(anchor="w", padx=PAD)
        grid = ttk.Frame(pl)
        grid.pack(fill="x", padx=PAD, pady=PAD)
        v["anchor"] = tk.StringVar()
        v["corner"] = tk.StringVar()
        ttk.Label(grid, text="Text").grid(row=0, column=0, sticky="w")
        ttk.Entry(grid, textvariable=v["anchor"], width=14).grid(row=0, column=1, columnspan=3, sticky="ew")
        ttk.Label(grid, text="Corner").grid(row=1, column=0, sticky="w")
        ttk.Combobox(grid, textvariable=v["corner"], values=core.CORNERS, state="readonly", width=12).grid(row=1, column=1, columnspan=3, sticky="ew")
        ttk.Label(grid, text="Page").grid(row=2, column=0, sticky="w")
        v["page"] = tk.StringVar()
        ttk.Spinbox(grid, textvariable=v["page"], from_=-1, to=999, width=5).grid(row=2, column=1, sticky="w")
        ttk.Label(grid, text="-1 = last", foreground="gray").grid(row=2, column=2, columnspan=2, sticky="w")
        for i, (key, label) in enumerate((("x", "X"), ("y", "Y"), ("width", "W"), ("height", "H"))):
            v[key] = tk.StringVar()
            r, c = 3 + i // 2, (i % 2) * 2
            ttk.Label(grid, text=label).grid(row=r, column=c, sticky="w")
            ttk.Entry(grid, textvariable=v[key], width=6).grid(row=r, column=c + 1, sticky="w", pady=1)
        ttk.Label(pl, text=f"X/Y = top-left of the seal from the page's top-left,\nin points (72 pt = 1 inch). W/H also size corners.\nSeal: default {core.BOX_W} x {core.BOX_H}, at least {core.MIN_W} x {core.MIN_H}.",
                  foreground="gray").pack(anchor="w", padx=PAD, pady=(0, PAD))

        det = ttk.LabelFrame(parent, text="Details")
        det.pack(fill="x", pady=(PAD, 0))
        g = ttk.Frame(det)
        g.pack(fill="x", padx=PAD, pady=PAD)
        for i, (key, label) in enumerate((("location", "Location"), ("reason", "Reason"), ("tsa", "Timestamp URL"))):
            v[key] = tk.StringVar()
            ttk.Label(g, text=label).grid(row=i, column=0, sticky="w")
            ttk.Entry(g, textvariable=v[key], width=20).grid(row=i, column=1, sticky="ew", pady=1)
        ttk.Label(det, text="Empty reason = 'Kvalificirani elektronički potpis' / 'Qualified electronic signature'.",
                  foreground="gray").pack(anchor="w", padx=PAD, pady=(0, PAD))

        row = ttk.Frame(parent)
        row.pack(fill="x", pady=(PAD, 0))
        ttk.Button(row, text="Save as default", command=self._save).pack(side="left")
        ttk.Button(row, text="Revert", command=lambda: self._load_form(load_settings())).pack(side="left", padx=4)

    def _build_ai_tab(self, tab):
        ttk.Label(tab, text="Let Claude or Codex sign documents for you (MCP)", font=("", 15, "bold")).pack(anchor="w", padx=12, pady=(12, 4))
        ttk.Label(tab, wraplength=760, justify="left", text=(
            "Connecting adds the tejl-sign MCP server to the app's config. The AI can then preview where the seal "
            "goes, sign and verify PDFs, using the defaults saved on the Sign tab unless it is told otherwise. "
            "It can never see your PIN: every qualified signature opens a PIN dialog on this Mac that only you answer."
        )).pack(anchor="w", padx=12)
        grid = ttk.Frame(tab)
        grid.pack(anchor="w", padx=12, pady=12)
        self.ai_status: dict[str, ttk.Label] = {}
        for i, name in enumerate(connect.TARGETS):
            ttk.Label(grid, text=name, width=16, font=("", 13, "bold")).grid(row=i, column=0, sticky="w", pady=4)
            lbl = ttk.Label(grid, text="checking…", width=48, foreground="gray")
            lbl.grid(row=i, column=1, sticky="w")
            self.ai_status[name] = lbl
            ttk.Button(grid, text="Connect", command=lambda n=name: self._connect(n)).grid(row=i, column=2, padx=PAD)
        cmd, args = connect.server_command()
        ttk.Label(tab, text="Server command (for any other MCP client):").pack(anchor="w", padx=12)
        e = ttk.Entry(tab, width=110)
        e.insert(0, shlex.join([cmd, *args]))
        e.configure(state="readonly")
        e.pack(anchor="w", padx=12, pady=(2, 8))
        ttk.Label(tab, text=f"Saved settings: {settings_path()}", foreground="gray").pack(anchor="w", padx=12)
        self._bg(self._ai_statuses)

    # ---------- form <-> options ----------

    def _load_form(self, opts: SignOptions):
        for k, var in self.v.items():
            val = getattr(opts, k)
            if isinstance(var, tk.BooleanVar):
                var.set(bool(val))
            elif isinstance(val, float):
                var.set(f"{val:g}")
            else:
                var.set(str(val))

    def _form_opts(self) -> SignOptions:
        data = {k: var.get() for k, var in self.v.items()}
        data["lib"] = load_settings().lib
        return SignOptions.from_dict(data)

    def _save(self):
        try:
            p = save_settings(self._form_opts())
        except SignError as e:
            messagebox.showerror("tejl-sign", str(e))
            return
        self._log(f"defaults saved to {p}")

    # ---------- files ----------

    def _choose_files(self):
        picked = filedialog.askopenfilenames(title="PDFs to sign", filetypes=[("PDF", "*.pdf")])
        self._add_files([Path(p) for p in picked])

    def _add_files(self, paths: list[Path]):
        for p in paths:
            p = p.expanduser().resolve()
            if p.suffix.lower() == ".pdf" and p.is_file() and p not in self.files:
                self.files.append(p)
                tag = {"unlocked": "  (unlocked, editable)", "signed": "  (signed)"}.get(p.parent.name, "")
                self.listbox.insert("end", p.name + tag)
        if self.files and not self.listbox.curselection():
            self.listbox.selection_set(0)
            self._on_select()

    def _remove_selected(self):
        for i in reversed(self.listbox.curselection()):
            self.listbox.delete(i)
            del self.files[i]
        self._on_select()

    def _clear_files(self):
        self.listbox.delete(0, "end")
        self.files.clear()
        self._on_select()

    def _selected(self) -> list[Path]:
        sel = self.listbox.curselection()
        return [self.files[i] for i in sel] if sel else list(self.files)

    def _current(self) -> Path | None:
        sel = self.listbox.curselection()
        return self.files[sel[0]] if sel else (self.files[0] if self.files else None)

    def _on_select(self):
        cur = self._current()
        if self.edit_mode.get() and cur is not None and core.signature_summary(cur)["signed"]:
            self.edit_mode.set(False)  # signed files can't be edited; the toggle offers to unlock
        self.box_page = None
        self._schedule_preview(reset_page=True)
        self._show_sig_status()

    def _show_sig_status(self):
        cur = self._current()
        if cur is None:
            self.sig_label.configure(text="")
            return
        try:
            info = core.signature_summary(cur)
        except Exception as e:
            self.sig_label.configure(text=f"cannot read signatures: {e}", foreground="#b42318")
            return
        if not info["signed"]:
            self.sig_label.configure(text="Not signed · editable", foreground="gray")
        else:
            who = ", ".join(dict.fromkeys(x["signer"] for x in info["signatures"]))
            lock = "🔒 locked" if info["locked"] else "open for countersigning"
            self.sig_label.configure(text=f"Signed by {who} · {lock}", foreground="#b45309" if info["locked"] else "#15803d")

    def _choose_out(self):
        d = filedialog.askdirectory(title="Output folder for signed PDFs")
        if d:
            self.v["out_dir"].set(d)

    def _open_out(self):
        out = self.v["out_dir"].get().strip()
        cur = self._current()
        target = Path(out).expanduser() if out else (cur.parent / "signed" if cur else None)
        if target and target.exists():
            subprocess.run(["open", str(target)])
        else:
            self._log("output folder does not exist yet")

    def _choose_p12(self):
        p = filedialog.askopenfilename(title="Test certificate", filetypes=[("PKCS#12", "*.p12 *.pfx")])
        if p:
            self.v["p12_path"].set(p)
            self.v["signature"].set("test")

    # ---------- preview ----------

    def _schedule_preview(self, reset_page: bool = False):
        if reset_page:
            self._reset_page = True
        if self._preview_job:
            self.root.after_cancel(self._preview_job)
        self._preview_job = self.root.after(250, self._render_preview)

    def _render_preview(self):
        self._preview_job = None
        self.canvas.delete("all")
        src = self._current()
        if src is None:
            self.page_label.configure(text="no document")
            self.place_label.configure(text="Add PDFs to start.")
            return
        box = None
        try:
            opts = self._form_opts()
            cn = self.signer_cn if opts.signature == "qualified" else None
            pno, box, how = core.find_box(src, opts, signer_cn=cn)
            if getattr(self, "_reset_page", False) or self.box_page != pno:
                self.preview_page = pno
            self.box_page = pno
            self.place_label.configure(text=("Invisible signature" if not opts.visible else f"Seal: {how}"), foreground="gray")
        except (SignError, ValueError) as e:
            self.place_label.configure(text=str(e), foreground="#b42318")
        self._reset_page = False
        info = core.pdf_info(src)
        n = info["pages"]
        self.preview_page = max(0, min(self.preview_page, n - 1))
        draw_box = box if (box is not None and self.preview_page == self.box_page and self.v["visible"].get()
                           and not self.edit_mode.get()) else None
        h = max(200, self.canvas.winfo_height() - 20)
        w = max(200, self.canvas.winfo_width() - 20)
        pw, ph = info["page_sizes_pt"][self.preview_page]
        max_px = int(min(h * max(pw, ph) / ph, w * max(pw, ph) / pw))
        png, self.preview_scale, _ = core.render_preview(src, self.preview_page, None, max_px=max_px)
        self.page_pt = (pw, ph)
        self.preview_img = tk.PhotoImage(data=base64.b64encode(png).decode())
        self.canvas.create_image(10, 10, anchor="nw", image=self.preview_img)
        if draw_box is not None:
            x1, y1, x2, y2 = draw_box  # PDF space (origin bottom-left) -> top-left page coordinates
            self._draw_seal_outline(x1, ph - y2, x2 - x1, y2 - y1)
        self.page_label.configure(text=f"page {self.preview_page + 1} / {n}")
        self.spans = []
        if self.edit_mode.get():
            self.spans = editing.list_spans(src, self.preview_page)
            sc = self.preview_scale
            for sp in self.spans:
                x0, y0, x1, y1 = sp.bbox
                self.canvas.create_rectangle(10 + x0 * sc, 10 + y0 * sc, 10 + x1 * sc, 10 + y1 * sc,
                                             outline="#60a5fa", dash=(2, 2), tags=("span", f"span{sp.index}"))
            self.place_label.configure(text="Edit mode: click a piece of text to change or delete it", foreground="#2563eb")
        self.undo_btn.configure(state="normal" if self.undo.get(src) else "disabled")

    def _turn(self, step: int):
        self.preview_page += step
        self._render_preview()

    def _draw_seal_outline(self, x: float, y: float, w: float, h: float, tag: str = "seal"):
        """Red dashed outline of the full seal; x/y = its top-left corner in page points."""
        sc = self.preview_scale
        cx, cy = 10 + x * sc, 10 + y * sc
        self.canvas.delete(tag)
        self.canvas.create_rectangle(cx, cy, cx + w * sc, cy + h * sc, outline="#dc2626", width=2,
                                     dash=(6, 4), tags=tag)
        self.canvas.create_line(cx - 7, cy, cx + 7, cy, fill="#dc2626", width=2, tags=tag)  # corner cross
        self.canvas.create_line(cx, cy - 7, cx, cy + 7, fill="#dc2626", width=2, tags=tag)
        self.canvas.create_text(cx + 4, cy + 4, anchor="nw", text="potpis / signature", fill="#dc2626",
                                font=("", 10), tags=tag)

    def _seal_size(self) -> tuple[float, float]:
        try:
            w, h = float(self.v["width"].get()), float(self.v["height"].get())
        except ValueError:
            w, h = core.BOX_W, core.BOX_H
        return max(w, core.MIN_W), max(h, core.MIN_H)

    def _corner_at(self, ev) -> tuple[float, float]:
        """Top-left corner (page points) for a pointer position, kept so the whole seal fits."""
        w, h = self._seal_size()
        pw, ph = getattr(self, "page_pt", (595.0, 842.0))
        s = self.preview_scale
        x = min(max(0.0, (ev.x - 10) / s), pw - w)
        y = min(max(0.0, (ev.y - 10) / s), ph - h)
        return x, y

    def _drag_start(self, ev):
        if self._current() is None:
            return
        if self.edit_mode.get():
            self._pick_span(ev)
            return
        self._drag = True
        self.canvas.delete("seal")
        self._drag_move(ev)

    def _drag_move(self, ev):
        # the pointer is the seal's top-left corner; the outline shows the full seal while moving
        if not self._drag:
            return
        x, y = self._corner_at(ev)
        self._draw_seal_outline(x, y, *self._seal_size())

    def _drag_end(self, ev):
        if not self._drag:
            return
        self._drag = None
        x, y = self._corner_at(ev)
        w, h = self._seal_size()
        self.v["placement"].set("exact")
        self.v["page"].set(str(self.preview_page + 1))
        self.v["x"].set(f"{x:.0f}")
        self.v["y"].set(f"{y:.0f}")
        self.v["width"].set(f"{w:.0f}")
        self.v["height"].set(f"{h:.0f}")
        self.v["visible"].set(True)

    # ---------- text editing ----------

    def _toggle_edit(self):
        cur = self._current()
        if self.edit_mode.get() and cur is not None:
            info = core.signature_summary(cur)
            if info["signed"]:
                if not messagebox.askokcancel("Edit text", (
                        f"{cur.name} is signed{' and locked' if info['locked'] else ''}. Editing needs an unsigned "
                        "copy.\n\nUnlock an editable copy now? The signed file is not changed; sign the copy "
                        "again when you are done.")):
                    self.edit_mode.set(False)
                    return
                try:
                    r = core.unlock_pdf(cur)
                except SignError as e:
                    self.edit_mode.set(False)
                    messagebox.showerror("tejl-sign", str(e))
                    return
                self._log(f"unlocked: {r['unlocked']}  ({r['method']})")
                self._select_file(Path(r["unlocked"]))
        self._render_preview()

    def _select_file(self, path: Path):
        path = path.resolve()
        self._add_files([path])
        i = self.files.index(path)
        self.listbox.selection_clear(0, "end")
        self.listbox.selection_set(i)
        self.listbox.see(i)
        self._on_select()

    def _pick_span(self, ev):
        sc = self.preview_scale
        x, y = (ev.x - 10) / sc, (ev.y - 10) / sc
        hits = [sp for sp in self.spans if sp.bbox[0] - 1 <= x <= sp.bbox[2] + 1 and sp.bbox[1] - 1 <= y <= sp.bbox[3] + 1]
        if not hits:
            return
        sp = min(hits, key=lambda s: (s.bbox[2] - s.bbox[0]) * (s.bbox[3] - s.bbox[1]))
        self.canvas.itemconfigure(f"span{sp.index}", outline="#2563eb", dash=(), width=2)
        self._edit_dialog(sp)

    def _edit_dialog(self, sp):
        src = self._current()
        win = tk.Toplevel(self.root)
        win.title("Edit text")
        win.transient(self.root)
        win.resizable(True, False)
        frm = ttk.Frame(win, padding=12)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text=f"Font: {sp.font} · {sp.size:.1f} pt · page {sp.page + 1}", foreground="gray").pack(anchor="w")
        var = tk.StringVar(value=sp.text.rstrip())
        ent = ttk.Entry(frm, textvariable=var, width=max(40, min(100, len(sp.text) + 10)), font=("", 14))
        ent.pack(fill="x", pady=8)
        note = ttk.Label(frm, text="", wraplength=560)
        note.pack(anchor="w")

        def check(*_):
            cov = editing.font_coverage(src, sp, var.get())
            if not var.get():
                note.configure(text="Empty = delete this text.", foreground="gray")
            elif cov["usable"]:
                note.configure(text="✓ Uses the document's own font.", foreground="#15803d")
            else:
                miss = " ".join(cov["missing"]) or "?"
                note.configure(text=(f"⚠ Not in the document's font: {miss}  → this piece of text will use a similar "
                                     "system font (Arial / Times New Roman)."), foreground="#b45309")

        var.trace_add("write", check)
        check()

        def apply(text):
            before = src.read_bytes()
            try:
                r = editing.replace_span(src, sp, text)
            except SignError as e:
                messagebox.showerror("tejl-sign", str(e), parent=win)
                return
            except Exception as e:
                messagebox.showerror("tejl-sign", f"{type(e).__name__}: {e}", parent=win)
                return
            self.undo.setdefault(src, []).append(before)
            self._log(f"edited p{r['page']}: {r['old'].strip()!r} → {r['new']!r}  [{r['font']}]")
            win.destroy()
            self._render_preview()

        btns = ttk.Frame(frm)
        btns.pack(fill="x", pady=(10, 0))
        ttk.Button(btns, text="Apply", command=lambda: apply(var.get())).pack(side="right")
        ttk.Button(btns, text="Cancel", command=lambda: (win.destroy(), self._render_preview())).pack(side="right", padx=6)
        ttk.Button(btns, text="Delete text", command=lambda: apply("")).pack(side="left")
        win.bind("<Return>", lambda _: apply(var.get()))
        win.bind("<Escape>", lambda _: (win.destroy(), self._render_preview()))
        win.protocol("WM_DELETE_WINDOW", lambda: (win.destroy(), self._render_preview()))
        ent.focus_set()
        ent.select_range(0, "end")

    def _undo_edit(self):
        src = self._current()
        stack = self.undo.get(src) if src else None
        if not stack:
            return
        src.write_bytes(stack.pop())
        self._log(f"undid last edit in {src.name}")
        self._render_preview()

    # ---------- actions ----------

    def _sign(self):
        if self.busy:
            return
        files = self._selected()
        if not files:
            messagebox.showinfo("tejl-sign", "Add the PDFs you want to sign first.")
            return
        try:
            opts = self._form_opts()
        except SignError as e:
            messagebox.showerror("tejl-sign", str(e))
            return
        self.busy = True
        self.sign_btn.configure(state="disabled")
        self._log(f"signing {len(files)} PDF(s)…")

        def work():
            try:
                res = core.sign_files([str(f) for f in files], opts, self._ask_secret_from_worker,
                                      log=lambda m: self.events.put(("log", m)))
                self.events.put(("log", "verifying…"))
                for r in core.verify_files([x["signed"] for x in res]):
                    self.events.put(("log", f"{r['status']:<8} {Path(r['file']).name} | locked={r.get('locked')}"))
                self.events.put(("log", "done"))
                self.events.put(("signed", [Path(x["signed"]) for x in res]))
            except SignError as e:
                self.events.put(("error", str(e)))
            except Exception as e:  # unexpected: show, don't crash the window
                self.events.put(("error", f"{type(e).__name__}: {e}"))
            finally:
                self.events.put(("idle", None))

        threading.Thread(target=work, daemon=True).start()

    def _verify(self):
        files = self._selected()
        if not files:
            return

        def work():
            try:
                for r in core.verify_files([str(f) for f in files]):
                    if r["status"] == "UNSIGNED":
                        self.events.put(("log", f"UNSIGNED {Path(r['file']).name}"))
                    else:
                        self.events.put(("log", f"{r['status']:<8} {Path(r['file']).name} | {r['signer']} | locked={r['locked']} | trusted={r['trusted']}"))
            except Exception as e:
                self.events.put(("error", str(e)))

        self._bg(work)

    def _unlock(self):
        files = self._selected()
        if not files:
            return
        try:
            signed = [f for f in files if core.signature_summary(f)["signed"]]
        except Exception as e:
            messagebox.showerror("tejl-sign", str(e))
            return
        if not signed:
            messagebox.showinfo("tejl-sign", "The selected PDFs are not signed; they are already editable.")
            return
        names = "\n".join(f"• {f.name}" for f in signed)
        if not messagebox.askokcancel("Unlock for editing", (
                f"Make an editable copy of:\n{names}\n\nThe copy has NO signature: it is the document as it was "
                "before signing. Edit it, then sign it again. The signed files are not changed; signing the "
                "copy again replaces them in the same folder.")):
            return
        for f in signed:
            try:
                r = core.unlock_pdf(f)
            except SignError as e:
                self._log(f"ERROR unlocking {f.name}: {e}")
                continue
            self._log(f"unlocked: {r['unlocked']}  ({r['method']})")
            self._add_files([Path(r["unlocked"])])
        last = Path(core.unlocked_path(signed[-1]))
        if last.exists():
            self._select_file(last)

    def _open_current(self):
        cur = self._current()
        if cur:
            subprocess.run(["open", str(cur)])

    def _ask_secret_from_worker(self, prompt: str) -> str | None:
        answer: list = []
        done = threading.Event()
        self.events.put(("secret", (prompt, answer, done)))
        done.wait()
        return answer[0] if answer else None

    def _check_card(self):
        self.card_label.configure(text="Card: checking…", foreground="gray")

        def work():
            cn = core.card_signer_cn(load_settings().lib)
            self.events.put(("card", cn))

        self._bg(work)

    def _connect(self, name: str):
        self.ai_status[name].configure(text="connecting…", foreground="gray")

        def work():
            msg = connect.TARGETS[name][1]()
            self.events.put(("ai", (name, msg)))

        self._bg(work)

    def _ai_statuses(self):
        for name, (status, _) in connect.TARGETS.items():
            self.events.put(("ai", (name, status())))

    # ---------- plumbing ----------

    def _bg(self, fn):
        threading.Thread(target=fn, daemon=True).start()

    def _pump(self):
        try:
            while True:
                kind, data = self.events.get_nowait()
                if kind == "log":
                    self._log(data)
                elif kind == "error":
                    self._log(f"ERROR: {data}")
                    messagebox.showerror("tejl-sign", data)
                elif kind == "signed":
                    self._add_files(data)
                    self._show_sig_status()
                elif kind == "idle":
                    self.busy = False
                    self.sign_btn.configure(state="normal")
                elif kind == "secret":
                    prompt, answer, done = data
                    answer.append(simpledialog.askstring("tejl-sign", prompt, show="•", parent=self.root))
                    done.set()
                elif kind == "card":
                    self.signer_cn = data
                    self.card_label.configure(
                        text=f"Card: {data}" if data else "Card: not found (reader / card / Certilia middleware)",
                        foreground="#15803d" if data else "#b42318")
                    self._schedule_preview()
                elif kind == "ai":
                    name, msg = data
                    ok = msg.startswith("connected")
                    self.ai_status[name].configure(text=msg, foreground="#15803d" if ok else "gray")
        except queue.Empty:
            pass
        self.root.after(100, self._pump)

    def _log(self, msg: str):
        self.log.configure(state="normal")
        self.log.insert("end", msg + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")


def main() -> None:
    root = tk.Tk()
    App(root, sys.argv[1:])
    root.mainloop()


if __name__ == "__main__":
    main()
