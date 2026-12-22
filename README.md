# AutoChess

AutoChess is a Windows desktop chess-coaching application. It watches a chessboard inside a selected desktop window, reconstructs the position, and uses Stockfish to show suggested moves on a companion board and as arrows over the game window.

The project is distributed with its Python source code. See [Open source and licenses](#open-source-and-licenses) for the current project-license status and the separate Stockfish license.

## Features

- Select a visible Windows application window for board capture.
- Automatically find a chessboard in that window. Auto-detection gives you four seconds to maximize the game first.
- Track board changes while you play, including castling.
- Show up to three Stockfish suggestions and draw arrows over the game board.
- Choose a coaching side and a guidance level: `ELO Max`, `ELO 1000`, `ELO 800`, or `ELO 600`.
- Correct a square manually when the vision system is uncertain.
- Load a position from FEN or use **Reset Board** to return to the standard starting position.

## Requirements

### To run the packaged application

- Windows 10 or Windows 11, 64-bit.
- `autochess.exe`.
- stock fish engine, download from https://github.com/official-stockfish/Stockfish/releases/tag/sf_19
The current one-file `autochess.exe` build embeds the board-recognition assets and Stockfish. It can run without a separate Python installation or external `stockfish` folder. If you use a different build that does not include the engine, download the Windows Stockfish distribution and keep its `stockfish` directory beside `autochess.exe` as described below.

### To run from source

- Windows 10 or Windows 11, 64-bit.
- Python 3.10 or newer.
- The Python packages listed in `requirements.txt`.
- A Windows Stockfish executable in the `stockfish` directory beside `main.py`.

AutoChess uses Windows window-capture APIs and is intended for Windows. The source-run instructions below use PowerShell.

## Project layout

```text
autochess/
├── assets/
│   ├── piece_reference.png
│   └── piece_templates.npz
├── stockfish/
│   ├── stockfish-windows-x86-64-universal.exe
│   ├── Copying.txt
│   └── ... Stockfish distribution files
├── main.py
├── screen_app.py
├── board_vision.py
├── requirements.txt
├── build.txt
├── !START.bat
└── autochess.exe            # optional packaged application
```

Keep `assets` beside the application files. Board recognition uses the piece reference and template archive stored there.

## Download and place Stockfish

When running from source, place the Windows Stockfish distribution in a folder named `stockfish` at the project root. AutoChess looks for this exact executable path by default:

```text
stockfish/stockfish-windows-x86-64-universal.exe
```

For example, if the project is at `D:\Projects\autochess`, the executable should be at:

```text
D:\Projects\autochess\stockfish\stockfish-windows-x86-64-universal.exe
```

Keep the Stockfish distribution's `Copying.txt` file with the executable. If the executable has a different filename or is stored elsewhere, start AutoChess and use **Browse...** to select it.

Download Stockfish from its official project release page. Choose a Windows build compatible with your computer. AutoChess communicates with Stockfish through the UCI chess-engine protocol.

## Run the packaged application

1. Extract or copy the project so `autochess.exe` and `assets` are together.
2. If your build needs an external engine, also put the downloaded `stockfish` folder beside them.
3. Double-click `autochess.exe`.
4. If Windows asks whether to allow the app to run, check that you trust the copy you downloaded before continuing.

The packaged build does not require a separate Python installation. To start the source version instead, follow the next section.

## Run from source

Open PowerShell in the project directory. Create and activate a virtual environment, then install the dependencies:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Make sure the Stockfish executable is at `stockfish\stockfish-windows-x86-64-universal.exe`, then start the app:

```powershell
python main.py
```

You can also double-click `!START.bat` after Python and the requirements are installed. If the PowerShell execution policy prevents virtual-environment activation, you can run the interpreter directly:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

## First-time walkthrough

1. Open your chess game in a desktop application or browser.
2. In AutoChess, choose that application from **Game window**. Use **Refresh** if it is not listed yet.
3. Click **Auto Detect Board**. You have four seconds to maximize the game window; press `F11` if you want browser fullscreen. AutoChess then looks for the board and starts tracking automatically.
4. Set **Coach for** to the side you want help with. Set **Guidance level** to the kind of suggestions you want, from `ELO Max` to `ELO 600`.
5. When it is your turn, AutoChess analyzes the position and displays a suggested move. The arrows show the recommended routes on the detected game board.
6. Keep playing in the original game window. AutoChess observes the board and refreshes its guidance after moves.

You can also use **Start Tracking** after selecting or detecting a board. If automatic detection cannot find the board, draw a square around the complete 8×8 board in the preview window.

## Correcting a detected position

The companion map shows the position AutoChess read from the game. If a square is marked as uncertain:

1. Click the square on the companion map.
2. Choose the correct piece (or **Empty**) from the piece list.
3. Click **Apply**.
4. Start tracking once the position is correct.

Use **Load FEN** to load a position from a FEN string. **Reset Board** stops tracking, restores the standard starting position, and clears the selected board area. Run board detection again before tracking.

## Build the Windows executable

The file `build.txt` contains the current PyInstaller command. From the project root, install the requirements and PyInstaller if needed, then run:

```powershell
python -m pip install -r requirements.txt
python -m pip install pyinstaller
python -m PyInstaller --noconfirm --clean --onefile --windowed --name autochess --distpath . --workpath build\pyinstaller --specpath build --add-data '..\assets:assets' --add-binary '..\stockfish\stockfish-windows-x86-64-universal.exe:stockfish' --add-data '..\stockfish\Copying.txt:stockfish' main.py
```

Run the command from the project root with `assets` and `stockfish` beside `main.py`, as shown in the project layout. The `build` directory is used as the spec directory, so the `..\assets` and `..\stockfish` paths in the recorded command resolve to those project-root folders. PyInstaller writes `autochess.exe` into the project root.

The command embeds the Stockfish executable and its GPL notice in the one-file build. Keep the corresponding license and redistribution obligations in mind when sharing that executable.

## Troubleshooting

### No game window appears in the list

Open the game window, make sure it is not minimized, then click **Refresh**. Select the game window from the list before starting detection.

### Automatic detection does not find the board

Use a clear, fully visible board with all 64 squares inside the game window. Click **Auto Detect Board** again and maximize the game during the four-second countdown. If needed, draw the board area manually in the preview.

### The detected orientation is wrong

Use **Black at Bottom** to flip the map. Check that the board area covers the board itself and not surrounding controls or coordinate labels.

### Stockfish cannot start or the app reports an engine error

For source runs, confirm that this file exists:

```text
stockfish/stockfish-windows-x86-64-universal.exe
```

If you have another Stockfish build, click **Browse...** and select its `.exe`. Keep the engine and its `Copying.txt` license file together. A build for another operating system or processor architecture will not run on Windows.

### Suggested moves stop updating

Confirm that tracking is active and the selected game window is still open and visible. If the page was refreshed or the board moved, run **Auto Detect Board** again. If the position is wrong, correct the map or load the right FEN before tracking.

## Open source and licenses

AutoChess's Python source files are included in this project so the implementation can be inspected and developed. **There is currently no root `LICENSE` file for AutoChess.** Source availability alone does not define permission to redistribute or publish modified copies. Add a project license before presenting AutoChess as formally licensed open-source software or redistributing source changes.

Stockfish is a separate project distributed under the GNU General Public License, version 3. Its license notice is included as `stockfish/Copying.txt`. The Stockfish license applies to Stockfish and to the ways it is redistributed; it does not automatically license AutoChess's own source code. Review the included notices before distributing a package containing Stockfish.

Python dependencies are maintained by their respective projects and have their own licenses. Refer to those projects for their terms.

## Notes

- AutoChess reads the pixels in a selected desktop window. It does not need a browser extension.
- Board recognition depends on the visible board being clear and unobstructed. Manually correct uncertain squares when needed.
- Move arrows are guidance overlays; the user makes moves in the chess application.
