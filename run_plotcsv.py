#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
run_plotcsv.py - CSV viewer / plotter

PyQt6 + pyqtgraph rewrite of graphCSV.py, aimed at large CSV files.

Features
    - File > Open: one tab per CSV; curves from all tabs overlay on one plot
    - Per-column curve enable / disable (lazy: a curve is built on first show)
    - Two draggable markers (red / blue) with X/Y and dX/dY readout
    - X-axis from row index or from any column, optional timestamp axis
    - Auto fit height (Y autoscale over the visible X range)

Large-file handling
    - polars parser when available (falls back to pandas)
    - float32 column storage
    - Parquet cache keyed on path/mtime/size, so re-opening is near instant
    - pyqtgraph auto-downsampling + clip-to-view while panning / zooming

@author: Jason  (original graphCSV.py)
"""

from __future__ import annotations

import argparse
import csv
import ctypes
import hashlib
import html
import json
import os
import sys
import time

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import pyqtgraph as pg
from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtGui import (
    QAction, QBrush, QColor, QFontDatabase, QIcon, QKeySequence, QPainter,
    QPen, QPixmap, QShortcut,
)
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QColorDialog, QComboBox, QDialog,
    QDialogButtonBox, QFileDialog, QGridLayout, QGroupBox, QHBoxLayout,
    QLabel, QMainWindow, QMenu, QMessageBox, QPushButton, QSizePolicy,
    QSplitter, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

__version__ = "2.2"
APP_NAME = "run_plotcsv"

_PROJECT_SUFFIX = ".plotcsv"

_CONFIG_FILE = os.path.join(os.path.expanduser("~"), ".plotcsv_config.json")
_CACHE_DIR = os.path.join(os.path.expanduser("~"), ".plotcsv_cache")

# Encodings tried in order.  graphCSV.py used iso8859-1, and its python2 branch
# mentions cp949, so non-utf8 CSVs are expected here.
_ENCODINGS = ("utf-8", "cp949", "iso8859-1")

# Lines above the header that start with this are metadata, not data.
_COMMENT_PREFIX = "#"

PLOT_BACKGROUND = "#000000"     # plot canvas
PLOT_FOREGROUND = "#e0e0e0"     # axes, ticks, legend text
PANEL_BACKGROUND = "#1a1a1a"    # control panel; slightly lifted off the canvas
pg.setConfigOptions(background=PLOT_BACKGROUND, foreground=PLOT_FOREGROUND,
                    antialias=False)

DARK_QSS = """
QWidget { background-color: %(bg)s; color: #e0e0e0; }
QGroupBox { border: 1px solid #3c3c3c; border-radius: 3px;
            margin-top: 9px; padding-top: 8px; }
QGroupBox::title { subcontrol-origin: margin; left: 8px; padding: 0 3px;
                   color: #9a9a9a; }
QPushButton { background-color: #2d2d2d; border: 1px solid #4a4a4a;
              border-radius: 3px; padding: 4px 10px; }
QPushButton:hover { background-color: #3a3a3a; }
QPushButton:pressed { background-color: #505050; }
QComboBox { background-color: #2d2d2d; border: 1px solid #4a4a4a;
            border-radius: 3px; padding: 2px 6px; }
QComboBox QAbstractItemView { background-color: #2d2d2d; color: #e0e0e0;
                              selection-background-color: #4a76a8; }
QCheckBox::indicator { width: 13px; height: 13px; border-radius: 2px;
                       border: 1px solid #6a6a6a; background: #2d2d2d; }
QCheckBox::indicator:checked { background: #4a9eff; border-color: #4a9eff; }
QTreeView::indicator { width: 13px; height: 13px; border-radius: 2px;
                       border: 1px solid #6a6a6a; background: #2d2d2d; }
QTreeView::indicator:checked { background: #4a9eff; border-color: #4a9eff; }
QTreeView::indicator:indeterminate { background: #a0782d; border-color: #a0782d; }
QScrollBar:vertical { background: #1a1a1a; width: 12px; }
QScrollBar::handle:vertical { background: #4a4a4a; border-radius: 5px;
                              min-height: 20px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
QMenuBar::item:selected { background: #3a3a3a; }
QMenu { background-color: #2d2d2d; border: 1px solid #4a4a4a; }
QMenu::item:selected { background: #4a76a8; }
QSplitter::handle { background-color: #3c3c3c; }
QStatusBar { border-top: 1px solid #3c3c3c; }
QToolTip { background-color: #2d2d2d; color: #e0e0e0; border: 1px solid #4a4a4a; }
QTreeView { border: 1px solid #3c3c3c; }
QTreeView::item:hover { background: #2d2d2d; }
QTreeView::item:selected { background: #4a76a8; }
""" % {"bg": PANEL_BACKGROUND}

_SWATCH_SIZE = 12

_MAX_RECENT_DIRS = 10

# Neither splitter pane may shrink past these, so both stay draggable.
_PANEL_MIN_WIDTH = 200
_PLOT_MIN_WIDTH = 300

# Successive multiples of this angle never land near each other on the hue
# circle, which is what keeps neighbouring curves far apart in colour.
_GOLDEN_ANGLE = 137.507764
_HUES_PER_TIER = 12


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #
def load_last_dir():
    try:
        with open(_CONFIG_FILE, "r") as f:
            return json.load(f).get("last_dir", "")
    except Exception:
        return ""


def load_recent_dirs():
    """Recent directories, most-recently-used first, pruned of any that no
    longer exist."""
    try:
        with open(_CONFIG_FILE, "r") as f:
            dirs = json.load(f).get("recent_dirs", [])
    except Exception:
        return []
    return [d for d in dirs if os.path.isdir(d)]


def save_last_dir(directory):
    try:
        try:
            with open(_CONFIG_FILE, "r") as f:
                config = json.load(f)
        except Exception:
            config = {}
        recent = [d for d in config.get("recent_dirs", [])
                  if os.path.normcase(os.path.abspath(d))
                  != os.path.normcase(os.path.abspath(directory))]
        recent.insert(0, directory)
        config["last_dir"] = directory
        config["recent_dirs"] = recent[:_MAX_RECENT_DIRS]
        with open(_CONFIG_FILE, "w") as f:
            json.dump(config, f)
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# Loader
# --------------------------------------------------------------------------- #
def detect_encoding(path, sample_bytes=65536):
    """Return the first encoding in _ENCODINGS that decodes the file head."""
    with open(path, "rb") as f:
        head = f.read(sample_bytes)
    if head.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    # A multi-byte character may straddle the sample boundary; drop the tail.
    for enc in _ENCODINGS:
        for cut in (0, 1, 2, 3):
            try:
                (head[:len(head) - cut] if cut else head).decode(enc)
                return enc
            except UnicodeDecodeError:
                continue
    return "iso8859-1"


def dedupe_columns(names):
    """Append .1, .2 ... to repeated names, matching pandas' read_csv rule."""
    seen = {}
    out = []
    for name in names:
        name = name.strip()
        if name in seen:
            seen[name] += 1
            out.append("%s.%d" % (name, seen[name]))
        else:
            seen[name] = 0
            out.append(name)
    return out


def _first_data_line(path, encoding):
    """Return (raw line, number of blank/comment lines skipped before it).

    Exporters often put metadata in '#' comment lines above the data, so the
    first real line is the first one that is neither blank nor a comment.
    """
    skipped = 0
    with open(path, "r", encoding=encoding, newline="") as f:
        for line in f:
            stripped = line.lstrip("\ufeff").strip()
            if not stripped or stripped.startswith(_COMMENT_PREFIX):
                skipped += 1
                continue
            return line, skipped
    raise ValueError("empty file: %s" % path)


def read_header(path, encoding):
    """Return (deduplicated column names, number of lines before the header)."""
    line, skipped = _first_data_line(path, encoding)
    names = next(csv.reader([line.rstrip("\r\n")]))
    return dedupe_columns(names), skipped


def synth_header(path, encoding):
    """Return (['col0', 'col1', ...], lines skipped) for a headerless file.

    The first real line is data, not names, so column names are generated from
    its field count instead of consumed from it.
    """
    line, skipped = _first_data_line(path, encoding)
    n = len(next(csv.reader([line.rstrip("\r\n")])))
    return ["col%d" % i for i in range(n)], skipped


def _to_float32_table(table):
    """Cast every column to float32; unparseable text becomes NaN."""
    columns = []
    for i, field in enumerate(table.schema):
        col = table.column(i)
        if pa.types.is_floating(col.type) and col.type.bit_width == 32:
            columns.append(col)
            continue
        try:
            columns.append(pc.cast(col, pa.float32(), safe=False))
        except (pa.ArrowInvalid, pa.ArrowNotImplementedError):
            # String column with junk in it - coerce elementwise.
            values = col.combine_chunks().to_numpy(zero_copy_only=False)
            out = np.full(len(values), np.nan, dtype=np.float32)
            for k, v in enumerate(values):
                try:
                    out[k] = np.float32(v)
                except (TypeError, ValueError):
                    pass
            columns.append(pa.chunked_array([pa.array(out)]))
    return pa.Table.from_arrays(columns, names=table.column_names)


class ColumnStore:
    """float32 columnar table with lazy per-column numpy materialisation."""

    def __init__(self, table, source="", backend=""):
        self.table = table
        self.columns = list(table.column_names)
        self.n_rows = table.num_rows
        self.source = source
        self.backend = backend
        self._arrays = {}
        self._minmax = {}

    def get(self, name):
        """Return the column as a float32 numpy array (cached)."""
        arr = self._arrays.get(name)
        if arr is None:
            col = self.table.column(self.columns.index(name))
            arr = col.combine_chunks().to_numpy(zero_copy_only=False)
            arr = np.ascontiguousarray(arr, dtype=np.float32)
            self._arrays[name] = arr
        return arr

    def minmax(self, name):
        mm = self._minmax.get(name)
        if mm is None:
            arr = self.get(name)
            if arr.size and not np.all(np.isnan(arr)):
                mm = (float(np.nanmin(arr)), float(np.nanmax(arr)))
            else:
                mm = (0.0, 0.0)
            self._minmax[name] = mm
        return mm

    def index(self):
        return np.arange(self.n_rows, dtype=np.float64)


def _cache_path(path, no_header=False):
    st = os.stat(path)
    key = "%s|%d|%d|%d" % (os.path.abspath(path), st.st_mtime_ns, st.st_size,
                           int(no_header))
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    return os.path.join(_CACHE_DIR, "%s.parquet" % digest)


def _parse_table(path, no_header=False):
    """Parse a CSV into an arrow table.  Returns (table, backend_description).

    With no_header, the first real line is kept as data and column names are
    generated (col0, col1, ...) rather than read from it.
    """
    encoding = detect_encoding(path)
    if no_header:
        names, skip_rows = synth_header(path, encoding)
    else:
        names, skip_rows = read_header(path, encoding)

    if encoding in ("utf-8", "utf-8-sig"):
        try:
            import polars as pl
            # No comment_prefix here: it and skip_rows are applied in an order
            # that varies between polars versions, which would drop real rows.
            # Leading comments are already covered by skip_rows; a comment in
            # the middle of the file just turns into a NaN row.
            frame = pl.read_csv(
                path,
                has_header=False,
                skip_rows=skip_rows + (0 if no_header else 1),
                new_columns=names,
                ignore_errors=True,
                infer_schema_length=10000,
            )
            return frame.to_arrow(), "polars"
        except ImportError:
            reason = "polars not installed"
        except Exception as exc:                       # noqa: BLE001
            reason = "polars: %s" % exc
    else:
        reason = "encoding=%s" % encoding

    import pandas as pd
    frame = pd.read_csv(path, encoding=encoding,
                        header=None if no_header else 0, names=names,
                        skiprows=skip_rows, comment=_COMMENT_PREFIX,
                        low_memory=False)
    return (pa.Table.from_pandas(frame, preserve_index=False),
            "pandas (%s)" % reason)


def load_csv(path, use_cache=True, no_header=False):
    """Load a CSV into a ColumnStore, using the Parquet cache when possible."""
    if use_cache:
        try:
            cached = _cache_path(path, no_header)
            if os.path.exists(cached):
                table = pq.read_table(cached)
                return ColumnStore(table, path, "parquet cache")
        except Exception:                              # noqa: BLE001
            pass

    table, backend = _parse_table(path, no_header)
    table = _to_float32_table(table)

    if use_cache:
        try:
            os.makedirs(_CACHE_DIR, exist_ok=True)
            pq.write_table(table, _cache_path(path, no_header))
        except Exception:                              # noqa: BLE001
            pass

    return ColumnStore(table, path, backend)


def merge_csv_hor(paths, use_cache=True):
    """Concatenate several CSVs side by side, prefixing columns with the stem."""
    columns, names, backends = [], [], []
    max_rows = 0
    parts = []
    for path in paths:
        store = load_csv(path, use_cache=use_cache)
        parts.append((os.path.splitext(os.path.basename(path))[0], store))
        backends.append(store.backend)
        max_rows = max(max_rows, store.n_rows)

    for stem, store in parts:
        for name in store.columns:
            arr = store.get(name)
            if arr.size < max_rows:                    # pad shorter files
                arr = np.concatenate(
                    [arr, np.full(max_rows - arr.size, np.nan, np.float32)])
            columns.append(pa.array(arr))
            names.append("%s.%s" % (stem, name))

    table = pa.Table.from_arrays(columns, names=dedupe_columns(names))
    return ColumnStore(table, "merge of %d files" % len(paths),
                       ", ".join(sorted(set(backends))))


def transpose_store(store):
    """Transpose: first column becomes the header, headers become row labels."""
    if not store.columns:
        return store
    head = store.columns[0]
    labels = store.get(head)
    names = dedupe_columns([("%g" % v) for v in labels])
    columns = [pa.array(np.array([store.get(c)[i] for c in store.columns[1:]],
                                 dtype=np.float32))
               for i in range(len(labels))]
    table = pa.Table.from_arrays(columns, names=names)
    return ColumnStore(table, store.source, store.backend)


# --------------------------------------------------------------------------- #
# Plot
# --------------------------------------------------------------------------- #
def _palette_color(index):
    """Curve colour for the n-th column, contrasting with its neighbours.

    Walking the hue circle in order (pg.intColor) gives neighbouring columns
    near-identical shades once there are many of them.  Stepping by the golden
    angle instead puts consecutive columns on opposite sides of the circle,
    while still filling the circle evenly as columns are added.  Saturation and
    value alternate so that hues repeating after a full wrap stay separable.
    """
    hue = (index * _GOLDEN_ANGLE) % 360.0
    tier = index // _HUES_PER_TIER
    sat = (1.0, 0.62, 0.85)[tier % 3]
    val = (1.0, 1.0, 0.72)[tier % 3]
    return QColor.fromHsvF(hue / 360.0, sat, val)



class CsvPlot(pg.PlotWidget):
    """Plot surface: overlay curves from multiple datasets, markers, X-axis."""

    cursorMoved = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.showGrid(x=True, y=True, alpha=0.3)
        self.plotItem.setDownsampling(auto=True, mode="peak")
        self.plotItem.setClipToView(True)
        self.plotItem.setContentsMargins(6, 6, 18, 6)
        self.getViewBox().setDefaultPadding(0.04)
        self.datasets = {}          # dataset_id -> state dict
        self.curves = {}            # (dataset_id, column) -> PlotDataItem or None
        self.visible = set()        # (dataset_id, column)
        self._color_map = {}        # (dataset_id, column) -> palette index
        self._color_overrides = {}  # (dataset_id, column) -> QColor
        self.active_dataset_id = None
        self.auto_fit = True
        self.show_dots = False
        self.link_cursors = False
        self.legend = self.addLegend(offset=(-25, 15), labelTextSize="8pt")
        self.legend.setVisible(False)

        # Secondary (right) Y axis: a second ViewBox sharing the X axis, for
        # curves whose scale/unit differs from the left-axis ones.
        self.axis_of = {}           # (dataset_id, column) -> "L" | "R"
        self.vb2 = pg.ViewBox()
        self.vb2.setDefaultPadding(0.04)
        self.plotItem.showAxis("right")
        self.plotItem.scene().addItem(self.vb2)
        self.plotItem.getAxis("right").linkToView(self.vb2)
        self.vb2.setXLink(self.plotItem)
        self.getViewBox().sigResized.connect(self._sync_vb2_geometry)
        self._sync_vb2_geometry()
        self.plotItem.hideAxis("right")
        # The left grid already covers the plot; a second one just adds clutter.
        self.plotItem.getAxis("right").setGrid(False)

        # Last known marker positions, so a drag can be turned into a delta.
        self._cursor_x = {}
        # Set while one marker is dragging the other, to stop them from
        # bouncing the move back and forth through sigPositionChanged.
        self._linking = False

        self.cursors = {}
        for idx, color in ((1, "r"), (2, "b")):
            line = pg.InfiniteLine(angle=90, movable=True,
                                   pen=pg.mkPen(color, width=1),
                                   hoverPen=pg.mkPen(color, width=3))
            line.setZValue(100)
            dot = pg.ScatterPlotItem(size=10, brush=pg.mkBrush(color),
                                     pen=pg.mkPen(PLOT_FOREGROUND))
            dot.setZValue(101)
            line.sigPositionChanged.connect(
                lambda _, i=idx: self._line_moved(i))
            self.addItem(line, ignoreBounds=True)
            # Straight onto the ViewBox, not via PlotItem.addItem: a
            # ScatterPlotItem implements 'plotData', so PlotItem would file it
            # under plotItem.curves and then the right-click Transforms menu
            # (FFT / derivative / ...) would call setFftMode() on this dot and
            # blow up, leaving the transform half-applied.
            self.getViewBox().addItem(dot, ignoreBounds=True)
            line.setVisible(False)
            dot.setVisible(False)
            self._cursor_x[idx] = float(line.value())
            # A marker tracks one column of one dataset, which need not be the
            # dataset of the tab currently in front.
            self.cursors[idx] = {"line": line, "dot": dot, "dataset_id": None,
                                 "column": None, "enabled": False,
                                 "x": float("nan"), "y": float("nan")}

    # -- datasets ------------------------------------------------------------
    def add_dataset(self, dataset_id, store, label=""):
        if dataset_id in self.datasets:
            return
        self.datasets[dataset_id] = {
            "store": store,
            "label": label or os.path.basename(str(dataset_id)),
            "x_column": None,
            "x_data": store.index(),
            "_x_sorted": True,
        }
        for name in store.columns:
            self.curves[(dataset_id, name)] = None
        self._reindex_colors()
        if self.active_dataset_id is None:
            self.active_dataset_id = dataset_id
        for idx in (1, 2):
            if self.cursors[idx]["dataset_id"] is None:
                self._point_cursor_at(idx, dataset_id)
        if self.visible:
            self._rebuild_legend()
        self.cursorMoved.emit()

    def remove_dataset(self, dataset_id):
        if dataset_id not in self.datasets:
            return
        store = self.datasets[dataset_id]["store"]
        for name in store.columns:
            key = (dataset_id, name)
            curve = self.curves.pop(key, None)
            if curve is not None:
                self._detach_curve(curve, self.axis_of.get(key, "L"))
            self.visible.discard(key)
            self._color_overrides.pop(key, None)
            self.axis_of.pop(key, None)
        del self.datasets[dataset_id]
        self._reindex_colors()
        self._rebuild_legend()
        self._update_axes()
        if self.active_dataset_id == dataset_id:
            self.active_dataset_id = next(iter(self.datasets), None)
        fallback = next(iter(self.datasets), None)
        for idx in (1, 2):
            cur = self.cursors[idx]
            if cur["dataset_id"] != dataset_id:
                continue
            if fallback is not None:
                self._point_cursor_at(idx, fallback)
            else:
                cur["dataset_id"] = None
                cur["column"] = None
                cur["enabled"] = False
                cur["line"].setVisible(False)
                cur["dot"].setVisible(False)
        self.refit()
        self.cursorMoved.emit()

    def clear_datasets(self):
        for dataset_id in list(self.datasets):
            self.remove_dataset(dataset_id)

    def set_active_dataset(self, dataset_id):
        """Only decides which dataset labels the X axis; markers are unaffected."""
        if dataset_id not in self.datasets:
            return
        self.active_dataset_id = dataset_id
        ds = self.datasets[dataset_id]
        self.setLabel("bottom", ds["x_column"] if ds["x_column"] else "index")

    def _point_cursor_at(self, idx, dataset_id):
        ds = self.datasets.get(dataset_id)
        if ds is None:
            return
        cur = self.cursors[idx]
        cur["dataset_id"] = dataset_id
        cur["column"] = ds["store"].columns[0] if ds["store"].columns else None
        if ds["x_data"].size:
            # Repositioning a marker ourselves must not drag the linked one.
            self._linking = True
            try:
                cur["line"].setValue(float(ds["x_data"][0]))
            finally:
                self._linking = False

    def _reindex_colors(self):
        self._color_map = {}
        idx = 0
        for dataset_id, ds in self.datasets.items():
            for name in ds["store"].columns:
                self._color_map[(dataset_id, name)] = idx
                idx += 1
                curve = self.curves.get((dataset_id, name))
                if curve is not None:
                    curve.setPen(pg.mkPen(self.color_for(dataset_id, name),
                                          width=1))
                    self._apply_symbol(curve, dataset_id, name)

    def _active_dataset(self):
        if self.active_dataset_id is None:
            return None
        return self.datasets.get(self.active_dataset_id)

    def entry_label(self, dataset_id, name):
        """'file-column', the name a column goes by outside the plot."""
        ds = self.datasets.get(dataset_id)
        if ds is None or name is None:
            return ""
        return "%s-%s" % (ds["label"], name)

    def entries(self):
        """(dataset_id, column, 'file-column') for every column of every file."""
        out = []
        for dataset_id, ds in self.datasets.items():
            for name in ds["store"].columns:
                out.append((dataset_id, name,
                            self.entry_label(dataset_id, name)))
        return out

    def _legend_label(self, dataset_id, name):
        if len(self.datasets) > 1:
            return "%s: %s" % (self.datasets[dataset_id]["label"], name)
        return name

    def color_for(self, dataset_id, name):
        """Stable curve colour for a column, also used to tint the checkboxes."""
        override = self._color_overrides.get((dataset_id, name))
        if override is not None:
            return override
        idx = self._color_map.get((dataset_id, name))
        if idx is None:
            return pg.mkColor("k")
        return _palette_color(idx)

    def _restyle_curve(self, dataset_id, name):
        """Re-apply this column's colour to its curve/symbol/legend entry."""
        key = (dataset_id, name)
        curve = self.curves.get(key)
        if curve is not None:
            curve.setPen(pg.mkPen(self.color_for(dataset_id, name), width=1))
            self._apply_symbol(curve, dataset_id, name)
        if key in self.visible:
            self._rebuild_legend()

    def set_color_override(self, dataset_id, name, color):
        """Give a single curve a manually chosen colour, overriding the palette."""
        self._color_overrides[(dataset_id, name)] = QColor(color)
        self._restyle_curve(dataset_id, name)

    def clear_color_override(self, dataset_id, name):
        """Drop a manual colour override, reverting to the palette colour."""
        if self._color_overrides.pop((dataset_id, name), None) is not None:
            self._restyle_curve(dataset_id, name)

    def label_color_for(self, dataset_id, name):
        """Curve colour lightened enough to stay readable on the dark panel."""
        color = self.color_for(dataset_id, name)
        for _ in range(8):
            if color.lightnessF() >= 0.55:
                break
            color = color.lighter(125)
        return color

    def set_legend_visible(self, on):
        self.legend.setVisible(bool(on))

    def set_dots(self, on):
        """Draw curves as '.-' (line plus a dot on every sample) or plain lines."""
        self.show_dots = bool(on)
        for key, curve in self.curves.items():
            if curve is not None:
                self._apply_symbol(curve, key[0], key[1])

    def _apply_symbol(self, curve, dataset_id, name):
        if self.show_dots:
            color = self.color_for(dataset_id, name)
            curve.setSymbol("o")
            curve.setSymbolSize(4)
            curve.setSymbolPen(pg.mkPen(color))
            curve.setSymbolBrush(pg.mkBrush(color))
        else:
            curve.setSymbol(None)

    def _ensure_curve(self, dataset_id, name):
        key = (dataset_id, name)
        curve = self.curves.get(key)
        if curve is None and dataset_id in self.datasets:
            ds = self.datasets[dataset_id]
            curve = pg.PlotDataItem(
                pen=pg.mkPen(self.color_for(dataset_id, name), width=1),
                connect="finite")
            self._attach_curve(curve, self.axis_of.get(key, "L"))
            curve.setData(ds["x_data"], ds["store"].get(name))
            self._apply_symbol(curve, dataset_id, name)
            self.curves[key] = curve
        return curve

    # -- secondary (right) Y axis ------------------------------------------
    def _sync_vb2_geometry(self):
        self.vb2.setGeometry(self.getViewBox().sceneBoundingRect())
        self.vb2.linkedViewChanged(self.getViewBox(), self.vb2.XAxis)

    def _attach_curve(self, curve, side):
        if side == "R":
            self.vb2.addItem(curve)
            # PlotItem only configures items it adds itself.
            curve.setDownsampling(auto=True, method="peak")
            curve.setClipToView(True)
        else:
            self.addItem(curve)

    def _detach_curve(self, curve, side):
        if side == "R":
            self.vb2.removeItem(curve)
        else:
            self.removeItem(curve)

    def set_axis(self, dataset_id, name, side):
        """Put one column on the left ('L') or right ('R') Y axis."""
        key = (dataset_id, name)
        side = "R" if side == "R" else "L"
        if key not in self.curves:
            return
        old = self.axis_of.get(key, "L")
        if side == "L":
            self.axis_of.pop(key, None)
        else:
            self.axis_of[key] = side
        curve = self.curves.get(key)
        if curve is not None and old != side:
            # Reparenting a curve that holds data makes pyqtgraph compute its
            # display dataset before the new ViewBox is resolvable (it raises
            # inside a Qt callback), so move it empty and refill afterwards.
            ds = self.datasets[dataset_id]
            curve.setData([], [])
            self._detach_curve(curve, old)
            self._attach_curve(curve, side)
            curve.setData(ds["x_data"], ds["store"].get(name))
        for idx in (1, 2):
            cur = self.cursors[idx]
            if (cur["dataset_id"], cur["column"]) == key:
                self._place_dot(idx)
        # PlotItem.removeItem drops the curve's legend entry when it leaves.
        self._rebuild_legend()
        self._update_axes()
        self.refit()

    def _place_dot(self, idx):
        """Keep a marker dot in the ViewBox of the axis its column lives on."""
        cur = self.cursors[idx]
        want = self.vb2 if self.axis_of.get(
            (cur["dataset_id"], cur["column"]), "L") == "R" \
            else self.getViewBox()
        dot = cur["dot"]
        current = dot.getViewBox()
        if current is want:
            return
        if current is not None:
            current.removeItem(dot)
        want.addItem(dot, ignoreBounds=True)

    def _update_axes(self):
        """Show the right axis only when needed; label both from curve names."""
        sides = {"L": [], "R": []}
        for dataset_id, ds in self.datasets.items():
            for name in ds["store"].columns:
                key = (dataset_id, name)
                if key in self.visible:
                    sides[self.axis_of.get(key, "L")].append(key)
        # PlotItem.updateGrid re-enables the right axis grid; keep it off.
        self.plotItem.getAxis("right").setGrid(False)
        if any(self.axis_of.get(k) == "R" for k in self.curves):
            self.plotItem.showAxis("right")
        else:
            self.plotItem.hideAxis("right")
        for side, axis_name in (("L", "left"), ("R", "right")):
            keys = sides[side]
            if not keys:
                self.plotItem.getAxis(axis_name).setLabel(None)
                continue
            text = ", ".join(self._legend_label(d, n) for d, n in keys)
            color = (self.label_color_for(*keys[0]).name()
                     if len(keys) == 1 else None)
            self.plotItem.getAxis(axis_name).setLabel(text, color=color)

    def set_visible(self, dataset_id, name, on):
        key = (dataset_id, name)
        if dataset_id not in self.datasets or key not in self.curves:
            return
        if on:
            if key not in self.visible:
                self._ensure_curve(dataset_id, name).setVisible(True)
                self.visible.add(key)
                self._rebuild_legend()
        else:
            curve = self.curves.get(key)
            if curve is not None and key in self.visible:
                curve.setVisible(False)
                self.visible.discard(key)
                self._rebuild_legend()
        self._update_axes()
        self.refit()

    def _rebuild_legend(self):
        """Re-add entries in dataset/column order."""
        self.legend.clear()
        for dataset_id, ds in self.datasets.items():
            for name in ds["store"].columns:
                key = (dataset_id, name)
                if key in self.visible:
                    self.legend.addItem(
                        self.curves[key], self._legend_label(dataset_id, name))

    def set_x_column(self, dataset_id, name):
        if dataset_id not in self.datasets:
            return
        ds = self.datasets[dataset_id]
        # Which sample each marker sits on, so it can be put back on that same
        # sample afterwards.  Switching from row index to, say, a frequency
        # column moves the whole axis, and a marker left at its old coordinate
        # would end up far outside the data and off screen.
        anchors = {}
        for idx in (1, 2):
            if self.cursors[idx]["dataset_id"] == dataset_id:
                anchors[idx] = self._snap(self.cursors[idx]["line"].value(),
                                          ds["x_data"], ds["_x_sorted"])

        ds["x_column"] = name
        ds["x_data"] = (ds["store"].index() if name is None
                        else ds["store"].get(name).astype(np.float64))
        finite = np.isfinite(ds["x_data"])
        ds["_x_sorted"] = bool(finite.all()
                               and np.all(np.diff(ds["x_data"]) >= 0))
        for col in ds["store"].columns:
            curve = self.curves.get((dataset_id, col))
            if curve is not None:
                curve.setData(ds["x_data"], ds["store"].get(col))
        if dataset_id == self.active_dataset_id:
            self.setLabel("bottom", name if name else "index")

        # If the new X data lands far outside the current view (e.g. row
        # index 0-124 vs. a "time" column spanning ~1e-6), pyqtgraph's
        # clip-to-view cache clips every point away and is left empty; with
        # nothing to measure, auto-range and "View All" get stuck doing
        # nothing.  Forcing the view onto the new data now repopulates that
        # cache so those keep working afterwards.
        if finite.any():
            x_finite = ds["x_data"][finite]
            self.getViewBox().setXRange(float(x_finite.min()),
                                        float(x_finite.max()))

        for idx, sample in anchors.items():
            if sample is not None and sample < ds["x_data"].size:
                self.move_cursor(idx, float(ds["x_data"][sample]))
            self._cursor_changed(idx)
        self.refit()

    def set_timestamp(self, on):
        axis = pg.DateAxisItem(orientation="bottom") if on \
            else pg.AxisItem(orientation="bottom")
        self.plotItem.setAxisItems({"bottom": axis})
        axis.linkedViewChanged(self.getViewBox())
        ds = self._active_dataset()
        label = "index"
        if ds is not None and ds["x_column"]:
            label = ds["x_column"]
        self.setLabel("bottom", label)
        self.showGrid(x=True, y=True, alpha=0.3)
        self.plotItem.updateGrid()
        self.plotItem.getAxis("right").setGrid(False)

    # -- scaling ------------------------------------------------------------
    def set_auto_fit(self, on):
        self.auto_fit = bool(on)
        for vb in (self.getViewBox(), self.vb2):
            vb.setAutoVisible(y=self.auto_fit)
            vb.enableAutoRange(axis=pg.ViewBox.YAxis, enable=self.auto_fit)

    def refit(self):
        if self.auto_fit:
            for vb in (self.getViewBox(), self.vb2):
                vb.enableAutoRange(axis=pg.ViewBox.YAxis)

    def auto_range_x(self):
        """Fit the X axis to the data (keeps the default left/right padding)."""
        self.getViewBox().enableAutoRange(axis=pg.ViewBox.XAxis)

    def auto_range_y(self):
        for vb in (self.getViewBox(), self.vb2):
            vb.enableAutoRange(axis=pg.ViewBox.YAxis)

    def auto_range_both(self):
        self.getViewBox().enableAutoRange()
        self.vb2.enableAutoRange(axis=pg.ViewBox.YAxis)

    # -- cursors ------------------------------------------------------------
    def set_cursor_enabled(self, idx, on):
        cur = self.cursors[idx]
        cur["enabled"] = bool(on)
        cur["line"].setVisible(bool(on))
        cur["dot"].setVisible(bool(on))
        if on:
            self._ensure_cursor_in_range(idx)
            self._cursor_changed(idx)
        self.cursorMoved.emit()

    def _ensure_cursor_in_range(self, idx):
        """Pull a marker back onto its data if it sits outside it.

        A marker showing up nowhere on screen reads as a broken marker, so it
        is better to park it on the first sample than to leave it off screen.
        """
        cur = self.cursors[idx]
        ds = self.datasets.get(cur["dataset_id"])
        if ds is None:
            return
        finite = ds["x_data"][np.isfinite(ds["x_data"])]
        if finite.size == 0:
            return
        low, high = float(finite.min()), float(finite.max())
        if not low <= float(cur["line"].value()) <= high:
            self.move_cursor(idx, low)

    def set_cursors_linked(self, on):
        """When linked, dragging one marker moves the other by the same dX."""
        self.link_cursors = bool(on)

    def _line_moved(self, idx):
        line = self.cursors[idx]["line"]
        new_x = float(line.value())
        previous = self._cursor_x.get(idx)
        self._cursor_x[idx] = new_x
        if (self.link_cursors and not self._linking
                and previous is not None and new_x != previous):
            other = self.cursors[2 if idx == 1 else 1]["line"]
            self._linking = True
            try:
                # The nested sigPositionChanged updates the other marker's own
                # position and readout; the guard keeps it from moving us back.
                other.setValue(float(other.value()) + (new_x - previous))
            finally:
                self._linking = False
        self._cursor_changed(idx)

    def move_cursor(self, idx, x):
        """Place a marker outright; the linked marker stays where it is."""
        self._linking = True
        try:
            self.cursors[idx]["line"].setValue(float(x))
        finally:
            self._linking = False

    def center_cursors(self):
        """Move every enabled marker to the X center of the current view."""
        (xmin, xmax), _ = self.getViewBox().viewRange()
        center = (xmin + xmax) / 2.0
        for idx in (1, 2):
            if self.cursors[idx]["enabled"]:
                self.move_cursor(idx, center)

    def set_cursor_column(self, idx, dataset_id, name):
        cur = self.cursors[idx]
        cur["dataset_id"] = dataset_id
        cur["column"] = name
        self._place_dot(idx)
        self._ensure_cursor_in_range(idx)
        self._cursor_changed(idx)

    def _snap(self, x, x_data, x_sorted):
        """Index of the sample nearest to x on the given X axis."""
        if x_data.size == 0:
            return None
        if x_sorted:
            i = int(np.searchsorted(x_data, x))
            i = min(max(i, 0), x_data.size - 1)
            if i > 0 and abs(x_data[i - 1] - x) < abs(x_data[i] - x):
                i -= 1
            return i
        distance = np.abs(x_data - x)
        if np.all(np.isnan(distance)):
            return None
        return int(np.nanargmin(distance))

    def _cursor_changed(self, idx):
        cur = self.cursors[idx]
        ds = self.datasets.get(cur["dataset_id"])
        if ds is None or cur["column"] is None:
            return
        i = self._snap(cur["line"].value(), ds["x_data"], ds["_x_sorted"])
        if i is None:
            return
        y = ds["store"].get(cur["column"])
        cur["x"] = float(ds["x_data"][i])
        cur["y"] = float(y[i]) if i < y.size else float("nan")
        cur["dot"].setData([cur["x"]], [cur["y"]])
        self.cursorMoved.emit()

    def readout(self):
        c1, c2 = self.cursors[1], self.cursors[2]
        return {
            1: (c1["enabled"], c1["x"], c1["y"],
                self.entry_label(c1["dataset_id"], c1["column"])),
            2: (c2["enabled"], c2["x"], c2["y"],
                self.entry_label(c2["dataset_id"], c2["column"])),
            "delta": (c1["enabled"] and c2["enabled"],
                      c2["x"] - c1["x"], c2["y"] - c1["y"]),
        }


# --------------------------------------------------------------------------- #
# File / curve tree (checkboxes)
# --------------------------------------------------------------------------- #
def _color_swatch(color, size=_SWATCH_SIZE):
    """Solid chip of the exact curve colour, for the list beside the plot.

    The label text uses a lightened tint to stay readable on the dark panel,
    which no longer matches the curve; the chip shows the real colour.
    """
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QBrush(color))
    painter.setPen(QPen(pg.mkColor("#101010")))
    painter.drawRoundedRect(0, 0, size - 1, size - 1, 3, 3)
    painter.end()
    return QIcon(pixmap)



class FileTree(QTreeWidget):
    """One row per open file (checkable, expandable), one child row per curve.

    Checking a file row toggles every one of its curves together; checking a
    curve row updates its file row's tri-state display.  Both directions are
    driven by a single itemChanged handler guarded by ``self._guard`` so the
    parent<->children propagation cannot recurse or double-emit.
    """

    columnToggled = pyqtSignal(str, str, bool)     # dataset_id, column, on
    fileCloseRequested = pyqtSignal(str)           # dataset_id
    noHeaderToggled = pyqtSignal(str, bool)        # dataset_id, on
    colorChangeRequested = pyqtSignal(str, str)    # dataset_id, column
    colorResetRequested = pyqtSignal(str, str)     # dataset_id, column
    axisChangeRequested = pyqtSignal(str, str, str)  # dataset_id, column, "L"/"R"

    def __init__(self, parent=None):
        super().__init__(parent)
        self._no_header = {}       # dataset_id -> bool
        self._right_axis = set()   # (dataset_id, column) drawn on the right Y axis
        self._guard = False
        self.setHeaderHidden(True)
        self.setIconSize(QSize(_SWATCH_SIZE, _SWATCH_SIZE))
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)
        self.itemChanged.connect(self._on_item_changed)

    # -- building -------------------------------------------------------
    def add_file(self, dataset_id, label, columns, plot, no_header=False,
                 insert_at=None):
        self._no_header[dataset_id] = no_header
        file_item = QTreeWidgetItem([label])
        file_item.setData(0, Qt.ItemDataRole.UserRole, dataset_id)
        file_item.setFlags(file_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        file_item.setCheckState(0, Qt.CheckState.Unchecked)

        self.blockSignals(True)
        try:
            if insert_at is None:
                self.addTopLevelItem(file_item)
            else:
                self.insertTopLevelItem(insert_at, file_item)
            for name in columns:
                child = QTreeWidgetItem([name])
                child.setData(0, Qt.ItemDataRole.UserRole, name)
                child.setFlags(child.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                child.setCheckState(0, Qt.CheckState.Unchecked)
                file_item.addChild(child)
                self._paint_item(child, plot, dataset_id, name)
        finally:
            self.blockSignals(False)
        file_item.setExpanded(True)
        return file_item

    def remove_file(self, dataset_id):
        item = self.find_file_item(dataset_id)
        if item is None:
            return False
        self.takeTopLevelItem(self.indexOfTopLevelItem(item))
        self._no_header.pop(dataset_id, None)
        return True

    def _paint_item(self, item, plot, dataset_id, name):
        item.setIcon(0, _color_swatch(plot.color_for(dataset_id, name)))
        item.setForeground(0, QBrush(plot.label_color_for(dataset_id, name)))

    def refresh_colors(self, plot):
        """Re-tint after the plot reassigned palette slots to all datasets."""
        for i in range(self.topLevelItemCount()):
            file_item = self.topLevelItem(i)
            dataset_id = file_item.data(0, Qt.ItemDataRole.UserRole)
            for j in range(file_item.childCount()):
                child = file_item.child(j)
                self._paint_item(child, plot, dataset_id,
                                  child.data(0, Qt.ItemDataRole.UserRole))

    # -- lookups ----------------------------------------------------------
    def find_file_item(self, dataset_id):
        for i in range(self.topLevelItemCount()):
            item = self.topLevelItem(i)
            if item.data(0, Qt.ItemDataRole.UserRole) == dataset_id:
                return item
        return None

    def index_of(self, dataset_id):
        item = self.find_file_item(dataset_id)
        return -1 if item is None else self.indexOfTopLevelItem(item)

    def set_right_axis(self, dataset_id, column, on):
        """Mirror the plot's axis assignment so the context menu shows it."""
        if on:
            self._right_axis.add((dataset_id, column))
        else:
            self._right_axis.discard((dataset_id, column))

    def no_header_for(self, dataset_id):
        return self._no_header.get(dataset_id, False)

    def current_dataset_id(self):
        item = self.currentItem()
        if item is None:
            return None
        file_item = item if item.parent() is None else item.parent()
        return file_item.data(0, Qt.ItemDataRole.UserRole)

    def check_column(self, dataset_id, name):
        file_item = self.find_file_item(dataset_id)
        if file_item is None:
            return
        for j in range(file_item.childCount()):
            child = file_item.child(j)
            if child.data(0, Qt.ItemDataRole.UserRole) == name:
                child.setCheckState(0, Qt.CheckState.Checked)
                break

    def set_all(self, on):
        state = Qt.CheckState.Checked if on else Qt.CheckState.Unchecked
        for i in range(self.topLevelItemCount()):
            self.topLevelItem(i).setCheckState(0, state)

    # -- checkbox propagation ---------------------------------------------
    def _on_item_changed(self, item, column):
        if self._guard:
            return
        parent = item.parent()
        if parent is None:
            on = item.checkState(0) == Qt.CheckState.Checked
            dataset_id = item.data(0, Qt.ItemDataRole.UserRole)
            self._guard = True
            try:
                for i in range(item.childCount()):
                    item.child(i).setCheckState(
                        0, Qt.CheckState.Checked if on
                        else Qt.CheckState.Unchecked)
            finally:
                self._guard = False
            for i in range(item.childCount()):
                name = item.child(i).data(0, Qt.ItemDataRole.UserRole)
                self.columnToggled.emit(dataset_id, name, on)
        else:
            dataset_id = parent.data(0, Qt.ItemDataRole.UserRole)
            name = item.data(0, Qt.ItemDataRole.UserRole)
            on = item.checkState(0) == Qt.CheckState.Checked
            self.columnToggled.emit(dataset_id, name, on)
            self._guard = True
            try:
                self._update_parent_tristate(parent)
            finally:
                self._guard = False

    def _update_parent_tristate(self, parent):
        total = parent.childCount()
        checked = sum(1 for i in range(total)
                      if parent.child(i).checkState(0) == Qt.CheckState.Checked)
        if checked == 0:
            parent.setCheckState(0, Qt.CheckState.Unchecked)
        elif checked == total:
            parent.setCheckState(0, Qt.CheckState.Checked)
        else:
            parent.setCheckState(0, Qt.CheckState.PartiallyChecked)

    # -- context menu -------------------------------------------------------
    def _show_context_menu(self, pos):
        item = self.itemAt(pos)
        if item is None:
            return
        file_item = item if item.parent() is None else item.parent()
        dataset_id = file_item.data(0, Qt.ItemDataRole.UserRole)
        column_name = (item.data(0, Qt.ItemDataRole.UserRole)
                       if item.parent() is not None else None)
        menu = QMenu(self)
        color_action = None
        reset_color_action = None
        axis_action = None
        if column_name is not None:
            color_action = menu.addAction("Change Color...")
            reset_color_action = menu.addAction("Reset Color")
            axis_action = menu.addAction("Y Axis: Right")
            axis_action.setCheckable(True)
            axis_action.setChecked(
                (dataset_id, column_name) in self._right_axis)
            menu.addSeparator()
        select_all_action = menu.addAction("Select All")
        unselect_all_action = menu.addAction("Unselect All")
        menu.addSeparator()
        no_header_action = menu.addAction("No header row")
        no_header_action.setCheckable(True)
        no_header_action.setChecked(self._no_header.get(dataset_id, False))
        menu.addSeparator()
        close_action = menu.addAction("Close")
        chosen = menu.exec(self.viewport().mapToGlobal(pos))
        if chosen is close_action:
            self.fileCloseRequested.emit(dataset_id)
        elif chosen is select_all_action:
            file_item.setCheckState(0, Qt.CheckState.Checked)
        elif chosen is unselect_all_action:
            file_item.setCheckState(0, Qt.CheckState.Unchecked)
        elif chosen is no_header_action:
            value = no_header_action.isChecked()
            self._no_header[dataset_id] = value
            self.noHeaderToggled.emit(dataset_id, value)
        elif chosen is color_action:
            self.colorChangeRequested.emit(dataset_id, column_name)
        elif chosen is reset_color_action:
            self.colorResetRequested.emit(dataset_id, column_name)
        elif chosen is axis_action:
            on = axis_action.isChecked()
            self.set_right_axis(dataset_id, column_name, on)
            self.axisChangeRequested.emit(dataset_id, column_name,
                                          "R" if on else "L")


# --------------------------------------------------------------------------- #
# Main window
# --------------------------------------------------------------------------- #
class MainWindow(QMainWindow):

    def __init__(self, store=None, path="", use_cache=True, parent=None):
        super().__init__(parent)
        self.use_cache = use_cache
        # The X column is shared by every open file, held here by name because
        # each file resolves it to its own column.
        self._x_column = None

        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.setMinimumSize(900, 600)
        self.setStyleSheet(DARK_QSS)
        self.setAcceptDrops(True)

        self._build_menu()
        self.plot = CsvPlot(self)
        self.plot.cursorMoved.connect(self._update_readout)

        panel = self._build_controls()
        panel.setMinimumWidth(_PANEL_MIN_WIDTH)
        self.plot.setMinimumWidth(_PLOT_MIN_WIDTH)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.addWidget(panel)
        self.splitter.addWidget(self.plot)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 3)
        # Dragging a pane all the way out would collapse it to zero width, and
        # a collapsed pane has no edge left to grab to bring it back.
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(6)

        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.splitter)
        self.setCentralWidget(central)

        self.status = self.statusBar()
        self.version_label = QLabel("v%s" % __version__)
        self.status.addPermanentWidget(self.version_label)
        self._set_title()

        QShortcut(QKeySequence("Ctrl+F4"), self, self._close_current_file_silent)

        self._update_close_actions()
        self.status.showMessage("No file open")

        # Without a file on the command line the window just comes up empty;
        # opening a file is left to the user.
        if store is not None and path:
            self._add_file(path, store)

    # -- construction -------------------------------------------------------
    def _build_menu(self):
        file_menu = self.menuBar().addMenu("&File")
        open_action = QAction("&Open Files...", self)
        open_action.setShortcut("Ctrl+O")
        open_action.triggered.connect(self.open_file_dialog)
        file_menu.addAction(open_action)

        self.recent_dir_menu = file_menu.addMenu("Open Recent &Directory")
        self.recent_dir_menu.aboutToShow.connect(self._populate_recent_dir_menu)

        file_menu.addSeparator()
        open_project_action = QAction("Open &Project...", self)
        open_project_action.setShortcut("Ctrl+Shift+O")
        open_project_action.triggered.connect(self.open_project_dialog)
        file_menu.addAction(open_project_action)

        self.save_project_action = QAction("&Save Project...", self)
        self.save_project_action.setShortcut("Ctrl+S")
        self.save_project_action.triggered.connect(self.save_project_dialog)
        file_menu.addAction(self.save_project_action)

        self.export_view_action = QAction("&Export view to CSV...", self)
        self.export_view_action.setToolTip(
            "Save the visible curves (x, y1, y2 ...), clipped to the current "
            "X range")
        self.export_view_action.triggered.connect(self._export_view_csv)
        file_menu.addAction(self.export_view_action)

        file_menu.addSeparator()
        self.close_action = QAction("&Close File", self)
        self.close_action.triggered.connect(self._close_current_file_confirm)
        file_menu.addAction(self.close_action)

        self.close_all_action = QAction("Close &All Files", self)
        self.close_all_action.triggered.connect(self._close_all_files_confirm)
        file_menu.addAction(self.close_all_action)

        file_menu.addSeparator()
        exit_action = QAction("E&xit", self)
        exit_action.setShortcut("Ctrl+Q")
        exit_action.triggered.connect(self.close)
        file_menu.addAction(exit_action)

        help_menu = self.menuBar().addMenu("&Help")
        about_action = QAction("&About", self)
        about_action.triggered.connect(self.show_about)
        help_menu.addAction(about_action)

    def _build_controls(self):
        panel = QWidget()
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(4, 4, 4, 4)

        cursor_box = QGroupBox("Markers")
        grid = QGridLayout(cursor_box)
        self.combo_R = QComboBox()
        self.combo_B = QComboBox()
        self.cb_R = QCheckBox("Red marker")
        self.cb_R.setStyleSheet("QCheckBox { color: #ff4444; }")
        self.cb_B = QCheckBox("Blue marker")
        self.cb_B.setStyleSheet("QCheckBox { color: #4488ff; }")
        self.cb_Rink = QCheckBox("Link markers")
        self.cb_Rink.setToolTip(
            "Drag one marker and the other follows, keeping dX")
        self.btn_center = QPushButton("Center")
        self.btn_center.setToolTip(
            "Move the enabled marker(s) to the center of the current view")
        grid.addWidget(self.combo_R, 0, 0)
        grid.addWidget(self.cb_R, 0, 1)
        grid.addWidget(self.combo_B, 1, 0)
        grid.addWidget(self.cb_B, 1, 1)
        grid.addWidget(self.cb_Rink, 2, 0)
        grid.addWidget(self.btn_center, 2, 1)
        self.readout_label = QLabel("-")
        self.readout_label.setTextFormat(Qt.TextFormat.RichText)
        # The three rows are padded into columns, which only lines up in a
        # fixed-pitch font.
        self.readout_label.setFont(
            QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.readout_label.setWordWrap(False)
        # Long 'file-column' names would otherwise force the whole panel wide;
        # an ignored width lets the text clip instead.
        self.readout_label.setSizePolicy(QSizePolicy.Policy.Ignored,
                                         QSizePolicy.Policy.Preferred)
        grid.addWidget(self.readout_label, 3, 0, 1, 2)
        outer.addWidget(cursor_box)

        axis_box = QGroupBox("Axis")
        agrid = QGridLayout(axis_box)
        self.combo_X = QComboBox()
        self.cb_X = QCheckBox("Select X-axis")
        self.cb_X.setToolTip(
            "Use this column as X in every open file that has it")
        self.cb_TS = QCheckBox("X-axis is TimeStamp")
        self.cb_fit = QCheckBox("Auto Fit Height")
        self.cb_fit.setChecked(True)
        self.cb_Regend = QCheckBox("Show legend")
        self.cb_dots = QCheckBox("Curve dot")
        self.cb_dots.setToolTip("Plot as '.-' : line with a dot on every sample")
        agrid.addWidget(self.combo_X, 0, 0)
        agrid.addWidget(self.cb_X, 0, 1)
        agrid.addWidget(self.cb_TS, 1, 0)
        agrid.addWidget(self.cb_fit, 1, 1)
        agrid.addWidget(self.cb_Regend, 2, 0)
        agrid.addWidget(self.cb_dots, 2, 1)
        self.btn_auto_x = QPushButton("auto x")
        self.btn_auto_x.setToolTip("Fit the X axis to the data")
        self.btn_auto_y = QPushButton("auto y")
        self.btn_auto_y.setToolTip("Fit the Y axis to the visible curves")
        self.btn_auto_both = QPushButton("auto both")
        self.btn_auto_both.setToolTip("Fit both axes to the visible curves")
        auto_row = QHBoxLayout()
        auto_row.setContentsMargins(0, 0, 0, 0)
        for b in (self.btn_auto_x, self.btn_auto_y, self.btn_auto_both):
            auto_row.addWidget(b)
        agrid.addLayout(auto_row, 3, 0, 1, 2)
        outer.addWidget(axis_box)

        # Above the tree, so these act on every open file at once.
        self.btn_select_all = QPushButton("Select All")
        self.btn_select_all.setToolTip("Show every column of every open file")
        self.btn_unselect_all = QPushButton("Unselect All")
        self.btn_unselect_all.setToolTip("Hide every column of every open file")
        self.btn_shrink_all = QPushButton("Shrink All")
        self.btn_shrink_all.setToolTip("Collapse every file in the tree")
        self.btn_expand_all = QPushButton("Expand All")
        self.btn_expand_all.setToolTip("Expand every file in the tree")
        all_row = QHBoxLayout()
        all_row.setContentsMargins(0, 0, 0, 0)
        all_row.addWidget(self.btn_select_all)
        all_row.addWidget(self.btn_unselect_all)
        all_row.addWidget(self.btn_shrink_all)
        all_row.addWidget(self.btn_expand_all)
        outer.addLayout(all_row)

        self.file_tree = FileTree(self)
        self.file_tree.columnToggled.connect(
            lambda d, n, on: self.plot.set_visible(d, n, on))
        self.file_tree.fileCloseRequested.connect(
            lambda d: self._close_file(d, confirm=False))
        self.file_tree.noHeaderToggled.connect(self._reload_file)
        self.file_tree.colorChangeRequested.connect(self._change_curve_color)
        self.file_tree.colorResetRequested.connect(self._reset_curve_color)
        self.file_tree.axisChangeRequested.connect(self.plot.set_axis)
        self.file_tree.currentItemChanged.connect(
            self._on_tree_current_changed)
        outer.addWidget(self.file_tree, 1)

        self.combo_R.activated.connect(lambda: self._cursor_column(1))
        self.combo_B.activated.connect(lambda: self._cursor_column(2))
        self.combo_X.activated.connect(self._x_column_selected)
        self.cb_R.toggled.connect(lambda on: self.plot.set_cursor_enabled(1, on))
        self.cb_B.toggled.connect(lambda on: self.plot.set_cursor_enabled(2, on))
        self.cb_Rink.toggled.connect(self.plot.set_cursors_linked)
        self.btn_center.clicked.connect(self.plot.center_cursors)
        self.cb_X.toggled.connect(self._x_axis_toggled)
        self.cb_TS.toggled.connect(self.plot.set_timestamp)
        self.cb_fit.toggled.connect(self.plot.set_auto_fit)
        self.cb_Regend.toggled.connect(self.plot.set_legend_visible)
        self.cb_dots.toggled.connect(self.plot.set_dots)
        self.btn_auto_x.clicked.connect(self.plot.auto_range_x)
        self.btn_auto_y.clicked.connect(self.plot.auto_range_y)
        self.btn_auto_both.clicked.connect(self.plot.auto_range_both)
        self.btn_select_all.clicked.connect(lambda: self._set_all_files(True))
        self.btn_unselect_all.clicked.connect(lambda: self._set_all_files(False))
        self.btn_shrink_all.clicked.connect(self.file_tree.collapseAll)
        self.btn_expand_all.clicked.connect(self.file_tree.expandAll)
        return panel

    def _set_all_files(self, on):
        self.file_tree.set_all(on)

    def _current_dataset_id(self):
        return self.file_tree.current_dataset_id()

    def _norm_path(self, path):
        return os.path.abspath(path)

    def _update_close_actions(self):
        has_tabs = self.file_tree.topLevelItemCount() > 0
        self.close_action.setEnabled(has_tabs)
        self.close_all_action.setEnabled(has_tabs)
        self.save_project_action.setEnabled(has_tabs)
        self.export_view_action.setEnabled(has_tabs)

    # -- loading / tabs -----------------------------------------------------
    def open_file_dialog(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Open CSV File(s)", load_last_dir(),
            "CSV Files (*.csv);;All Files (*)")
        if not paths:
            return
        self._open_csv_paths(paths)

    def _populate_recent_dir_menu(self):
        self.recent_dir_menu.clear()
        dirs = load_recent_dirs()
        if not dirs:
            empty_action = QAction("(empty)", self)
            empty_action.setEnabled(False)
            self.recent_dir_menu.addAction(empty_action)
            return
        for directory in dirs:
            action = QAction(directory, self)
            action.triggered.connect(
                lambda checked=False, d=directory: self._open_recent_directory(d))
            self.recent_dir_menu.addAction(action)

    def _open_recent_directory(self, directory):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Open CSV File(s)", directory,
            "CSV Files (*.csv);;All Files (*)")
        if not paths:
            return
        self._open_csv_paths(paths)

    def _open_csv_paths(self, paths):
        """Load each CSV path into its own tree node (shared by the Open
        dialog and drag-and-drop)."""
        save_last_dir(os.path.dirname(paths[0]))
        for path in paths:
            norm = self._norm_path(path)
            if norm in self.plot.datasets:
                item = self.file_tree.find_file_item(norm)
                if item is not None:
                    self.file_tree.setCurrentItem(item)
                continue
            started = time.perf_counter()
            try:
                store = load_csv(path, self.use_cache)
            except Exception as exc:                       # noqa: BLE001
                self.status.showMessage("Error: %s" % exc)
                QMessageBox.critical(self, APP_NAME, "Failed to load:\n%s" % exc)
                continue
            elapsed = time.perf_counter() - started
            self._add_file(path, store, elapsed)

    # -- drag and drop --------------------------------------------------------
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [url.toLocalFile() for url in event.mimeData().urls()
                 if url.isLocalFile()]
        if not paths:
            return
        event.acceptProposedAction()
        # A single dropped project file replaces the session, like Open
        # Project; anything else (one or more CSVs) opens as new tabs.
        if len(paths) == 1 and paths[0].endswith(_PROJECT_SUFFIX):
            self._open_project_path(paths[0])
            return
        csv_paths = [p for p in paths if not p.endswith(_PROJECT_SUFFIX)]
        if csv_paths:
            self._open_csv_paths(csv_paths)

    def _add_file(self, path, store, elapsed=None, no_header=False,
                  insert_at=None):
        norm = self._norm_path(path)
        if norm in self.plot.datasets:
            item = self.file_tree.find_file_item(norm)
            if item is not None:
                self.file_tree.setCurrentItem(item)
            return

        label = os.path.basename(path)
        self.plot.add_dataset(norm, store, label)
        file_item = self.file_tree.add_file(
            norm, label, store.columns, self.plot, no_header=no_header,
            insert_at=insert_at)
        self.file_tree.setCurrentItem(file_item)

        if self.file_tree.topLevelItemCount() == 1:
            self.cb_Regend.blockSignals(True)
            self.cb_Regend.setChecked(len(store.columns) <= 8)
            self.cb_Regend.blockSignals(False)
            self.plot.set_legend_visible(self.cb_Regend.isChecked())
            self._x_column = None
            for check in (self.cb_R, self.cb_B, self.cb_X, self.cb_TS):
                check.blockSignals(True)
                check.setChecked(False)
                check.blockSignals(False)
            self.plot.set_auto_fit(self.cb_fit.isChecked())
            self.plot.set_timestamp(False)
            self.plot.enableAutoRange()

        self._rebuild_combos()
        # The X column is shared, so a file opened later joins the one in use.
        if self._x_column is not None and self._x_column in store.columns:
            self.plot.set_x_column(norm, self._x_column)
        self._sync_axis_for_dataset(norm)
        self.file_tree.refresh_colors(self.plot)
        self._update_close_actions()
        self._set_status_for_dataset(norm, elapsed)
        self._update_readout()

    def _change_curve_color(self, dataset_id, name):
        current = self.plot.color_for(dataset_id, name)
        color = QColorDialog.getColor(
            current, self,
            "Curve Color: %s" % self.plot.entry_label(dataset_id, name))
        if not color.isValid():
            return
        self.plot.set_color_override(dataset_id, name, color)
        self.file_tree.refresh_colors(self.plot)

    def _reset_curve_color(self, dataset_id, name):
        self.plot.clear_color_override(dataset_id, name)
        self.file_tree.refresh_colors(self.plot)

    def _reload_file(self, dataset_id, no_header):
        """Re-parse one file with / without a header row and rebuild its node.

        The column names change, so the file's state is reset: every column
        comes back unchecked and any marker on it is re-homed by remove_dataset.
        """
        index = self.file_tree.index_of(dataset_id)
        if index < 0:
            return
        try:
            store = load_csv(dataset_id, self.use_cache, no_header=no_header)
        except Exception as exc:                           # noqa: BLE001
            QMessageBox.critical(self, APP_NAME, "Failed to reload:\n%s" % exc)
            return
        self._close_file(dataset_id, confirm=False)
        self._add_file(dataset_id, store, no_header=no_header,
                        insert_at=index)

    def _rebuild_combos(self):
        """List every column of every open file as 'file-column'."""
        entries = self.plot.entries()
        for combo in (self.combo_R, self.combo_B, self.combo_X):
            previous = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            for dataset_id, name, label in entries:
                combo.addItem(label, (dataset_id, name))
            if previous is not None:
                found = _combo_index_of(combo, previous)
                if found >= 0:
                    combo.setCurrentIndex(found)
            combo.blockSignals(False)

        for idx, combo in ((1, self.combo_R), (2, self.combo_B)):
            cur = self.plot.cursors[idx]
            found = _combo_index_of(combo, (cur["dataset_id"], cur["column"]))
            if found >= 0:
                combo.blockSignals(True)
                combo.setCurrentIndex(found)
                combo.blockSignals(False)

    def _sync_axis_for_dataset(self, dataset_id):
        """Point the Axis combo at the selected file.

        The checkbox tracks the shared X column, not this one file: a file
        without that column shows its row index but must not read as if the
        X axis had been switched off everywhere.
        """
        self.cb_X.blockSignals(True)
        self.cb_X.setChecked(self._x_column is not None)
        self.cb_X.blockSignals(False)
        if dataset_id is None or dataset_id not in self.plot.datasets:
            return
        self.plot.set_active_dataset(dataset_id)
        columns = self.plot.datasets[dataset_id]["store"].columns
        target = self._x_column if self._x_column in columns else None
        target = target or (columns[0] if columns else None)
        if target is None:
            return
        found = _combo_index_of(self.combo_X, (dataset_id, target))
        if found >= 0:
            self.combo_X.blockSignals(True)
            self.combo_X.setCurrentIndex(found)
            self.combo_X.blockSignals(False)

    def _on_tree_current_changed(self, current, previous):
        if current is None:
            return
        file_item = current if current.parent() is None else current.parent()
        dataset_id = file_item.data(0, Qt.ItemDataRole.UserRole)
        self._sync_axis_for_dataset(dataset_id)
        self._set_status_for_dataset(dataset_id)
        self._update_readout()

    def _set_status_for_dataset(self, dataset_id, elapsed=None):
        if dataset_id is None or dataset_id not in self.plot.datasets:
            self.status.showMessage("No file open")
            return
        store = self.plot.datasets[dataset_id]["store"]
        message = "%s  |  %d rows x %d cols  |  loader: %s" % (
            os.path.basename(dataset_id),
            store.n_rows, len(store.columns), store.backend)
        if elapsed is not None:
            message += "  |  %.0f ms" % (elapsed * 1000.0)
        self.status.showMessage(message)

    # -- projects -----------------------------------------------------------
    def _project_state(self):
        """Everything needed to bring this session back exactly as it is."""
        files = []
        for i in range(self.file_tree.topLevelItemCount()):
            file_item = self.file_tree.topLevelItem(i)
            dataset_id = file_item.data(0, Qt.ItemDataRole.UserRole)
            checked = [
                file_item.child(j).data(0, Qt.ItemDataRole.UserRole)
                for j in range(file_item.childCount())
                if file_item.child(j).checkState(0) == Qt.CheckState.Checked
            ]
            colors = {
                name: self.plot._color_overrides[(dataset_id, name)].name()
                for name in self.plot.datasets[dataset_id]["store"].columns
                if (dataset_id, name) in self.plot._color_overrides
            }
            files.append({
                "path": dataset_id,
                "checked": checked,
                "x_column": self.plot.datasets[dataset_id]["x_column"],
                "no_header": self.file_tree.no_header_for(dataset_id),
                "colors": colors,
                "axis": {
                    name: "R"
                    for name in self.plot.datasets[dataset_id]["store"].columns
                    if self.plot.axis_of.get((dataset_id, name)) == "R"
                },
            })

        markers = []
        for idx in (1, 2):
            cur = self.plot.cursors[idx]
            markers.append({
                "enabled": bool(cur["enabled"]),
                "path": cur["dataset_id"],
                "column": cur["column"],
                "position": float(cur["line"].value()),
            })

        normal = self.normalGeometry()
        return {
            "app": APP_NAME,
            "version": __version__,
            "window": {
                "x": normal.x(), "y": normal.y(),
                "width": normal.width(), "height": normal.height(),
                "maximized": self.isMaximized(),
                "splitter": self.splitter.sizes(),
            },
            "options": {
                "timestamp": self.cb_TS.isChecked(),
                "auto_fit": self.cb_fit.isChecked(),
                "legend": self.cb_Regend.isChecked(),
                "dots": self.cb_dots.isChecked(),
                "link_markers": self.cb_Rink.isChecked(),
            },
            "files": files,
            "current_tab": self.file_tree.index_of(
                self._current_dataset_id()),
            "markers": markers,
        }

    def save_project_dialog(self):
        if self.file_tree.topLevelItemCount() == 0:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Project", load_last_dir(),
            "%s Project (*%s);;All Files (*)" % (APP_NAME, _PROJECT_SUFFIX))
        if not path:
            return
        if not os.path.splitext(path)[1]:
            path += _PROJECT_SUFFIX
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(self._project_state(), f, indent=2,
                          ensure_ascii=False)
        except OSError as exc:
            QMessageBox.critical(self, APP_NAME,
                                 "Failed to save project:\n%s" % exc)
            return
        save_last_dir(os.path.dirname(path))
        self.status.showMessage("Project saved: %s" % os.path.basename(path))

    # -- export -----------------------------------------------------------------
    def _export_view_csv(self):
        """Write the visible curves, clipped to the current X range, as CSV.

        Output is 'x, y1, y2, ...': one X column (the axis in use) followed by
        one column per checked curve.  Only curves that share the reference
        tab's X data are included; a curve on a different X axis is skipped.
        """
        if not self.plot.visible:
            self.status.showMessage("No visible curves to export")
            return

        # The active dataset labels the X axis; fall back to whichever dataset
        # owns the first visible curve if nothing on the active one is shown.
        ref_id = self.plot.active_dataset_id
        if ref_id is None or not any(k[0] == ref_id for k in self.plot.visible):
            ref_id = next(iter(self.plot.visible))[0]
        ref_ds = self.plot.datasets[ref_id]
        ref_x = ref_ds["x_data"]
        x_name = ref_ds["x_column"] or "index"

        # Columns in the same dataset/column order the legend uses.
        selected = []
        for dataset_id, ds in self.plot.datasets.items():
            arr = ds["x_data"]
            if arr.shape != ref_x.shape or not np.array_equal(
                    arr, ref_x, equal_nan=True):
                continue
            for name in ds["store"].columns:
                if (dataset_id, name) in self.plot.visible:
                    selected.append((dataset_id, name))
        if not selected:
            self.status.showMessage("No visible curves to export")
            return

        single = all(dataset_id == ref_id for dataset_id, _ in selected)
        headers = [name if single else self.plot.entry_label(dataset_id, name)
                   for dataset_id, name in selected]

        (xmin, xmax), _ = self.plot.getViewBox().viewRange()
        mask = np.isfinite(ref_x) & (ref_x >= xmin) & (ref_x <= xmax)
        if not mask.any():
            self.status.showMessage("No data points in the current view")
            return

        dlg = QDialog(self)
        dlg.setWindowTitle("Export view to CSV")
        dlg_layout = QVBoxLayout(dlg)
        dlg_layout.addWidget(QLabel("Include:"))
        cb_x = QCheckBox("X column (%s)" % x_name)
        cb_x.setChecked(True)
        cb_header = QCheckBox("Header row")
        cb_header.setChecked(True)
        dlg_layout.addWidget(cb_x)
        dlg_layout.addWidget(cb_header)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        dlg_layout.addWidget(buttons)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        include_x = cb_x.isChecked()
        include_header = cb_header.isChecked()

        default_name = "%s_view.csv" % os.path.splitext(ref_ds["label"])[0]
        path, _ = QFileDialog.getSaveFileName(
            self, "Export view to CSV",
            os.path.join(load_last_dir(), default_name),
            "CSV Files (*.csv);;All Files (*)")
        if not path:
            return
        if not os.path.splitext(path)[1]:
            path += ".csv"

        xs = ref_x[mask]
        ys = [self.plot.datasets[dataset_id]["store"].get(name)[mask]
              for dataset_id, name in selected]
        try:
            with open(path, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                if include_header:
                    writer.writerow(
                        ([x_name] if include_x else []) + headers)
                for i in range(xs.size):
                    row = ["%.12g" % xs[i]] if include_x else []
                    for col in ys:
                        v = col[i]
                        row.append("" if np.isnan(v) else "%.7g" % v)
                    writer.writerow(row)
        except OSError as exc:
            QMessageBox.critical(self, APP_NAME,
                                 "Failed to export:\n%s" % exc)
            return
        save_last_dir(os.path.dirname(path))
        self.status.showMessage(
            "Exported %d rows x %d cols: %s"
            % (xs.size, len(headers) + (1 if include_x else 0),
               os.path.basename(path)))

    def open_project_dialog(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Open Project", load_last_dir(),
            "%s Project (*%s);;All Files (*)" % (APP_NAME, _PROJECT_SUFFIX))
        if not path:
            return
        self._open_project_path(path)

    def _open_project_path(self, path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                state = json.load(f)
        except (OSError, ValueError) as exc:
            QMessageBox.critical(self, APP_NAME,
                                 "Failed to open project:\n%s" % exc)
            return
        if not isinstance(state, dict) or "files" not in state:
            QMessageBox.critical(self, APP_NAME,
                                 "Not a %s project file:\n%s" % (APP_NAME, path))
            return
        save_last_dir(os.path.dirname(path))
        self._apply_project(state, path)

    def _apply_project(self, state, project_path):
        while self.file_tree.topLevelItemCount() > 0:
            dataset_id = self.file_tree.topLevelItem(0).data(
                0, Qt.ItemDataRole.UserRole)
            self._close_file(dataset_id, confirm=False)
        # Closing files leaves the Axis controls alone; clear them so the files
        # coming in do not inherit an X column from the previous session.
        self._x_column = None
        self.cb_X.blockSignals(True)
        self.cb_X.setChecked(False)
        self.cb_X.blockSignals(False)

        missing = []
        for entry in state.get("files", []):
            file_path = entry.get("path", "")
            if file_path and not os.path.isabs(file_path):
                # Relative paths are resolved against the project file's folder.
                file_path = os.path.normpath(os.path.join(
                    os.path.dirname(os.path.abspath(project_path)), file_path))
            if not file_path or not os.path.isfile(file_path):
                missing.append(file_path or "(no path)")
                continue
            no_header = bool(entry.get("no_header", False))
            try:
                store = load_csv(file_path, self.use_cache, no_header=no_header)
            except Exception as exc:                   # noqa: BLE001
                missing.append("%s (%s)" % (file_path, exc))
                continue
            self._add_file(file_path, store, no_header=no_header)
            norm = self._norm_path(file_path)
            wanted = set(entry.get("checked", []))
            # Axis first, so a curve is created on the right ViewBox when its
            # checkbox is ticked below.
            for name, side in entry.get("axis", {}).items():
                if name in store.columns and side == "R":
                    self.plot.set_axis(norm, name, "R")
                    self.file_tree.set_right_axis(norm, name, True)
            for name in wanted:
                self.file_tree.check_column(norm, name)
            for name, hex_color in entry.get("colors", {}).items():
                if name in store.columns:
                    self.plot.set_color_override(norm, name, QColor(hex_color))

        self.file_tree.refresh_colors(self.plot)

        # One shared X column, so the first file that recorded one decides it.
        saved_x = next((entry.get("x_column") for entry in state.get("files", [])
                        if entry.get("x_column")), None)
        self._apply_x_column_to_all(saved_x)

        options = state.get("options", {})
        for checkbox, key in ((self.cb_TS, "timestamp"),
                              (self.cb_fit, "auto_fit"),
                              (self.cb_Regend, "legend"),
                              (self.cb_dots, "dots"),
                              (self.cb_Rink, "link_markers")):
            if key in options:
                checkbox.setChecked(bool(options[key]))

        self._restore_markers(state.get("markers", []))

        index = state.get("current_tab", 0)
        if 0 <= index < self.file_tree.topLevelItemCount():
            self.file_tree.setCurrentItem(self.file_tree.topLevelItem(index))
        # Each file synced its Axis controls as it was added, before this
        # project's X column was applied to it, so refresh them now.
        self._sync_axis_for_dataset(self._current_dataset_id())

        self._restore_window(state.get("window", {}))

        if missing:
            QMessageBox.warning(
                self, APP_NAME,
                "Could not open %d file(s):\n%s" % (len(missing),
                                                    "\n".join(missing)))
        self.status.showMessage(
            "Project loaded: %s  |  %d file(s)"
            % (os.path.basename(project_path),
               self.file_tree.topLevelItemCount()))

    def _restore_markers(self, markers):
        for idx, entry in zip((1, 2), markers):
            path = entry.get("path")
            column = entry.get("column")
            if not path or column is None or path not in self.plot.datasets:
                continue
            if column not in self.plot.datasets[path]["store"].columns:
                continue
            self.plot.set_cursor_column(idx, path, column)
            position = entry.get("position")
            if position is not None:
                self.plot.move_cursor(idx, float(position))
            checkbox = self.cb_R if idx == 1 else self.cb_B
            checkbox.setChecked(bool(entry.get("enabled")))
        self._rebuild_combos()
        self._update_readout()

    def _restore_window(self, window):
        sizes = window.get("splitter")
        if sizes:
            self.splitter.setSizes([int(s) for s in sizes])
        width = window.get("width")
        height = window.get("height")
        if width and height:
            self.setGeometry(int(window.get("x", self.x())),
                             int(window.get("y", self.y())),
                             int(width), int(height))
        if window.get("maximized"):
            self.showMaximized()
        elif self.isMaximized():
            self.showNormal()

    def _close_file(self, dataset_id, confirm=False):
        if dataset_id not in self.plot.datasets:
            return
        if confirm:
            name = os.path.basename(dataset_id)
            reply = QMessageBox.question(
                self, APP_NAME, "Close '%s'?" % name,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if reply != QMessageBox.StandardButton.Yes:
                return

        self.plot.remove_dataset(dataset_id)
        self.file_tree._right_axis = {
            k for k in self.file_tree._right_axis if k[0] != dataset_id}
        self.file_tree.remove_file(dataset_id)
        self.file_tree.refresh_colors(self.plot)
        self._update_close_actions()

        self._rebuild_combos()
        if self.file_tree.topLevelItemCount() == 0:
            self.status.showMessage("No file open")
            self._update_readout()
        else:
            current = self._current_dataset_id()
            if current is not None:
                self._sync_axis_for_dataset(current)
                self._set_status_for_dataset(current)
            self._update_readout()

    def _close_current_file_silent(self):
        dataset_id = self._current_dataset_id()
        if dataset_id is not None:
            self._close_file(dataset_id, confirm=False)

    def _close_current_file_confirm(self):
        dataset_id = self._current_dataset_id()
        if dataset_id is not None:
            self._close_file(dataset_id, confirm=True)

    def _close_all_files_confirm(self):
        count = self.file_tree.topLevelItemCount()
        if count == 0:
            return
        reply = QMessageBox.question(
            self, APP_NAME, "Close all %d files?" % count,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if reply != QMessageBox.StandardButton.Yes:
            return
        while self.file_tree.topLevelItemCount() > 0:
            dataset_id = self.file_tree.topLevelItem(0).data(
                0, Qt.ItemDataRole.UserRole)
            self._close_file(dataset_id, confirm=False)

    def _set_title(self):
        self.setWindowTitle("%s v%s" % (APP_NAME, __version__))

    # -- control callbacks --------------------------------------------------
    def _cursor_column(self, idx):
        combo = self.combo_R if idx == 1 else self.combo_B
        check = self.cb_R if idx == 1 else self.cb_B
        data = combo.currentData()
        if data is None:
            return
        dataset_id, name = data
        self.plot.set_cursor_column(idx, dataset_id, name)
        check.setChecked(True)
        # Showing the curve a marker tracks matches graphCSV.py's behaviour.
        self.file_tree.check_column(dataset_id, name)

    def _apply_x_column_to_all(self, name):
        """Put every open file on the same X column, by name.

        A file that has no column of that name falls back to its row index.
        """
        self._x_column = name or None
        for dataset_id, ds in self.plot.datasets.items():
            wanted = (self._x_column
                      if self._x_column in ds["store"].columns else None)
            self.plot.set_x_column(dataset_id, wanted)
        # Each set_x_column call above already unstuck its own dataset's
        # curves; refit once more now that every curve reports real bounds
        # again, so multi-file views end up sized to all of them together.
        if len(self.plot.datasets) > 1:
            self.plot.auto_range_x()

    def _x_axis_toggled(self, on):
        data = self.combo_X.currentData()
        if data is None:
            return
        self._apply_x_column_to_all(data[1] if on else None)
        self._sync_axis_for_dataset(self._current_dataset_id())

    def _x_column_selected(self):
        data = self.combo_X.currentData()
        if data is None:
            return
        self.cb_X.blockSignals(True)
        self.cb_X.setChecked(True)
        self.cb_X.blockSignals(False)
        self._apply_x_column_to_all(data[1])

    def _update_readout(self):
        data = self.plot.readout()
        rows = []
        for idx, tag in ((1, "red"), (2, "blue")):
            on, x, y, label = data[idx]
            rows.append(("%s (%s)" % (label or "-", tag), "x",
                         _fmt(x) if on else "-", "y", _fmt(y) if on else "-"))
        on, dx, dy = data["delta"]
        rows.append(("delta", "dx", _fmt(dx) if on else "-",
                     "dy", _fmt(dy) if on else "-"))

        name_width = max(len(r[0]) for r in rows)
        value_width = max(len(r[2]) for r in rows)
        colors = ("#ff4444", "#4488ff", None)
        lines = []
        for color, row in zip(colors, rows):
            name, x_tag, x_val, y_tag, y_val = row
            text = html.escape("%-*s  %2s=%-*s  %2s=%s"
                               % (name_width, name, x_tag, value_width, x_val,
                                  y_tag, y_val))
            if color:
                lines.append('<span style="color:%s;">%s</span>' % (color, text))
            else:
                lines.append(text)
        self.readout_label.setText(
            "<pre style='margin:0;'>%s</pre>" % "\n".join(lines))

    def show_about(self):
        from PyQt6.QtCore import QT_VERSION_STR
        dataset_id = self._current_dataset_id()
        if dataset_id is not None and dataset_id in self.plot.datasets:
            backend = self.plot.datasets[dataset_id]["store"].backend
        elif self.plot.datasets:
            backend = next(iter(self.plot.datasets.values()))["store"].backend
        else:
            backend = "-"
        QMessageBox.about(
            self, "About %s" % APP_NAME,
            "%s  version %s\n\n"
            "Qt %s / pyqtgraph %s / pyarrow %s\n"
            "loader backend: %s\n\n"
            "Cache: %s"
            % (APP_NAME, __version__, QT_VERSION_STR, pg.__version__,
               pa.__version__, backend,
               _CACHE_DIR if self.use_cache else "disabled"))


def _combo_index_of(combo, key):
    """QComboBox.findData compares wrapped Python objects by identity, so the
    (dataset_id, column) keys have to be matched by value here."""
    for i in range(combo.count()):
        if combo.itemData(i) == key:
            return i
    return -1


def _fmt(value):
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return "-"
    return "%.6g" % value


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
def _set_app_icon(app):
    icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "waveform.png")
    if not os.path.exists(icon_path):
        return
    icon = QIcon()
    base = QPixmap(icon_path)
    for size in (16, 32, 48, 64, 128, 256):
        icon.addPixmap(base.scaled(
            size, size,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation))
    app.setWindowIcon(icon)
    try:                                               # Windows taskbar icon
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "%s.app" % APP_NAME)
    except Exception:                                  # noqa: BLE001
        pass


def main(argv=None):
    parser = argparse.ArgumentParser(description="Plot a CSV file")
    parser.add_argument("datafile", nargs="?", default=None,
                        help="CSV file to open (optional)")
    parser.add_argument("-t", action="store_true", help="transpose data")
    parser.add_argument("--no-cache", action="store_true",
                        help="do not read or write the Parquet cache")
    parser.add_argument("--version", action="version",
                        version="%s %s" % (APP_NAME, __version__))
    args = parser.parse_args(argv)

    store = None
    path = ""
    if args.datafile:
        if not os.path.isfile(args.datafile):
            parser.error("no such file: %s" % args.datafile)
        save_last_dir(os.path.dirname(os.path.abspath(args.datafile)))
        try:
            store = load_csv(args.datafile, use_cache=not args.no_cache)
            if args.t:
                store = transpose_store(store)
        except Exception as exc:                       # noqa: BLE001
            parser.error("cannot read %s: %s" % (args.datafile, exc))
        path = args.datafile

    app = QApplication(sys.argv)
    # Must be set before the first window is created: Qt derives WM_CLASS from
    # the application name, and desktop shells match that (and desktopFileName)
    # against run_plotcsv.desktop to pick the taskbar/dock icon.
    # No setApplicationDisplayName here: Qt would append it to every window
    # title, which duplicates the name already in setWindowTitle().
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setDesktopFileName(APP_NAME)
    _set_app_icon(app)
    window = MainWindow(store, path, use_cache=not args.no_cache)
    window.showMaximized()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
