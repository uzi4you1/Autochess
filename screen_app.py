"""Native Windows window-capture coach; no browser extension is used."""

from __future__ import annotations

import threading
import tkinter as tk
import ctypes
import os
from tkinter import filedialog, messagebox, ttk
from pathlib import Path

import chess
import chess.engine
import cv2
import mss
import numpy as np
import win32gui
from PIL import Image, ImageTk
from board_vision import locate_board, recognize_board


BG = "#18212b"
FG = "#e8edf2"
MUTED = "#9eabb8"
GREEN = "#79c7a5"
LIGHT = "#f0d9b5"
DARK = "#779556"
SURFACE = "#202c37"
SURFACE_ALT = "#26323e"
OUTLINE = "#34424f"
POLL_INTERVAL_MS = 90
SETTLED_FRAMES = 2
# Short limits keep the coach responsive during blitz games. Lower guidance
# tiers intentionally spend less time searching, while still returning lines.
ANALYSIS_TIME_SECONDS = {
    "ELO Max": 0.32,
    "ELO 1000": 0.24,
    "ELO 800": 0.20,
    "ELO 600": 0.16,
}
# Stockfish's bundled UCI_Elo option bottoms out at 1320, so lower tiers are
# approximated by selecting a weaker engine line within these centipawn limits.
GUIDANCE_SCORE_LOSS = {
    "ELO Max": None,
    "ELO 1000": 100,
    "ELO 800": 250,
    "ELO 600": 500,
}
GLYPHS = {
    (chess.WHITE, chess.KING): "♔", (chess.WHITE, chess.QUEEN): "♕", (chess.WHITE, chess.ROOK): "♖",
    (chess.WHITE, chess.BISHOP): "♗", (chess.WHITE, chess.KNIGHT): "♘", (chess.WHITE, chess.PAWN): "♙",
    (chess.BLACK, chess.KING): "♚", (chess.BLACK, chess.QUEEN): "♛", (chess.BLACK, chess.ROOK): "♜",
    (chess.BLACK, chess.BISHOP): "♝", (chess.BLACK, chess.KNIGHT): "♞", (chess.BLACK, chess.PAWN): "♟",
}


def visible_windows() -> dict[str, int]:
    found: dict[str, int] = {}

    def visit(hwnd: int, _extra: object) -> bool:
        if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd).strip()
        if title and not title.startswith("AutoChess"):
            found[f"{title[:90]}  [{hwnd}]"] = hwnd
        return True

    win32gui.EnumWindows(visit, None)
    return found


class ScreenCoachApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.capture = mss.mss()
        self.closing = False
        self.engine: chess.engine.SimpleEngine | None = None
        self.engine_path_loaded = ""
        self.engine_failed_paths: set[str] = set()
        self.engine_lock = threading.Lock()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.title("AutoChess")

        self.windows: dict[str, int] = {}
        self.window_choice = tk.StringVar()
        self.target_hwnd: int | None = None
        bundled_engine = Path(__file__).parent / "stockfish" / "stockfish-windows-x86-64-universal.exe"
        self.engine_path = tk.StringVar(value=str(bundled_engine) if bundled_engine.is_file() else "")
        self.guidance_level = tk.StringVar(value="ELO Max")
        self.fen_var = tk.StringVar(value=chess.STARTING_FEN)
        self.coach_side = tk.StringVar(value="White")
        self.status_var = tk.StringVar(value="Select the game window.")
        self.board = chess.Board()
        self.region: tuple[int, int, int, int] | None = None  # relative to selected window
        self.signature: np.ndarray | None = None
        self.candidate: np.ndarray | None = None
        self.stable_count = 0
        self.detect_countdown = 0
        self.detect_countdown_after: str | None = None
        self.previous_move_squares: set[int] = set()
        self.tracking = False
        self.analysis_busy = False
        self.hint: chess.Move | None = None
        self.suggestions: list[chess.Move] = []
        self.uncertain_squares: set[int] = set()
        self.selected_square: int | None = None
        self.overlay_state: tuple[object, ...] | None = None
        self.piece_choice = tk.StringVar(value="Empty")
        self.turn_choice = tk.StringVar(value="White")
        self.flipped = tk.BooleanVar(value=False)
        self.cell = 64
        self.history_base_board = self.board.copy()

        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TButton", font=("Segoe UI", 10), padding=(11, 8), background=SURFACE_ALT, foreground=FG, borderwidth=0, focusthickness=0)
        style.map("TButton", background=[("active", "#354555"), ("disabled", "#26323e")], foreground=[("disabled", "#83909d")])
        style.configure("Action.TButton", font=("Segoe UI", 10, "bold"), padding=(11, 8), background="#34495a", foreground=FG, borderwidth=0, focusthickness=0)
        style.map("Action.TButton", background=[("active", "#40596d"), ("disabled", "#26323e")])
        style.configure("Accent.TButton", font=("Segoe UI", 10, "bold"), padding=(11, 8), background=GREEN, foreground=BG, borderwidth=0, focusthickness=0)
        style.map("Accent.TButton", background=[("active", "#96dabb"), ("disabled", "#526b63")])
        style.configure("TCombobox", fieldbackground=SURFACE_ALT, background=SURFACE_ALT, foreground=FG, arrowcolor=FG, padding=6, borderwidth=0)
        style.map("TCombobox", fieldbackground=[("readonly", SURFACE_ALT)], foreground=[("readonly", FG)])
        style.configure("TCheckbutton", background=SURFACE, foreground=MUTED, font=("Segoe UI", 9))
        style.map("TCheckbutton", background=[("active", SURFACE)], foreground=[("active", FG)])
        style.configure("Horizontal.TProgressbar", background=GREEN, troughcolor=SURFACE_ALT, bordercolor=SURFACE, lightcolor=GREEN, darkcolor=GREEN, thickness=4)

        self.root.configure(bg=BG)
        self.root.minsize(1000, 760)
        screen_x = max(0, root.winfo_screenwidth() - 1060)
        self.root.geometry(f"1040x820+{screen_x}+30")

        outer = tk.Frame(root, bg=BG, padx=20, pady=16)
        outer.pack(fill="both", expand=True)
        header = tk.Frame(outer, bg=BG)
        header.pack(fill="x", pady=(0, 13))
        title_group = tk.Frame(header, bg=BG)
        title_group.pack(side="left")
        tk.Label(title_group, text="AutoChess", font=("Segoe UI", 23, "bold"), fg=FG, bg=BG).pack(anchor="w")
        tk.Label(title_group, text="Live Chess Coach", font=("Segoe UI", 10), fg=MUTED, bg=BG).pack(anchor="w", pady=(1, 0))
        self.track_state_var = tk.StringVar(value="Ready")
        self.track_badge = tk.Label(header, textvariable=self.track_state_var, font=("Segoe UI", 9, "bold"), fg=GREEN, bg=SURFACE, padx=12, pady=7)
        self.track_badge.pack(side="right", pady=6)

        source = tk.Frame(outer, bg=SURFACE, padx=13, pady=11, highlightthickness=1, highlightbackground=OUTLINE)
        source.pack(fill="x", pady=(0, 8))
        tk.Label(source, text="Game window", font=("Segoe UI", 9, "bold"), fg=FG, bg=SURFACE).pack(side="left", padx=(0, 10))
        self.window_box = ttk.Combobox(source, textvariable=self.window_choice, state="readonly", width=39)
        self.window_box.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.window_box.bind("<<ComboboxSelected>>", self.window_changed)
        ttk.Button(source, text="Refresh", command=self.refresh_windows).pack(side="left", padx=(0, 6))
        self.detect_button = ttk.Button(
            source,
            text="Auto Detect Board",
            command=self.select_board_region,
            style="Action.TButton",
        )
        self.detect_button.pack(side="left")
        ttk.Checkbutton(source, text="Black at Bottom", variable=self.flipped, command=self.orientation_changed).pack(side="right", padx=(10, 0))
        self.detect_progress = ttk.Progressbar(source, mode="determinate", maximum=4, style="Horizontal.TProgressbar")

        engine_card = tk.Frame(outer, bg=SURFACE, padx=13, pady=9, highlightthickness=1, highlightbackground=OUTLINE)
        engine_card.pack(fill="x", pady=(0, 13))
        tk.Label(engine_card, text="Stockfish", font=("Segoe UI", 9, "bold"), fg=FG, bg=SURFACE).pack(side="left", padx=(0, 12))
        self.engine_entry = tk.Entry(engine_card, textvariable=self.engine_path, bg=SURFACE_ALT, fg=FG, insertbackground=FG, relief="flat", font=("Consolas", 9), highlightthickness=1, highlightbackground=OUTLINE, highlightcolor=GREEN)
        self.engine_entry.pack(side="left", fill="x", expand=True, ipady=7, padx=(0, 8))
        ttk.Button(engine_card, text="Browse...", command=self.choose_engine).pack(side="left")

        body = tk.Frame(outer, bg=BG)
        body.pack(fill="both", expand=True)
        board_wrap = tk.Frame(body, bg=SURFACE, padx=10, pady=10, highlightthickness=1, highlightbackground=OUTLINE)
        board_wrap.pack(side="left", anchor="n")
        self.canvas = tk.Canvas(board_wrap, width=self.cell * 8, height=self.cell * 8, highlightthickness=1, highlightbackground=OUTLINE, bg=SURFACE)
        self.canvas.pack()
        self.canvas.bind("<Button-1>", self.select_editor_square)
        self.turn_label = tk.Label(board_wrap, text="", font=("Segoe UI", 10, "bold"), fg=MUTED, bg=SURFACE, anchor="e")
        self.turn_label.pack(fill="x", pady=(8, 0))

        side = tk.Frame(body, bg=SURFACE, padx=16, pady=14, width=395, highlightthickness=1, highlightbackground=OUTLINE)
        side.pack(side="left", fill="both", expand=True, padx=(13, 0))
        side.pack_propagate(False)
        tk.Label(side, text="Game State", font=("Segoe UI", 14, "bold"), fg=FG, bg=SURFACE, anchor="w").pack(fill="x")
        tk.Label(side, text="FEN", font=("Segoe UI", 9, "bold"), fg=MUTED, bg=SURFACE, anchor="w").pack(fill="x", pady=(10, 4))
        self.fen_entry = tk.Entry(side, textvariable=self.fen_var, font=("Consolas", 9), bg=SURFACE_ALT, fg=FG, insertbackground=FG, relief="flat", highlightthickness=1, highlightbackground=OUTLINE, highlightcolor=GREEN)
        self.fen_entry.pack(fill="x", ipady=7)

        turn_row = tk.Frame(side, bg=SURFACE)
        turn_row.pack(fill="x", pady=(9, 0))
        tk.Label(turn_row, text="Current turn", fg=MUTED, bg=SURFACE).pack(side="left")
        self.turn_box = ttk.Combobox(turn_row, textvariable=self.turn_choice, state="readonly", values=("White", "Black"), width=9)
        self.turn_box.pack(side="left", padx=(7, 16))
        self.turn_box.bind("<<ComboboxSelected>>", self.turn_changed)
        tk.Label(turn_row, text="Coach for", fg=MUTED, bg=SURFACE).pack(side="left")
        ttk.Combobox(turn_row, textvariable=self.coach_side, state="readonly", values=("White", "Black"), width=7).pack(side="left", padx=7)

        guidance_row = tk.Frame(side, bg=SURFACE)
        guidance_row.pack(fill="x", pady=(9, 0))
        tk.Label(guidance_row, text="Guidance level", fg=MUTED, bg=SURFACE).pack(side="left")
        self.guidance_box = ttk.Combobox(
            guidance_row,
            textvariable=self.guidance_level,
            state="readonly",
            values=tuple(GUIDANCE_SCORE_LOSS),
            width=13,
        )
        self.guidance_box.pack(side="left", padx=7)
        self.guidance_box.bind("<<ComboboxSelected>>", self.guidance_changed)

        actions = tk.Frame(side, bg=SURFACE)
        actions.pack(fill="x", pady=(11, 0))
        ttk.Button(actions, text="Load FEN", command=self.load_fen).pack(side="left", padx=(0, 7))
        ttk.Button(actions, text="Reset Board", command=self.reset_board).pack(side="left", padx=(0, 7))
        self.track_button = ttk.Button(actions, text="Start Tracking", command=self.start_tracking, style="Accent.TButton")
        self.track_button.pack(side="left", fill="x", expand=True)

        correction = tk.Frame(side, bg=SURFACE_ALT, padx=10, pady=9)
        correction.pack(fill="x", pady=(13, 0))
        tk.Label(correction, text="Manual Square Correction", font=("Segoe UI", 9, "bold"), fg=FG, bg=SURFACE_ALT, anchor="w").pack(fill="x", pady=(0, 6))
        correction_row = tk.Frame(correction, bg=SURFACE_ALT)
        correction_row.pack(fill="x")
        self.piece_box = ttk.Combobox(correction_row, textvariable=self.piece_choice, state="readonly", width=20, values=("Empty", "White Pawn", "White Knight", "White Bishop", "White Rook", "White Queen", "White King", "Black Pawn", "Black Knight", "Black Bishop", "Black Rook", "Black Queen", "Black King"))
        self.piece_box.pack(side="left", fill="x", expand=True, padx=(0, 7))
        ttk.Button(correction_row, text="Apply", command=self.apply_square_piece).pack(side="left")

        tk.Label(side, text="Suggestions & Analysis", font=("Segoe UI", 11, "bold"), fg=FG, bg=SURFACE, anchor="w").pack(fill="x", pady=(14, 6))
        self.result = tk.Label(side, text="Stockfish suggestions will appear here.", font=("Segoe UI", 10), fg=GREEN, bg=SURFACE_ALT, anchor="nw", justify="left", wraplength=330, padx=10, pady=10)
        self.result.pack(fill="x")
        tk.Label(side, text="Move History", font=("Segoe UI", 10, "bold"), fg=FG, bg=SURFACE, anchor="w").pack(fill="x", pady=(12, 5))
        self.history = tk.Label(side, text="", font=("Consolas", 9), fg=MUTED, bg=SURFACE, anchor="ne", justify="right")
        self.history.pack(fill="x")
        tk.Label(side, text="Use the map to correct uncertain squares.", font=("Segoe UI", 8), fg=MUTED, bg=SURFACE, anchor="w", justify="left", wraplength=340).pack(side="bottom", fill="x", pady=(8, 0))

        status_bar = tk.Frame(outer, bg=SURFACE, padx=11, pady=8, highlightthickness=1, highlightbackground=OUTLINE)
        status_bar.pack(fill="x", pady=(10, 0))
        tk.Label(status_bar, text="●", font=("Segoe UI", 10, "bold"), fg=GREEN, bg=SURFACE).pack(side="left", padx=(0, 8))
        self.status_label = tk.Label(status_bar, textvariable=self.status_var, font=("Segoe UI", 9), fg=MUTED, bg=SURFACE, anchor="e")
        self.status_label.pack(side="left", fill="x", expand=True)
        self.refresh_windows()
        self.draw_board()
        self.create_game_overlay()
        # Start Stockfish in the background so the first blitz suggestion does
        # not pay the process startup cost.
        self.root.after(250, self.start_engine_warmup)

    def refresh_windows(self) -> None:
        previous_hwnd = self.target_hwnd or self.windows.get(self.window_choice.get())
        previous_choice = self.window_choice.get()
        self.windows = visible_windows()
        values = list(self.windows)
        self.window_box["values"] = values
        if previous_hwnd is not None and win32gui.IsWindow(previous_hwnd):
            self.target_hwnd = previous_hwnd
            matching_label = next((label for label, hwnd in self.windows.items() if hwnd == previous_hwnd), None)
            self.window_choice.set(matching_label or previous_choice)
        elif values:
            self.window_choice.set(values[0])
            self.target_hwnd = self.windows[values[0]]
        else:
            self.window_choice.set("")
            self.target_hwnd = None
        if previous_hwnd != self.target_hwnd and hasattr(self, "track_button"):
            self.window_changed()
        if not values:
            self.status_var.set("No selectable windows found.")

    def window_changed(self, _event: tk.Event | None = None) -> None:
        self._cancel_board_detection_countdown()
        chosen_hwnd = self.windows.get(self.window_choice.get())
        if chosen_hwnd is not None:
            self.target_hwnd = chosen_hwnd
        self.region = None
        self.signature = None
        self.stop_tracking()
        self.status_var.set("Window changed. Select the board area again.")

    def orientation_changed(self) -> None:
        self.draw_board()
        if self.tracking:
            self.capture_baseline()

    def selected_window(self) -> int | None:
        if self.target_hwnd is not None and win32gui.IsWindow(self.target_hwnd):
            return self.target_hwnd
        return self.windows.get(self.window_choice.get())

    def choose_engine(self) -> None:
        path = filedialog.askopenfilename(title="Select Stockfish", filetypes=[("Stockfish executable", "stockfish*.exe"), ("All files", "*.*")])
        if path:
            self.engine_path.set(path)
            with self.engine_lock:
                self.engine_failed_paths.discard(str(Path(path).expanduser().resolve()))

    def start_engine_warmup(self) -> None:
        if self.closing:
            return
        path = self.engine_path.get().strip()
        if not path:
            return
        threading.Thread(target=self.warm_engine, args=(path,), daemon=True).start()

    def warm_engine(self, path: str) -> None:
        """Launch and configure the selected engine without running a search."""
        candidate = Path(path).expanduser()
        if not candidate.is_file() or self.closing:
            return
        resolved = str(candidate.resolve())
        with self.engine_lock:
            if self.closing or resolved in self.engine_failed_paths:
                return
            if self.engine is not None and self.engine_path_loaded == resolved:
                return
            try:
                self._discard_engine_locked()
                self.engine = chess.engine.SimpleEngine.popen_uci(resolved, timeout=30)
                self.engine_path_loaded = resolved
                engine_options = self.engine.options
                configuration = {}
                if "Threads" in engine_options:
                    configuration["Threads"] = min(4, max(1, os.cpu_count() or 1))
                if "Hash" in engine_options:
                    configuration["Hash"] = 64
                if configuration:
                    self.engine.configure(configuration)
            except Exception:
                self.engine_failed_paths.add(resolved)
                self._discard_engine_locked()

    def window_rect(self) -> tuple[int, int, int, int] | None:
        hwnd = self.selected_window()
        if hwnd is None or not win32gui.IsWindow(hwnd) or win32gui.IsIconic(hwnd):
            return None
        rect = win32gui.GetWindowRect(hwnd)
        return rect if rect[2] > rect[0] and rect[3] > rect[1] else None

    def grab(self, rect: tuple[int, int, int, int]) -> Image.Image:
        x1, y1, x2, y2 = rect
        shot = self.capture.grab({"left": x1, "top": y1, "width": x2 - x1, "height": y2 - y1})
        return Image.frombytes("RGB", shot.size, shot.rgb)

    def close(self) -> None:
        self.closing = True
        self.tracking = False
        self._cancel_board_detection_countdown()
        try:
            with self.engine_lock:
                if self.engine is not None:
                    try:
                        self.engine.quit()
                    finally:
                        self.engine = None
                        self.engine_path_loaded = ""
        finally:
            try:
                self.capture.close()
            finally:
                self.root.destroy()

    def _discard_engine_locked(self) -> None:
        engine = self.engine
        self.engine = None
        self.engine_path_loaded = ""
        if engine is not None:
            try:
                engine.quit()
            except Exception:
                pass

    def analyze_with_stockfish(
        self,
        board: chess.Board,
        path: str,
        guidance_level: str = "ELO Max",
    ) -> list[tuple[chess.Move, int]]:
        invalid_position = (
            chess.STATUS_NO_WHITE_KING
            | chess.STATUS_NO_BLACK_KING
            | chess.STATUS_TOO_MANY_KINGS
            | chess.STATUS_TOO_MANY_WHITE_PAWNS
            | chess.STATUS_TOO_MANY_BLACK_PAWNS
            | chess.STATUS_PAWNS_ON_BACKRANK
            | chess.STATUS_IMPOSSIBLE_CHECK
        )
        if board.status() & invalid_position:
            raise RuntimeError(
                "The chess position is invalid."
            )

        bundled = Path(__file__).parent / "stockfish" / "stockfish-windows-x86-64-universal.exe"
        requested = Path(path).expanduser() if path.strip() else None
        choices = [candidate for candidate in (requested, bundled) if candidate is not None]
        failures: list[str] = []
        with self.engine_lock:
            if self.closing:
                return []
            seen: set[str] = set()
            candidates: list[tuple[Path, str]] = []
            for candidate in choices:
                resolved = str(candidate.resolve())
                if resolved in seen or resolved in self.engine_failed_paths:
                    continue
                seen.add(resolved)
                candidates.append((candidate, resolved))
            if not candidates:
                raise RuntimeError("Stockfish not found. Select the executable path.")

            for candidate, engine_path in candidates:
                if not candidate.is_file():
                    failures.append(f"{candidate.name}: file not found")
                    self.engine_failed_paths.add(engine_path)
                    continue
                try:
                    if self.engine is None or self.engine_path_loaded != engine_path:
                        self._discard_engine_locked()
                        self.engine = chess.engine.SimpleEngine.popen_uci(engine_path, timeout=30)
                        self.engine_path_loaded = engine_path
                        engine_options = self.engine.options
                        configuration = {}
                        if "Threads" in engine_options:
                            configuration["Threads"] = min(4, max(1, os.cpu_count() or 1))
                        if "Hash" in engine_options:
                            configuration["Hash"] = 64
                        if configuration:
                            self.engine.configure(configuration)
                    infos = self.engine.analyse(
                        board,
                        chess.engine.Limit(time=ANALYSIS_TIME_SECONDS.get(guidance_level, 0.24)),
                        multipv=3,
                    )
                    if isinstance(infos, dict):
                        infos = [infos]
                    result = []
                    for info in infos:
                        pv = info.get("pv", [])
                        if pv:
                            score = info["score"].white().score(mate_score=100_000)
                            result.append((pv[0], score or 0))
                    if not result:
                        return result

                    loss_limit = GUIDANCE_SCORE_LOSS.get(guidance_level)
                    if loss_limit is None:
                        recommended = max(
                            result,
                            key=lambda item: item[1] if board.turn == chess.WHITE else -item[1],
                        )
                    else:
                        best_score = max(
                            score if board.turn == chess.WHITE else -score
                            for _move, score in result
                        )
                        eligible = [
                            item for item in result
                            if best_score - (item[1] if board.turn == chess.WHITE else -item[1]) <= loss_limit
                        ]
                        recommended = max(
                            eligible,
                            key=lambda item: best_score - (item[1] if board.turn == chess.WHITE else -item[1]),
                        )
                    ordered = [recommended] + [item for item in result if item[0] != recommended[0]]
                    return ordered[:3]
                except Exception as exc:
                    self.engine_failed_paths.add(engine_path)
                    failures.append(f"{candidate.name}: {exc}")
                    self._discard_engine_locked()

        details = " | ".join(failures)
        raise RuntimeError(f"Stockfish failed to start. Errors: {details}")

    def correct_side_to_move(self, board: chess.Board) -> None:
        """Correct a stale turn choice when it leaves the previous mover in check."""
        if board.status() & chess.STATUS_OPPOSITE_CHECK:
            board.turn = not board.turn
            self.turn_choice.set("White" if board.turn == chess.WHITE else "Black")

    @staticmethod
    def infer_castling_rights(board: chess.Board) -> None:
        """Restore plausible castling rights for a board reconstructed from pixels.

        Board vision has no move history, so its FEN normally contains ``-`` for
        castling rights. If a king and its rook are still on their home squares,
        retain the corresponding right so both Stockfish and move matching can
        recognize a castle.
        """
        if board.castling_rights:
            return
        rights = chess.BB_EMPTY
        for color, rank in ((chess.WHITE, 0), (chess.BLACK, 7)):
            king_square = chess.square(4, rank)
            if board.piece_at(king_square) != chess.Piece(chess.KING, color):
                continue
            if board.piece_at(chess.square(7, rank)) == chess.Piece(chess.ROOK, color):
                rights |= chess.BB_SQUARES[chess.square(7, rank)]
            if board.piece_at(chess.square(0, rank)) == chess.Piece(chess.ROOK, color):
                rights |= chess.BB_SQUARES[chess.square(0, rank)]
        board.castling_rights = rights

    def adopt_board_region(
        self,
        image: Image.Image,
        region: tuple[int, int, int, int],
        automatic: bool = False,
    ) -> bool:
        try:
            board, flipped, uncertain = recognize_board(image.crop(region))
        except Exception:
            if automatic:
                return False
            raise
        if automatic and (
            board.king(chess.WHITE) is None
            or board.king(chess.BLACK) is None
        ):
            return False
        self.infer_castling_rights(board)
        board.turn = chess.WHITE if self.turn_choice.get() == "White" else chess.BLACK
        self.correct_side_to_move(board)
        board.clear_stack()
        self.region = region
        self.board = board
        self.history_base_board = board.copy(stack=False)
        self.flipped.set(flipped)
        self.uncertain_squares = set() if automatic else {
            self.screen_to_chess(row, col, flipped) for row, col in uncertain
        }
        self.fen_var.set(board.fen())
        self.hint = None
        self.suggestions = []
        self.signature = self.make_signature(image.crop(region))
        self.candidate = None
        self.stable_count = 0
        self.previous_move_squares.clear()
        self.draw_board()
        self.update_game_overlay()
        if automatic:
            self.status_var.set(
                f"Board automatically detected and read; {len(uncertain)} uncertain squares found."
            )
        else:
            self.status_var.set(
                f"Board read from image. {len(uncertain)} uncertain squares are outlined; click one to correct it."
            )
        if automatic:
            self.status_var.set("Board detected. Starting automatic tracking...")
        user_color = chess.WHITE if self.coach_side.get() == "White" else chess.BLACK
        if self.tracking and board.turn == user_color:
            self.analyze_live()
        return True

    def select_board_region(self) -> None:
        if self.detect_countdown_after is not None:
            return
        if self.tracking:
            self.stop_tracking()
        target_hwnd = self.selected_window()
        if self.window_rect() is None:
            self._detect_board_region_now()
            return
        self.detect_countdown = 4
        self.detect_progress.configure(value=0)
        self.detect_progress.pack(fill="x", pady=(9, 0))
        self.detect_button.configure(state="disabled", text="Fullscreen the site ? 4")
        self.status_var.set("You have four seconds to fullscreen the site with F11. Capturing board image...")
        self.detect_countdown_after = self.root.after(1000, self._tick_board_detection_countdown)
        try:
            if target_hwnd is not None:
                win32gui.SetForegroundWindow(target_hwnd)
        except Exception:
            pass

    def _tick_board_detection_countdown(self) -> None:
        self.detect_countdown_after = None
        self.detect_countdown -= 1
        if self.detect_countdown <= 0:
            self._cancel_board_detection_countdown()
            self._detect_board_region_now()
            return
        self.detect_progress.configure(value=4 - self.detect_countdown)
        self.detect_button.configure(text=f"Fullscreen the site ? {self.detect_countdown}")
        self.status_var.set(
            f"{self.detect_countdown} seconds until capture. Press F11 to fullscreen the site."
        )
        self.detect_countdown_after = self.root.after(1000, self._tick_board_detection_countdown)

    def _cancel_board_detection_countdown(self) -> None:
        if self.detect_countdown_after is not None:
            try:
                self.root.after_cancel(self.detect_countdown_after)
            except tk.TclError:
                pass
            self.detect_countdown_after = None
        self.detect_countdown = 0
        if hasattr(self, "detect_button"):
            self.detect_button.configure(state="normal", text="Auto Detect Board")
        if hasattr(self, "detect_progress"):
            self.detect_progress.pack_forget()

    def _detect_board_region_now(self) -> None:
        rect = self.window_rect()
        if rect is None:
            messagebox.showinfo("Select Game Window", "Select the game window and restore it if minimized.")
            return
        image = self.grab(rect)
        try:
            detected = locate_board(image)
        except Exception:
            detected = None
        if detected is not None:
            region, _score = detected
            if self.adopt_board_region(image, region, automatic=True):
                self.start_tracking()
                return
        self.status_var.set(
            "Board was not detected automatically. Draw the board area in the preview."
        )
        scale = min(1.0, 1100 / image.width, 680 / image.height)
        preview = image.resize((int(image.width * scale), int(image.height * scale)))
        top = tk.Toplevel(self.root)
        top.title("Select Chess Board Area")
        top.attributes("-topmost", True)
        top.geometry(f"{preview.width}x{preview.height}+80+60")
        photo = ImageTk.PhotoImage(preview)
        canvas = tk.Canvas(top, width=preview.width, height=preview.height, highlightthickness=0, cursor="crosshair")
        canvas.pack()
        canvas.create_image(0, 0, anchor="nw", image=photo)
        canvas.image = photo
        origin = [0, 0]
        outline = [None]

        def down(event: tk.Event) -> None:
            origin[:] = [event.x, event.y]
            if outline[0]:
                canvas.delete(outline[0])
            outline[0] = canvas.create_rectangle(event.x, event.y, event.x, event.y, outline="#ffda57", width=3)

        def drag(event: tk.Event) -> None:
            if outline[0]:
                canvas.coords(outline[0], origin[0], origin[1], event.x, event.y)

        def release(event: tk.Event) -> None:
            ax, ay = origin
            bx, by = event.x, event.y
            left, top_y, right, bottom = min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)
            width, height = right - left, bottom - top_y
            if width < 120 or height < 120 or abs(width - height) / max(width, height) > 0.12:
                messagebox.showwarning("Invalid Area", "Select the complete 8?8 board. The area should be nearly square.", parent=top)
                return
            self.region = (round(left / scale), round(top_y / scale), round(right / scale), round(bottom / scale))
            self.hint = None
            self.suggestions = []
            self.uncertain_squares.clear()
            self.status_var.set("Edit the FEN if needed, then start tracking.")
            self.signature = None
            top.destroy()
            try:
                board, flipped, uncertain = recognize_board(image.crop(self.region))
                board.turn = chess.WHITE if self.turn_choice.get() == "White" else chess.BLACK
                self.board = board
                self.history_base_board = board.copy(stack=False)
                self.flipped.set(flipped)
                self.uncertain_squares = {self.screen_to_chess(row, col, self.flipped.get()) for row, col in uncertain}
                self.fen_var.set(self.board.fen())
                self.draw_board()
                self.status_var.set(f"Board read from image. {len(uncertain)} uncertain squares are outlined; click one to correct it.")
            except Exception as exc:
                self.status_var.set(f"Could not read the board: {exc}")

        canvas.bind("<Button-1>", down)
        canvas.bind("<B1-Motion>", drag)
        canvas.bind("<ButtonRelease-1>", release)
        top.bind("<Escape>", lambda _event: top.destroy())

    def turn_changed(self, _event: tk.Event | None = None) -> None:
        self.board.turn = chess.WHITE if self.turn_choice.get() == "White" else chess.BLACK
        self.board.clear_stack()
        self.history_base_board = self.board.copy(stack=False)
        self.fen_var.set(self.board.fen())
        if self.tracking:
            self.capture_baseline()

    def select_editor_square(self, event: tk.Event) -> None:
        row, col = int(event.y // self.cell), int(event.x // self.cell)
        if not (0 <= row < 8 and 0 <= col < 8):
            return
        self.selected_square = self.screen_to_chess(row, col, self.flipped.get())
        piece = self.board.piece_at(self.selected_square)
        if piece is None:
            self.piece_choice.set("Empty")
        else:
            color = "White" if piece.color else "Black"
            self.piece_choice.set(f"{color} {chess.piece_name(piece.piece_type).title()}")

    def apply_square_piece(self) -> None:
        if self.selected_square is None:
            self.status_var.set("Select a square on the map first.")
            return
        value = self.piece_choice.get()
        if value == "Empty":
            self.board.remove_piece_at(self.selected_square)
        else:
            color_name, type_name = value.split(" ", 1)
            piece_type = {"Pawn": chess.PAWN, "Knight": chess.KNIGHT, "Bishop": chess.BISHOP, "Rook": chess.ROOK, "Queen": chess.QUEEN, "King": chess.KING}[type_name]
            self.board.set_piece_at(self.selected_square, chess.Piece(piece_type, color_name == "White"))
        self.board.clear_stack()
        self.history_base_board = self.board.copy(stack=False)
        self.uncertain_squares.discard(self.selected_square)
        self.fen_var.set(self.board.fen())
        self.draw_board()
        if self.tracking:
            self.capture_baseline()

    def load_fen(self) -> None:
        try:
            board = chess.Board(self.fen_var.get().strip())
            if not board.is_valid():
                raise ValueError("Invalid chess position.")
        except ValueError as exc:
            messagebox.showerror("FEN is not valid", str(exc))
            return
        self.board = board
        self.history_base_board = board.copy(stack=False)
        self.uncertain_squares.clear()
        self.turn_choice.set("White" if board.turn == chess.WHITE else "Black")
        self.hint = None
        self.draw_board()
        if self.tracking:
            self.capture_baseline()

    def reset_board(self) -> None:
        """Return the coach to the initial position and clear capture state."""
        if self.tracking:
            self.stop_tracking()
        self._cancel_board_detection_countdown()
        self.board = chess.Board()
        self.history_base_board = self.board.copy()
        self.fen_var.set(self.board.fen())
        self.turn_choice.set("White")
        self.flipped.set(False)
        self.hint = None
        self.suggestions = []
        self.uncertain_squares.clear()
        self.selected_square = None
        self.piece_choice.set("Empty")
        self.region = None
        self.signature = None
        self.candidate = None
        self.stable_count = 0
        self.previous_move_squares.clear()
        self.draw_board()
        self.update_game_overlay()
        self.status_var.set("Board reset to the starting position. Detect the board again before tracking.")

    def tracking_position_error(self, board: chess.Board) -> str | None:
        self.correct_side_to_move(board)
        if (
            len(board.pieces(chess.KING, chess.WHITE)) != 1
            or len(board.pieces(chess.KING, chess.BLACK)) != 1
        ):
            return "Board is incomplete: exactly one white king and one black king are required. Correct uncertain pieces on the map."

        status = board.status()
        impossible = (
            chess.STATUS_NO_WHITE_KING
            | chess.STATUS_NO_BLACK_KING
            | chess.STATUS_TOO_MANY_KINGS
            | chess.STATUS_TOO_MANY_WHITE_PAWNS
            | chess.STATUS_TOO_MANY_BLACK_PAWNS
            | chess.STATUS_PAWNS_ON_BACKRANK
            | chess.STATUS_IMPOSSIBLE_CHECK
        )
        if status & impossible:
            return "The position is not valid chess. Correct uncertain squares on the map."
        self.fen_var.set(board.fen())
        return None

    def start_tracking(self) -> None:
        if self.tracking:
            return
        if self.selected_window() is None:
            messagebox.showinfo("Select Game Window", "Select the game window first.")
            return
        if self.region is None:
            self.select_board_region()
            if self.region is None:
                return
        if self.uncertain_squares:
            self.status_var.set("Correct uncertain squares on the map before starting.")
            return
        try:
            board = chess.Board(self.fen_var.get().strip())
        except ValueError as exc:
            messagebox.showerror("FEN is not valid", str(exc))
            return
        validation_error = self.tracking_position_error(board)
        if validation_error:
            self.status_var.set(validation_error)
            return
        self.board = board
        self.history_base_board = board.copy(stack=False)
        self.draw_board()
        if self.capture_baseline():
            self.tracking = True
            self.track_state_var.set("Tracking")
            self.track_button.configure(text="Stop Tracking", command=self.stop_tracking)
            self.status_var.set("Tracking is active; monitoring board moves.")
            user_color = chess.WHITE if self.coach_side.get() == "White" else chess.BLACK
            if self.board.turn == user_color:
                self.analyze_live()
            self.root.after(POLL_INTERVAL_MS, self.poll_screen)

    def stop_tracking(self) -> None:
        self.tracking = False
        if hasattr(self, "track_state_var"):
            self.track_state_var.set("Ready")
        self.candidate = None
        self.suggestions = []
        self.update_game_overlay()
        self.track_button.configure(text="Start Tracking", command=self.start_tracking)
        self.status_var.set("Tracking stopped.")
    def capture_baseline(self) -> bool:
        rect = self.window_rect()
        if rect is None or self.region is None:
            self.status_var.set("Game window or board area is not defined.")
            return False
        try:
            left, top_y, right, bottom = self.region
            image = self.grab((rect[0] + left, rect[1] + top_y, rect[0] + right, rect[1] + bottom))
            self.signature = self.make_signature(image)
            self.candidate = None
            self.stable_count = 0
            self.previous_move_squares.clear()
            return True
        except Exception as exc:
            self.status_var.set(f"Error capturing board: {exc}")
            return False

    @staticmethod
    def make_signature(image: Image.Image) -> np.ndarray:
        rgb = np.asarray(image.convert("RGB"))
        reduced = cv2.resize(rgb, (192, 192), interpolation=cv2.INTER_AREA)
        cells = reduced.reshape(8, 24, 8, 24, 3).transpose(0, 2, 1, 3, 4)
        edges = np.concatenate((
            cells[:, :, :2].reshape(8, 8, -1, 3),
            cells[:, :, -2:].reshape(8, 8, -1, 3),
            cells[:, :, :, :2].reshape(8, 8, -1, 3),
            cells[:, :, :, -2:].reshape(8, 8, -1, 3),
        ), axis=2)
        background = np.median(edges, axis=2).astype(np.int16)
        delta = cells.astype(np.int16) - background[:, :, None, None, :]
        distance = np.sqrt(np.sum(delta.astype(np.int32) ** 2, axis=-1))
        mask = distance > 42
        return mask[:, :, 2:22, 2:22].astype(np.uint8)

    @staticmethod
    def changed_squares(old: np.ndarray, new: np.ndarray) -> set[tuple[int, int]]:
        changed = set()
        for row in range(8):
            for col in range(8):
                diff = cv2.bitwise_xor(old[row, col], new[row, col])
                if float(diff.mean()) > 0.12:
                    changed.add((row, col))
        return changed

    @staticmethod
    def screen_to_chess(row: int, col: int, flipped: bool = False) -> int:
        return chess.square(7 - col if flipped else col, row if flipped else 7 - row)

    @staticmethod
    def is_geometric_castling(board: chess.Board, move: chess.Move) -> bool:
        """Recognize king-side/queen-side castling by geometry alone.

        This deliberately does not require castling rights because a board read
        from a screenshot has no move history. The resulting position is still
        checked against the observed four changed squares before it is accepted.
        """
        piece = board.piece_at(move.from_square)
        return bool(
            piece
            and piece.piece_type == chess.KING
            and chess.square_rank(move.from_square) == chess.square_rank(move.to_square)
            and abs(chess.square_file(move.to_square) - chess.square_file(move.from_square)) == 2
        )

    @classmethod
    def castling_candidates(cls, board: chess.Board) -> list[chess.Move]:
        """Return pseudo-castling moves even when the FEN rights field is empty."""
        rank = 0 if board.turn == chess.WHITE else 7
        king_from = chess.square(4, rank)
        if board.piece_at(king_from) != chess.Piece(chess.KING, board.turn):
            return []
        candidates: list[chess.Move] = []
        for king_to_file, rook_file, between_files in (
            (6, 7, (5, 6)),
            (2, 0, (1, 2, 3)),
        ):
            rook_square = chess.square(rook_file, rank)
            if board.piece_at(rook_square) != chess.Piece(chess.ROOK, board.turn):
                continue
            if any(board.piece_at(chess.square(file, rank)) is not None for file in between_files):
                continue
            candidates.append(chess.Move(king_from, chess.square(king_to_file, rank)))
        return candidates

    def expected_squares(
        self,
        move: chess.Move,
        board: chess.Board | None = None,
    ) -> set[tuple[int, int]]:
        board = self.board if board is None else board
        result = set()
        for square in (move.from_square, move.to_square):
            result.add(self.chess_to_screen(square))
        if board.is_en_passant(move):
            captured = chess.square(chess.square_file(move.to_square), chess.square_rank(move.from_square))
            result.add(self.chess_to_screen(captured))
        if self.is_geometric_castling(board, move) or board.is_castling(move):
            rank = chess.square_rank(move.from_square)
            rook_from = chess.square(7 if chess.square_file(move.to_square) > chess.square_file(move.from_square) else 0, rank)
            rook_to = chess.square(chess.square_file(move.to_square) - 1 if chess.square_file(move.to_square) > chess.square_file(move.from_square) else chess.square_file(move.to_square) + 1, rank)
            for square in (rook_from, rook_to):
                result.add(self.chess_to_screen(square))
        return result

    def chess_to_screen(self, square: int) -> tuple[int, int]:
        if self.flipped.get():
            return chess.square_rank(square), 7 - chess.square_file(square)
        return 7 - chess.square_rank(square), chess.square_file(square)

    def identify_move(self, changed: set[tuple[int, int]]) -> chess.Move | None:
        candidates: list[tuple[int, chess.Move]] = []
        for move in self.board.legal_moves:
            expected = self.expected_squares(move)
            # Require every square changed by a move, while tolerating one
            # noisy square from board animation or an overlay/highlight.
            if expected <= changed:
                extra = len(changed - expected)
                if extra <= 1:
                    candidates.append((extra, move))
        if not candidates:
            return None
        best_extra = min(extra for extra, _move in candidates)
        tied = [move for extra, move in candidates if extra == best_extra]
        routes = {(move.from_square, move.to_square) for move in tied}
        if len(routes) > 1:
            return None
        queen_promotion = next((move for move in tied if move.promotion == chess.QUEEN), None)
        return queen_promotion or tied[0]

    def identify_position_change(
        self,
        observed: chess.Board,
        uncertain_squares: set[int],
        changed: set[tuple[int, int]],
    ) -> tuple[bool, bool, chess.Move | None]:
        """Match a recognized screen position to the current board or one legal ply."""
        def matches(position: chess.Board) -> bool:
            return all(
                square in uncertain_squares
                or position.piece_at(square) == observed.piece_at(square)
                for square in chess.SQUARES
            )

        if matches(self.board):
            return True, self.board.turn, None

        # Prefer the recorded side to move, but recover if tracking began with
        # the wrong turn selected while the game was already in progress.
        for turn in (self.board.turn, not self.board.turn):
            position = self.board.copy(stack=False)
            position.turn = turn
            candidates: list[chess.Move] = []
            possible_moves = list(position.legal_moves)
            for castle in self.castling_candidates(position):
                if castle not in possible_moves:
                    possible_moves.append(castle)
            for move in possible_moves:
                after = position.copy(stack=False)
                after.push(move)
                if matches(after):
                    candidates.append(move)
            if not candidates:
                continue
            if len(candidates) > 1:
                visible = [
                    move for move in candidates
                    if self.expected_squares(move, position) <= changed
                ]
                if len(visible) == 1:
                    candidates = visible
            routes = {(move.from_square, move.to_square) for move in candidates}
            if len(routes) != 1:
                return False, turn, None
            promotion = next(
                (move for move in candidates if move.promotion == chess.QUEEN),
                None,
            )
            return False, turn, promotion or candidates[0]
        return False, self.board.turn, None

    def reacquire_board(self, rect: tuple[int, int, int, int]) -> bool:
        """Find the board again after a page refresh or an in-window layout change."""
        try:
            image = self.grab(rect)
            detected = locate_board(image)
        except Exception:
            return False
        if detected is None:
            return False
        region, _score = detected
        if not self.adopt_board_region(image, region, automatic=True):
            return False
        self.status_var.set(
            "Board found again after the page changed."
        )
        return True

    def poll_screen(self) -> None:
        if not self.tracking:
            return
        rect = self.window_rect()
        if rect is None or self.region is None:
            self.update_game_overlay()
            self.status_var.set("Game window is minimized or closed.")
            self.root.after(500, self.poll_screen)
            return
        try:
            left, top_y, right, bottom = self.region
            image = self.grab((rect[0] + left, rect[1] + top_y, rect[0] + right, rect[1] + bottom))
            current = self.make_signature(image)
            self.update_game_overlay()
            if self.candidate is None or float(np.mean(cv2.bitwise_xor(self.candidate, current))) > 0.004:
                self.candidate = current
                self.stable_count = 1
            else:
                self.stable_count += 1

            # Wait for a settled frame before classifying the full piece layout.
            if self.stable_count == SETTLED_FRAMES and self.signature is not None:
                changed = self.changed_squares(self.signature, current)
                if not changed:
                    # Ignore selection rings, clicks, and harmless UI changes.
                    self.signature = current
                    self.candidate = current
                    self.stable_count = 0
                else:
                    observed, observed_flipped, uncertain = recognize_board(image)
                    unknown = {
                        self.screen_to_chess(row, col, observed_flipped)
                        for row, col in uncertain
                    }
                    if len(unknown) > 10:
                        if self.reacquire_board(rect):
                            self.root.after(POLL_INTERVAL_MS, self.poll_screen)
                            return
                        self.status_var.set("This frame is uncertain. Check lighting and the complete board area.")
                        self.hint = None
                        self.suggestions = []
                        self.update_game_overlay()
                        self.draw_board()
                        self.signature = current
                        self.candidate = current
                        self.stable_count = 0
                    else:
                        same_position, detected_turn, move = self.identify_position_change(
                            observed, unknown, changed,
                        )
                        if same_position:
                            # The pieces did not move; only the screen appearance changed.
                            self.uncertain_squares = unknown
                            self.flipped.set(observed_flipped)
                            self.signature = current
                            self.candidate = current
                            self.stable_count = 0
                            self.draw_board()
                            self.update_game_overlay()
                        elif move is None:
                            if self.reacquire_board(rect):
                                self.root.after(POLL_INTERVAL_MS, self.poll_screen)
                                return
                            self.status_var.set("Detected board does not match a legal move. Check the turn, piece recognition, or board area.")
                            self.hint = None
                            self.suggestions = []
                            self.signature = current
                            self.candidate = current
                            self.stable_count = 0
                            self.draw_board()
                            self.update_game_overlay()
                        else:
                            self.uncertain_squares = unknown
                            self.flipped.set(observed_flipped)
                            move_squares = self.expected_squares(move)
                            self.board.turn = detected_turn
                            san = self.board.san(move)
                            self.board.push(move)
                            self.turn_choice.set("White" if self.board.turn == chess.WHITE else "Black")
                            self.fen_var.set(self.board.fen())
                            self.hint = None
                            self.suggestions = []
                            self.update_game_overlay()
                            self.signature = current
                            self.candidate = current
                            self.stable_count = 0
                            self.previous_move_squares = move_squares
                            self.draw_board()
                            self.status_var.set(f"Move detected: {san}")
                            user_color = chess.WHITE if self.coach_side.get() == "White" else chess.BLACK
                            if self.board.turn == user_color:
                                self.analyze_live()
                            else:
                                self.result.configure(text="Opponent move recorded. Waiting for your turn.", fg=MUTED)
            self.root.after(POLL_INTERVAL_MS, self.poll_screen)
        except Exception as exc:
            self.status_var.set(f"Error reading game window: {exc}")
            self.root.after(600, self.poll_screen)
    def analyze_live(self) -> None:
        if self.analysis_busy:
            return
        self.analysis_busy = True
        board = self.board.copy()
        fen = board.fen()
        engine_path = self.engine_path.get().strip()
        guidance_level = self.guidance_level.get()
        self.result.configure(text="engine is thinking.", fg=MUTED)

        def worker() -> None:
            try:
                moves = self.analyze_with_stockfish(board, engine_path, guidance_level)
                error = None
            except Exception as exc:
                moves, error = [], str(exc)

            def finish() -> None:
                self.analysis_busy = False
                if not self.tracking:
                    return
                if guidance_level != self.guidance_level.get():
                    user_color = chess.WHITE if self.coach_side.get() == "White" else chess.BLACK
                    if self.board.turn == user_color:
                        self.analyze_live()
                    return
                if fen != self.board.fen():
                    user_color = chess.WHITE if self.coach_side.get() == "White" else chess.BLACK
                    if self.board.turn == user_color:
                        self.analyze_live()
                    return
                if error:
                    self.result.configure(text=f"Stockfish error: {error}", fg="#ff9a8b")
                    return
                if not moves:
                    self.result.configure(text="No suggested move found.", fg=MUTED)
                    return
                lines = []
                for index, (move, score) in enumerate(moves, 1):
                    san = board.san(move)
                    score = score if board.turn == chess.WHITE else -score
                    route = f"{chess.square_name(move.from_square).upper()} → {chess.square_name(move.to_square).upper()}"
                    lines.append(f"{index}. {san} ({route})  {score / 100:+.2f}")
                self.hint = moves[0][0]
                self.suggestions = [move for move, _score in moves]
                self.result.configure(text="Suggested move\n" + "\n".join(lines), fg=GREEN)
                self.draw_board()
                self.update_game_overlay()

            if not self.closing:
                self.root.after(0, finish)

        threading.Thread(target=worker, daemon=True).start()

    def guidance_changed(self, _event: object = None) -> None:
        if not self.tracking:
            return
        user_color = chess.WHITE if self.coach_side.get() == "White" else chess.BLACK
        if self.board.turn == user_color:
            self.analyze_live()

    def draw_board(self) -> None:
        self.canvas.delete("all")
        for row in range(8):
            for col in range(8):
                square = self.screen_to_chess(row, col, self.flipped.get())
                x0, y0 = col * self.cell, row * self.cell
                fill = LIGHT if (row + col) % 2 == 0 else DARK
                if self.hint and square == self.hint.from_square:
                    fill = "#e6c85c"
                elif self.hint and square == self.hint.to_square:
                    fill = "#baca44"
                self.canvas.create_rectangle(x0, y0, x0 + self.cell, y0 + self.cell, fill=fill, outline="")
                piece = self.board.piece_at(square)
                if piece:
                    self.canvas.create_text(x0 + self.cell / 2, y0 + self.cell / 2, text=GLYPHS[(piece.color, piece.piece_type)], font=("Segoe UI Symbol", 42), fill="#171b1f" if piece.color == chess.BLACK else "#fffdf6")
                if square in self.uncertain_squares:
                    if piece is None:
                        self.canvas.create_text(
                            x0 + self.cell / 2, y0 + self.cell / 2, text="?",
                            font=("Segoe UI", 34, "bold"), fill="#9a5929",
                        )
                    inset = 3
                    self.canvas.create_rectangle(
                        x0 + inset, y0 + inset, x0 + self.cell - inset, y0 + self.cell - inset,
                        outline="#d38c47", width=2,
                    )
        if self.hint:
            row1, col1 = self.chess_to_screen(self.hint.from_square)
            row2, col2 = self.chess_to_screen(self.hint.to_square)
            x1, y1 = (col1 + 0.5) * self.cell, (row1 + 0.5) * self.cell
            x2, y2 = (col2 + 0.5) * self.cell, (row2 + 0.5) * self.cell
            self.canvas.create_line(x1, y1, x2, y2, fill="#e6b94f", width=7, arrow=tk.LAST, arrowshape=(17, 20, 8))
        if hasattr(self, "turn_label"):
            turn = "White" if self.board.turn == chess.WHITE else "Black"
            state = "Check" if self.board.is_check() else "Ready"
            self.turn_label.configure(text=f"Turn: {turn}  |  {state}")
        self.update_history()

    def update_history(self) -> None:
        if not hasattr(self, "history"):
            return
        moves = list(self.board.move_stack)
        if not moves:
            self.history.configure(text="No moves recorded yet.")
            return
        position = self.history_base_board.copy(stack=False)
        rows: list[str] = []
        index = 0
        while index < len(moves):
            move_number = position.fullmove_number
            if position.turn == chess.WHITE:
                white_san = position.san(moves[index])
                position.push(moves[index])
                index += 1
                line = f"{move_number}. {white_san}"
                if index < len(moves) and position.turn == chess.BLACK:
                    black_san = position.san(moves[index])
                    position.push(moves[index])
                    index += 1
                    line += f"  {black_san}"
            else:
                black_san = position.san(moves[index])
                position.push(moves[index])
                index += 1
                line = f"{move_number}... {black_san}"
            rows.append(line)
        self.history.configure(text="\n".join(rows[-6:]))



    def create_game_overlay(self) -> None:
        """Create a transparent, click-through layer over the selected board."""
        self.overlay = tk.Toplevel(self.root)
        self.overlay.withdraw()
        self.overlay.overrideredirect(True)
        self.overlay.attributes("-topmost", True)
        self.overlay.configure(bg="#010101")
        try:
            self.overlay.attributes("-transparentcolor", "#010101")
        except tk.TclError:
            pass
        self.overlay_canvas = tk.Canvas(self.overlay, bg="#010101", highlightthickness=0, bd=0)
        self.overlay_canvas.pack(fill="both", expand=True)
        self.overlay.update_idletasks()
        self.apply_overlay_window_styles()

    def apply_overlay_window_styles(self) -> int | None:
        """Make the top-level arrow window transparent to mouse input and focus."""
        try:
            user32 = ctypes.windll.user32
            get_ancestor = user32.GetAncestor
            get_ancestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            get_ancestor.restype = ctypes.c_void_p
            child_hwnd = self.overlay.winfo_id()
            root_hwnd = get_ancestor(ctypes.c_void_p(child_hwnd), 2) or child_hwnd

            user32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
            user32.GetWindowLongW.restype = ctypes.c_long
            user32.SetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
            user32.SetWindowLongW.restype = ctypes.c_long
            user32.SetWindowPos.argtypes = [
                ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, ctypes.c_int, ctypes.c_uint,
            ]
            user32.SetWindowPos.restype = ctypes.c_bool
            exstyle = user32.GetWindowLongW(ctypes.c_void_p(root_hwnd), -20)
            # WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW |
            # WS_EX_NOACTIVATE: display arrows while passing clicks through.
            user32.SetWindowLongW(
                ctypes.c_void_p(root_hwnd), -20,
                exstyle | 0x00080000 | 0x00000020 | 0x00000080 | 0x08000000,
            )
            if not (user32.GetWindowLongW(ctypes.c_void_p(root_hwnd), -20) & 0x00000020):
                return None
            user32.SetWindowDisplayAffinity.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            user32.SetWindowDisplayAffinity.restype = ctypes.c_bool
            if not user32.SetWindowDisplayAffinity(ctypes.c_void_p(root_hwnd), 0x00000011):
                return None
            return int(root_hwnd)
        except Exception:
            return None

    def update_game_overlay(self) -> None:
        if not hasattr(self, "overlay"):
            return
        rect = self.window_rect()
        if not self.tracking or rect is None or self.region is None or not self.suggestions:
            self.overlay.withdraw()
            self.overlay_state = None
            return
        left, top_y, right, bottom = self.region
        x, y = rect[0] + left, rect[1] + top_y
        width, height = right - left, bottom - top_y
        if width <= 0 or height <= 0:
            self.overlay.withdraw()
            self.overlay_state = None
            return
        state = (x, y, width, height, tuple(move.uci() for move in self.suggestions[:3]), self.flipped.get())
        if state == self.overlay_state and self.overlay.state() != "withdrawn":
            return
        self.overlay.geometry(f"{width}x{height}+{x}+{y}")
        self.overlay_canvas.configure(width=width, height=height)
        self.overlay_canvas.delete("all")
        colors = ("#ffe04b", "#38bdf8", "#fb7185")
        for index, move in enumerate(self.suggestions[:3]):
            row1, col1 = self.chess_to_screen(move.from_square)
            row2, col2 = self.chess_to_screen(move.to_square)
            cell_w, cell_h = width / 8, height / 8
            x1, y1 = (col1 + 0.5) * cell_w, (row1 + 0.5) * cell_h
            x2, y2 = (col2 + 0.5) * cell_w, (row2 + 0.5) * cell_h
            color = colors[index]
            self.overlay_canvas.create_line(x1, y1, x2, y2, fill=color, width=max(5, int(min(cell_w, cell_h) * 0.09)), arrow=tk.LAST, arrowshape=(18, 22, 9), capstyle=tk.ROUND)
            self.overlay_canvas.create_oval(x1 - 12, y1 - 12, x1 + 12, y1 + 12, fill=color, outline="")
            self.overlay_canvas.create_text(x1, y1, text=str(index + 1), fill="#18212b", font=("Segoe UI", 11, "bold"))
        self.overlay.deiconify()
        hwnd = self.apply_overlay_window_styles()
        if hwnd is None:
            # Never leave an input-blocking overlay above the live game.
            self.overlay.withdraw()
            self.overlay_state = None
            self.status_var.set("Click-through arrows could not be enabled; arrows were hidden to keep the game interactive.")
            return
        try:
            user32 = ctypes.windll.user32
            set_window_pos = user32.SetWindowPos
            set_window_pos.argtypes = [
                ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, ctypes.c_int, ctypes.c_uint,
            ]
            set_window_pos.restype = ctypes.c_bool
            if not set_window_pos(
                ctypes.c_void_p(hwnd), ctypes.c_void_p(-1),
                x, y, width, height, 0x0010 | 0x0040 | 0x0020,
            ):
                raise OSError("Could not position the click-through arrow window")
        except Exception:
            self.overlay.withdraw()
            self.overlay_state = None
            return
        self.overlay_state = state

def main() -> None:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass
    root = tk.Tk()
    ScreenCoachApp(root)
    root.mainloop()
