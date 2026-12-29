# plot_csv

**English** | [한국어](README.ko.md)

`run_plotcsv.py` is a fast CSV viewer / plotter built with PyQt6 and pyqtgraph, designed for large CSV files. It runs on **Windows** and **Ubuntu (Linux)**.

![screenshot](docs/screenshot.png)

## Features

- **File > Open**: one tab per CSV; curves from all files overlay on a single plot
- Per-column curve enable / disable (curves are built lazily on first show)
- Two draggable markers (red / blue) with X/Y and dX/dY readout
- X axis from the row index or from any column, optional timestamp axis
- Auto fit height (Y autoscale over the visible X range)
- **Secondary (right) Y axis** (v2.2): right-click a column in the file tree and tick **Y Axis: Right** to plot curves with a different scale or unit against a second Y axis. The right axis appears only when needed, and the assignment is saved in `.plotcsv` project files
- Save / open project files (`.plotcsv`) that remember files, checked columns, colors and window layout

### Large-file handling

- polars parser when available (falls back to pandas)
- float32 column storage
- Parquet cache keyed on path / mtime / size, so re-opening is near instant (`~/.plotcsv_cache`)
- pyqtgraph auto-downsampling and clip-to-view while panning / zooming

## Requirements

- Python 3.9+ (tested with 3.12)
- Packages listed in [requirements.txt](requirements.txt): PyQt6, pyqtgraph, numpy, pandas, pyarrow
- Optional: `polars` for faster parsing of very large files

## Install and run

### Ubuntu

```bash
sudo apt install python3-venv libxcb-cursor0   # libxcb-cursor0 is needed by Qt 6.5+
git clone https://github.com/ejongengr/plot_csv.git
cd plot_csv
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python run_plotcsv.py examples/sample1.csv
```

### Windows (PowerShell / cmd)

```bat
git clone https://github.com/ejongengr/plot_csv.git
cd plot_csv
py -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python run_plotcsv.py examples\sample1.csv
```

## Usage

```
python run_plotcsv.py [datafile] [-t] [--no-cache] [--version]
```

| Option | Meaning |
| --- | --- |
| `datafile` | CSV file to open (optional; you can also use File > Open) |
| `-t` | transpose the data |
| `--no-cache` | do not read or write the Parquet cache |

Open an example project with File > Open Project, e.g. `examples/sample_prj.plotcsv`. File paths inside a project may be relative; they are resolved against the project file's folder.

### Generate test signals

```
python gen_signals.py [--f-sig 10e6] [--fs 125e6] [--periods 10] [--amp 0.9] [--noise 0.05] [--out-dir DIR]
```

Writes noisy `sine_*.csv` / `cos_*.csv` files for trying out the viewer.

## Repository layout

| Path | Description |
| --- | --- |
| `run_plotcsv.py` | the viewer |
| `gen_signals.py` | test CSV generator |
| `waveform.png` | application icon (must sit next to `run_plotcsv.py`) |
| `examples/` | sample CSV and project files |
| `docs/` | screenshot |

## Notes

- Developed and verified on Ubuntu. The Windows-specific code (taskbar icon via `ctypes.windll`) is guarded and falls back silently on other platforms.

## License

[MIT](LICENSE)
