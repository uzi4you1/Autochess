"""AutoChess desktop entry point."""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk
import os
import shutil
import threading
from pathlib import Path

import chess
import chess.engine



LIGHT = "#f0d9b5"
DARK = "#779556"
SELECTED = "#f7ec61"
TARGET = "#baca44"
PANEL = "#18212b"
TEXT = "#e8edf2"
MUTED = "#9eabb8"
ACCENT = "#79c7a5"
PIECE_UNICODE = {
    (chess.WHITE, chess.KING): "♔", (chess.WHITE, chess.QUEEN): "♕",
    (chess.WHITE, chess.ROOK): "♖", (chess.WHITE, chess.BISHOP): "♗",
    (chess.WHITE, chess.KNIGHT): "♘", (chess.WHITE, chess.PAWN): "♙",
    (chess.BLACK, chess.KING): "♚", (chess.BLACK, chess.QUEEN): "♛",
    (chess.BLACK, chess.ROOK): "♜", (chess.BLACK, chess.BISHOP): "♝",
    (chess.BLACK, chess.KNIGHT): "♞", (chess.BLACK, chess.PAWN): "♟",
}
VALUES = {
    chess.PAWN: 100, chess.KNIGHT: 320, chess.BISHOP: 335,
    chess.ROOK: 500, chess.QUEEN: 900, chess.KING: 0,
}


def evaluate(board: chess.Board) -> int:
    """Small built-in evaluator, returning a score from White's perspective."""
    if board.is_checkmate():
        return -100_000 if board.turn == chess.WHITE else 100_000
    if board.is_game_over(claim_draw=True):
        return 0

    score = 0
    for square, piece in board.piece_map().items():
        sign = 1 if piece.color == chess.WHITE else -1
        file_index = chess.square_file(square)
        rank_index = chess.square_rank(square)
        advance = rank_index if piece.color else 7 - rank_index
        center_distance = abs(3.5 - file_index) + abs(3.5 - rank_index)
        positional = 0
        if piece.piece_type == chess.PAWN:
            positional = advance * 7 - int(abs(3.5 - file_index) * 2)
        elif piece.piece_type in (chess.KNIGHT, chess.BISHOP):
            positional = int((7 - center_distance) * 4)
        elif piece.piece_type == chess.QUEEN:
            positional = int((7 - center_distance) * 1)
        score += sign * (VALUES[piece.piece_type] + positional)

    # A small check bonus helps the search distinguish forcing moves.
    if board.is_check():
        score += -18 if board.turn == chess.WHITE else 18
    return score


def move_order_key(board: chess.Board, move: chess.Move) -> int:
    if board.is_capture(move):
        victim = board.piece_at(move.to_square)
        attacker = board.piece_at(move.from_square)
        return 10_000 + 10 * VALUES[victim.piece_type if victim else chess.PAWN] - VALUES[attacker.piece_type if attacker else chess.PAWN]
    if move.promotion:
        return 9_000 + VALUES[move.promotion]
    return 0


def search(board: chess.Board, depth: int, alpha: int, beta: int) -> int:
    """Alpha-beta minimax in centipawns; depth is intentionally modest for responsiveness."""
    if depth == 0 or board.is_game_over(claim_draw=True):
        return evaluate(board)

    maximizing = board.turn == chess.WHITE
    best = -1_000_000 if maximizing else 1_000_000
    moves = sorted(board.legal_moves, key=lambda move: move_order_key(board, move), reverse=True)
    for move in moves:
        board.push(move)
        value = search(board, depth - 1, alpha, beta)
        board.pop()
        if maximizing:
            best = max(best, value)
            alpha = max(alpha, best)
        else:
            best = min(best, value)
            beta = min(beta, best)
        if beta <= alpha:
            break
    return best


def analyze(board: chess.Board, depth: int = 3) -> list[tuple[chess.Move, int]]:
    moves = sorted(board.legal_moves, key=lambda move: move_order_key(board, move), reverse=True)
    scored: list[tuple[chess.Move, int]] = []
    for move in moves:
        board.push(move)
        score = search(board, depth - 1, -1_000_000, 1_000_000)
        board.pop()
        scored.append((move, score))
    scored.sort(key=lambda item: item[1], reverse=board.turn == chess.WHITE)
    return scored[:3]


def stockfish_path() -> str | None:
    configured = os.environ.get("AUTOCHESS_STOCKFISH")
    candidates = [configured] if configured else []
    candidates.extend([
        str(Path(__file__).with_name("stockfish.exe")),
        str(Path(__file__).parent / "engine" / "stockfish.exe"),
        str(Path(__file__).with_name("stockfish")),
        shutil.which("stockfish") or "",
        shutil.which("stockfish.exe") or "",
    ])
    return next((path for path in candidates if path and Path(path).is_file()), None)


def analyze_position(board: chess.Board) -> tuple[list[tuple[chess.Move, int]], str]:
    """Use Stockfish when installed; otherwise label the built-in estimate clearly."""
    engine_path = stockfish_path()
    if engine_path:
        engine = chess.engine.SimpleEngine.popen_uci(engine_path)
        try:
            infos = engine.analyse(board, chess.engine.Limit(time=1.2), multipv=3)
            if isinstance(infos, dict):
                infos = [infos]
            results = []
            for info in infos:
                pv = info.get("pv", [])
                if pv:
                    score = info["score"].white().score(mate_score=100_000)
                    results.append((pv[0], score or 0))
            if results:
                return results, "Stockfish"
        finally:
            engine.quit()
    return analyze(board, depth=3), "Built-in analysis (Stockfish not installed)"


class AutoChessApp:
    def __init__(self, root: tk.Tk, store: PositionStore) -> None:
        self.root = root
        self.store = store
        self.last_live_fen = ""
        self.analysis_running = False
        self.board = chess.Board()
        self.selected: chess.Square | None = None
        self.legal_targets: set[chess.Square] = set()
        self.hint_move: chess.Move | None = None
        self.cell = 68
        self.size = self.cell * 8
        self.root.title("AutoChess | Chess Practice Coach")
        self.root.configure(bg=PANEL)
        self.root.minsize(780, 650)
        screen_x = max(0, self.root.winfo_screenwidth() - 950)
        self.root.geometry(f"930x700+{screen_x}+60")

        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TButton", font=("Segoe UI", 10), padding=(12, 8))

        outer = tk.Frame(root, bg=PANEL, padx=22, pady=18)
        outer.pack(fill="both", expand=True)
        header = tk.Frame(outer, bg=PANEL)
        header.pack(fill="x", pady=(0, 12))
        self.connection_label = tk.Label(outer, text="Searching for a game window...", font=("Segoe UI", 9), fg=MUTED, bg=PANEL, anchor="e")
        self.connection_label.pack(fill="x", pady=(0, 8))
        tk.Label(header, text="AutoChess", font=("Segoe UI", 23, "bold"), fg=TEXT, bg=PANEL).pack(side="left")
        tk.Label(header, text="Practice and position analysis", font=("Segoe UI", 11), fg=MUTED, bg=PANEL).pack(side="right", pady=(10, 0))

        content = tk.Frame(outer, bg=PANEL)
        content.pack(fill="both", expand=True)
        board_wrap = tk.Frame(content, bg=PANEL)
        board_wrap.pack(side="left", anchor="n")
        self.canvas = tk.Canvas(board_wrap, width=self.size, height=self.size, highlightthickness=0, bg=PANEL)
        self.canvas.pack()
        self.canvas.bind("<Button-1>", self.on_board_click)
        self.turn_label = tk.Label(board_wrap, text="", font=("Segoe UI", 10), fg=MUTED, bg=PANEL, anchor="w")
        self.turn_label.pack(fill="x", pady=(8, 0))

        side = tk.Frame(content, bg=PANEL, padx=22, width=300)
        side.pack(side="left", fill="both", expand=True)
        side.pack_propagate(False)
        tk.Label(side, text="Game State", font=("Segoe UI", 14, "bold"), fg=TEXT, bg=PANEL, anchor="w").pack(fill="x")
        tk.Label(side, text="Manual FEN", font=("Segoe UI", 9), fg=MUTED, bg=PANEL, anchor="w", justify="left", wraplength=265).pack(fill="x", pady=(5, 9))

        self.fen_var = tk.StringVar(value=self.board.fen())
        self.fen_entry = tk.Entry(side, textvariable=self.fen_var, font=("Consolas", 9), bg="#26323e", fg=TEXT, insertbackground=TEXT, relief="flat")
        self.fen_entry.pack(fill="x", ipady=8, pady=(0, 8))
        row = tk.Frame(side, bg=PANEL)
        row.pack(fill="x")
        ttk.Button(row, text="Load FEN", command=self.load_fen).pack(side="left", padx=(0, 6))
        ttk.Button(row, text="Reset Board", command=self.new_game).pack(side="left")

        self.analyze_button = ttk.Button(side, text="Analyze", command=self.run_analysis)
        self.analyze_button.pack(fill="x", pady=(16, 12))
        tk.Frame(side, bg="#34424f", height=1).pack(fill="x", pady=(0, 12))
        tk.Label(side, text="Suggestions", font=("Segoe UI", 13, "bold"), fg=TEXT, bg=PANEL, anchor="w").pack(fill="x")
        self.result = tk.Label(side, text="Click Analyze to get suggestions.", font=("Segoe UI", 11), fg=ACCENT, bg=PANEL, anchor="nw", justify="left", wraplength=260)
        self.result.pack(fill="x", pady=(10, 10))
        tk.Label(side, text="Move History", font=("Segoe UI", 11, "bold"), fg=TEXT, bg=PANEL, anchor="w").pack(fill="x", pady=(4, 5))
        self.history = tk.Label(side, text="", font=("Consolas", 10), fg=MUTED, bg=PANEL, anchor="ne", justify="right")
        self.history.pack(fill="x")
        tk.Label(side, text="Yellow arrow = best / blue = second / red = third", font=("Segoe UI", 8), fg=MUTED, bg=PANEL, anchor="w", justify="left", wraplength=260).pack(side="bottom", fill="x", pady=(10, 0))
        self.redraw()
        self.root.after(500, self.poll_live_position)

    def poll_live_position(self) -> None:
        state = self.store.snapshot()
        if state["connected"]:
            history_state = "Complete move history" if state.get("complete") else "Castling rights unknown"
            self.connection_label.configure(text=f"Live connection ? {state['site']} ? {history_state}", fg=ACCENT if state.get("complete") else "#ffbd69")
            fen = state["fen"]
            if fen and fen != self.last_live_fen:
                try:
                    board = chess.Board(fen)
                    if board.is_valid():
                        self.last_live_fen = fen
                        self.board = board
                        self.selected = None
                        self.legal_targets.clear()
                        self.hint_move = None
                        self.redraw()
                        self.run_analysis(automatic=True)
                except ValueError:
                    self.connection_label.configure(text="Board found; the piece position is incomplete.", fg="#ffbd69")
        else:
            self.connection_label.configure(text="Waiting for a game window...", fg=MUTED)
        self.root.after(500, self.poll_live_position)

    def redraw(self) -> None:
        self.canvas.delete("all")
        for rank in range(8):
            for file_index in range(8):
                square = chess.square(file_index, 7 - rank)
                color = LIGHT if (file_index + rank) % 2 == 0 else DARK
                if square == self.selected:
                    color = SELECTED
                elif square in self.legal_targets:
                    color = TARGET
                x0, y0 = file_index * self.cell, rank * self.cell
                self.canvas.create_rectangle(x0, y0, x0 + self.cell, y0 + self.cell, fill=color, outline="")
                piece = self.board.piece_at(square)
                if piece:
                    self.canvas.create_text(x0 + self.cell / 2, y0 + self.cell / 2, text=PIECE_UNICODE[(piece.color, piece.piece_type)], font=("Segoe UI Symbol", 43), fill="#171b1f" if piece.color == chess.BLACK else "#fffdf6")
        if self.hint_move:
            source_file, source_rank = chess.square_file(self.hint_move.from_square), chess.square_rank(self.hint_move.from_square)
            target_file, target_rank = chess.square_file(self.hint_move.to_square), chess.square_rank(self.hint_move.to_square)
            x1, y1 = (source_file + 0.5) * self.cell, (7 - source_rank + 0.5) * self.cell
            x2, y2 = (target_file + 0.5) * self.cell, (7 - target_rank + 0.5) * self.cell
            self.canvas.create_line(x1, y1, x2, y2, fill="#e6b94f", width=8, arrow=tk.LAST, arrowshape=(18, 22, 8), stipple="gray50")
        self.turn_label.configure(text=f"Turn: {'White' if self.board.turn else 'Black'}  |  {'Check' if self.board.is_check() else 'Ready'}")
        self.fen_var.set(self.board.fen())
        self.update_history()

    def update_history(self) -> None:
        temp = chess.Board()
        rows: list[str] = []
        for index in range(0, len(self.board.move_stack), 2):
            white = temp.san(self.board.move_stack[index])
            temp.push(self.board.move_stack[index])
            black = ""
            if index + 1 < len(self.board.move_stack):
                black = temp.san(self.board.move_stack[index + 1])
                temp.push(self.board.move_stack[index + 1])
            rows.append(f"{index // 2 + 1}. {white}  {black}")
        self.history.configure(text="\n".join(rows[-8:]) if rows else "No moves recorded yet.")

    def on_board_click(self, event: tk.Event) -> None:
        file_index, rank_from_top = int(event.x // self.cell), int(event.y // self.cell)
        if not (0 <= file_index < 8 and 0 <= rank_from_top < 8):
            return
        square = chess.square(file_index, 7 - rank_from_top)
        if self.selected is not None and square in self.legal_targets:
            piece = self.board.piece_at(self.selected)
            promotion = chess.QUEEN if piece and piece.piece_type == chess.PAWN and chess.square_rank(square) in (0, 7) else None
            move = chess.Move(self.selected, square, promotion=promotion)
            if move in self.board.legal_moves:
                self.board.push(move)
            self.selected = None
            self.legal_targets.clear()
            self.hint_move = None
        else:
            piece = self.board.piece_at(square)
            if piece and piece.color == self.board.turn:
                self.selected = square
                self.legal_targets = {move.to_square for move in self.board.legal_moves if move.from_square == square}
            else:
                self.selected = None
                self.legal_targets.clear()
        self.result.configure(text="Click Analyze to get suggestions.")
        self.redraw()

    def load_fen(self) -> None:
        try:
            board = chess.Board(self.fen_var.get().strip())
            if not board.is_valid():
                raise ValueError("The piece position is invalid.")
        except (ValueError, IndexError) as exc:
            messagebox.showerror("Invalid FEN", f"This position cannot be loaded.\n{exc}", parent=self.root)
            return
        self.board = board
        self.selected = None
        self.legal_targets.clear()
        self.hint_move = None
        self.result.configure(text="Click Analyze to get suggestions.")
        self.redraw()

    def new_game(self) -> None:
        self.board = chess.Board()
        self.selected = None
        self.legal_targets.clear()
        self.hint_move = None
        self.result.configure(text="Click Analyze to get suggestions.")
        self.redraw()

    def run_analysis(self, automatic: bool = False) -> None:
        if self.analysis_running:
            return
        if self.board.is_game_over(claim_draw=True):
            self.result.configure(text=f"Game over: {self.board.result(claim_draw=True)}")
            return
        board = self.board.copy()
        fen = board.fen()
        self.analysis_running = True
        self.analyze_button.configure(state="disabled")
        self.result.configure(text="Analyzing position...", fg=MUTED)

        def worker() -> None:
            try:
                suggestions, engine_name = analyze_position(board)
                error = None
            except Exception as exc:
                suggestions, engine_name, error = [], "", str(exc)

            def show_result() -> None:
                self.analysis_running = False
                self.analyze_button.configure(state="normal")
                if fen != self.board.fen():
                    self.root.after(0, self.run_analysis, automatic)
                    return
                if error:
                    self.result.configure(text=f"Analysis failed: {error}", fg="#ff9a8b")
                    return
                if not suggestions:
                    self.result.configure(text="No legal move found.", fg=ACCENT)
                    return
                lines = []
                for number, (move, score) in enumerate(suggestions, 1):
                    san = self.board.san(move)
                    side_score = score if self.board.turn == chess.WHITE else -score
                    route = f"{chess.square_name(move.from_square).upper()} → {chess.square_name(move.to_square).upper()}"
                    lines.append(f"{number}.  {san}  ({route})    {side_score / 100:+.2f}")
                self.hint_move = suggestions[0][0]
                self.redraw()
                prefix = "Live suggestion\n" if automatic else "Suggested moves\n"
                self.result.configure(text=prefix + engine_name + "\n\n" + "\n".join(lines), fg=ACCENT)

            self.root.after(0, show_result)

        threading.Thread(target=worker, daemon=True).start()


def main() -> None:
    from screen_app import ScreenCoachApp

    root = tk.Tk()
    ScreenCoachApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
