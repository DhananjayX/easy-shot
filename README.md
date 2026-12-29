# easy-shot

A ZoomIt-style zoom, draw and screenshot tool for Linux (X11).

    ./run.sh

The first run installs the dependencies into `.venv`. The program then sits in the system tray.

| Shortcut | Action |
|---|---|
| Ctrl+1 | Zoom. Wheel or Up/Down changes the level; click to start drawing |
| Ctrl+2 | Draw on the screen |
| Ctrl+3 | Break timer. Wheel or Up/Down changes the minutes |
| Ctrl+6 | Drag an area to copy it to the clipboard (Enter = whole screen) |
| Ctrl+Shift+6 | Same, but save to `Pictures/easy-shot` |

Esc, a right click, or pressing the shortcut again leaves a mode.
Ctrl+6 also works while drawing, so you can capture your notes.

## While drawing

| Input | Action |
|---|---|
| Drag | Freehand |
| Shift + drag | Straight line |
| Ctrl + drag | Rectangle |
| Tab + drag | Ellipse |
| Ctrl+Shift + drag | Arrow |
| R G B O Y P | Red, green, blue, orange, yellow, pink |
| Shift + colour | Highlighter in that colour |
| Wheel or Up/Down | Pen width (text size while typing) |
| T | Type text at the cursor; Esc or a click finishes |
| W / K | Whiteboard / blackboard |
| Ctrl+Z | Undo |
| E | Erase everything |
| Ctrl+C / Ctrl+S | Copy / save the whole screen |

Shortcuts, colours and the save folder are at the top of `easyshot.py`.
