"""Named numerical tables and independent X/Y selection for measurement files."""
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox
import numpy as np
from live_plot import LivePlot
from ui_layout import ScrollablePage, fit_to_screen

INDEX = 'Номер точки'
TIME = 'Время t, с'
VOLT = 'Напряжение E, В'
FREQ = 'Частота F, Гц'
REAL = 'Re(Z), мОм'


def fixed_times(rows):
    return np.asarray([r[3] if len(r)>3 else np.nan for r in rows], dtype=float)


def preset(app, kind, by_index=False):
    ocv = kind == 'ocv'
    labels = (TIME, 'E, В') if ocv else (INDEX if by_index else TIME, REAL)
    title = 'OCV · E(t)' if ocv else ('IMP · Re по номеру точки' if by_index else 'IMP · Re(t)')
    missing = []
    series, selected = [], set()
    for (name, group, rows), enabled in zip(app.data, app.vars):
        if group != kind or not rows:
            continue
        xy = np.array([row[:2] for row in rows], dtype=float)
        if not ocv:
            xy[:, 1] *= 1000
            if by_index:
                xy[:, 0] = np.arange(1, len(rows) + 1)
            else:
                xy[:, 0] = fixed_times(rows)
                valid = np.isfinite(xy[:, 0])
                if not valid.all():
                    missing.append(f'{name} — {int((~valid).sum())} из {len(rows)}')
                if not valid.any():
                    continue
        series.append((name, kind, xy))
        if enabled.get():
            selected.add(name)
    if missing:
        messagebox.showwarning('Re(t)', 'Точки без времени не показаны. Все точки доступны по номеру.\n'
                               + '\n'.join(missing), parent=app.root)
        if not selected:
            return
    return LivePlot(app, kind, series=series, selected=selected, labels=labels, title=title)


def number(value):
    try:
        return float(value.replace(',', '.'))
    except (ValueError, AttributeError):
        return np.nan


def columns(labels, values):
    result = {INDEX: np.arange(1, len(values) + 1)}
    for label, data in zip(labels, values.T):
        if np.isfinite(data).any():
            unique = label
            suffix = 2
            while unique in result:
                unique = f'{label} ({suffix})'
                suffix += 1
            result[unique] = data
    return result


DTA_LABELS = {
    'pt': 'Номер записи', 't': 'Время', 'time': 'Время', 'freq': 'Частота',
    'vf': 'Напряжение', 'vm': 'Напряжение', 'im': 'Ток', 'idc': 'Постоянный ток',
    'vdc': 'Постоянное напряжение', 'zreal': 'Re(Z)', 'zimag': 'Im(Z)',
    'zmod': 'Модуль Z', 'zphz': 'Фаза Z', 'ierange': 'Диапазон тока',
    'ach': 'Доп. канал', 'over': 'Перегрузка', 'zsig': 'Амплитуда сигнала',
    'pwr': 'Мощность', 'temp': 'Температура', 'sig': 'Сигнал',
}
UNITS = {'s': 'с', 'hz': 'Гц', 'v': 'В', 'a': 'А', 'ohm': 'Ом', 'bits': 'бит',
         'v vs. ref.': 'В относительно эл. сравнения', '#': '', 'w': 'Вт', 'deg c': '°C'}


def ndat_table(info):
    from ndat_import import database, identifier
    table = 'N1200WorkList' if info.role == 'voltage' else 'work_list'
    names = {'SysTimeF': 'Время SysTimeF, сут', 'ID': 'Номер записи ID',
             'AValue': 'Ток AValue, А', 'VValue': 'Напряжение VValue, В',
             'PValue': 'Мощность PValue, Вт', 'RValue': 'Сопротивление RValue, Ом',
             'Ah': 'Заряд, А·ч', 'Wh': 'Энергия, Вт·ч'}
    names.update({col: f'Напряжение {ch}, мВ' for ch, col in info.channels.items()})
    with database(info.path) as db:
        fields = [r[1] for r in db.execute(f'PRAGMA table_info({table})')
                  if r[2].upper().startswith(('INT','DOUBLE','REAL','FLOAT','NUMERIC'))]
        preferred = list(info.channels.values()) if info.role == 'voltage' else ['AValue','VValue','PValue','RValue']
        fields = list(dict.fromkeys([f for f in preferred if f in fields]+fields))
        query = f'SELECT {",".join(map(identifier,fields))} FROM {table} ORDER BY SysTimeF,ID'
        values = np.asarray(db.execute(query).fetchall(), dtype=float)
    if not values.size:
        raise ValueError('В таблице NDAT нет измерений.')
    result = columns([names.get(f, f) for f in fields], values)
    elapsed = (values[:,fields.index('SysTimeF')] - info.start/86400)*86400
    return {INDEX: result[INDEX], TIME: elapsed, **result}


def dta_tables(path):
    lines = path.read_text(encoding='latin1').splitlines()
    result = {}
    for i, line in enumerate(lines[:-3]):
        parts = line.split()
        if len(parts) < 2 or parts[1].upper() != 'TABLE':
            continue
        keys = lines[i+1].strip().split()
        units = lines[i+2].lstrip('\t').split('\t')
        labels = []
        for j, key in enumerate(keys):
            unit = units[j].strip() if j < len(units) else ''
            unit = UNITS.get(unit.lower(), unit)
            desc = DTA_LABELS.get(key.lower())
            label = f'{desc} [{key}]' if desc else key
            labels.append(label + (', ' + unit if unit else ''))
        rows = []
        for row in lines[i+3:]:
            fields = row.strip().split('\t')
            if not row.strip():
                continue
            if not fields[0].isdigit():
                break
            rows.append([number(v) for v in fields[:len(keys)]] + [np.nan] * max(0, len(keys)-len(fields)))
        if rows:
            name = parts[0].upper()
            if name in result:
                name += f' (строка {i+1})'
            result[name] = columns(labels, np.asarray(rows))
    return result


def tables_for(app, item):
    name, kind, data = item
    path = Path(app.source_paths[name])
    if name in app.ndat_sources:
        values = np.asarray(data, dtype=float).copy()
        values[:, 2] *= -1
        return {'NDAT · ВАХ': columns([TIME, VOLT, 'Ток I, А'], values)}
    if kind == 'ndat_source':
        info = app.ndat_catalog[app.source_paths[name]]
        return {'NDAT · измерения': ndat_table(info)}
    if path.suffix.lower() == '.dta':
        result = dta_tables(path)
        # Keep the instrument's raw columns, including the sign of Zimag.
        for table in result.values():
            for key, values in list(table.items()):
                if key.lower().endswith('[zreal], ом'):
                    table[REAL] = values * 1000
                elif key.lower().endswith('[zimag], ом'):
                    table['−Im(Z), мОм'] = -values * 1000
        return result
    groups = {'dp': [], 'dz': []}
    for line in path.read_text(encoding='latin1').splitlines():
        key = line[:2].lower()
        if key in groups and line[2:3].isspace():
            groups[key].append([number(v) for v in line[2:].split()])
    result = {}
    for key in ('dz', 'dp'):
        rows = groups[key]
        if not rows:
            continue
        width = max(map(len, rows))
        values = np.array([r + [np.nan]*(width-len(r)) for r in rows])
        labels = [TIME, VOLT, 'Ток I из файла, А'] if key == 'dp' else [FREQ, 'Re(Z), Ом', '−Im(Z), Ом']
        labels.extend(f'{key} · столбец {j+1}' for j in range(3, width))
        table = columns(labels, values)
        if key == 'dz' and width >= 3:
            if kind == 'fixed' and len(rows) == len(data):
                times = fixed_times(data)
                if np.isfinite(times).any():
                    table[TIME] = times
            table[REAL] = values[:, 1] * 1000
            table['−Im(Z), мОм'] = values[:, 2] * 1000
        if key == 'dp' and kind == 'vax' and len(rows) == len(data):
            table['Ток I как на ВАХ, А'] = -np.asarray(data)[:, 2]
        result['dp · время, напряжение и ток' if key == 'dp' else 'dz · импеданс'] = table
    return result


def pairs(table, x, y):
    xy = np.column_stack((table[x], table[y]))
    valid = xy[np.isfinite(xy).all(axis=1)]
    if not len(valid):
        raise ValueError('Нет строк, где обе выбранные величины имеют числовые значения.')
    return valid


class ColumnDialog:
    def __init__(self, app, group=None):
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.title('Расширенный режим · график по столбцам')
        fit_to_screen(self.win, 810, 535)
        body = ScrollablePage(self.win).content
        host = ttk.Frame(body, padding=12)
        host.pack(fill='both', expand=True)
        host.columnconfigure(1, weight=1)
        self.boxes = []
        for i, title in enumerate(('Файл', 'Таблица', 'Ось X', 'Ось Y')):
            ttk.Label(host, text=title).grid(row=i, column=0, sticky='w', padx=(0, 12))
            box = ttk.Combobox(host, state='readonly', width=35)
            box.grid(row=i, column=1, sticky='ew', pady=4)
            self.boxes.append(box)
        self.file, self.source, self.x, self.y = self.boxes
        ttk.Button(host, text='⇅  Поменять оси', command=self.swap).grid(row=2, column=2, rowspan=2, padx=(10, 0))
        self.file.grid_configure(columnspan=2)
        self.source.grid_configure(columnspan=2)
        self.multi = tk.BooleanVar(value=False)
        self.points = tk.BooleanVar(value=False)
        ttk.Checkbutton(host, text='Добавить отмеченные файлы с этой таблицей и столбцами',
                        variable=self.multi).grid(row=4, column=0, columnspan=2, sticky='w', pady=6)
        ttk.Checkbutton(host, text='Только точки', variable=self.points).grid(row=4, column=2)
        self.status = ttk.Label(host, foreground='#425973', wraplength=680)
        self.status.grid(row=5, column=0, columnspan=3, sticky='w', pady=6)
        self.preview = ttk.Treeview(host, show='headings', height=6)
        self.preview.grid(row=6, column=0, columnspan=3, sticky='ew')
        bar = ttk.Scrollbar(host, orient='horizontal', command=self.preview.xview)
        bar.grid(row=7, column=0, columnspan=3, sticky='ew')
        self.preview.configure(xscrollcommand=bar.set)
        self.button = ttk.Button(host, text='Построить график', command=self.draw)
        self.button.grid(row=8, column=0, columnspan=3, sticky='e', pady=10)
        self.items = list(app.data)
        self.file['values'] = [d[0] for d in self.items]
        selected = [int(i) for k, table in app.group_lists.items() if not group or group == k
                    for i in table.selection()]
        default = next((i for i, d in enumerate(self.items) if app.file_group(d) == group), 0)
        self.file.current(selected[0] if selected else default)
        self.file.bind('<<ComboboxSelected>>', self.load)
        self.source.bind('<<ComboboxSelected>>', self.refresh)
        self.load()
        app.interface_scale.apply_widgets(self.win)

    def swap(self):
        x, y = self.x.get(), self.y.get()
        self.x.set(y)
        self.y.set(x)

    def load(self, event=None):
        self.preview.delete(*self.preview.get_children())
        self.preview.configure(columns=())
        self.button.configure(state='disabled')
        for box in self.boxes[1:]:
            box.set('')
            box['values'] = ()
        try:
            self.tables = tables_for(self.app, self.items[self.file.current()])
            if not self.tables:
                raise ValueError('В файле нет таблиц с числовыми измерениями.')
        except Exception as exc:
            self.status.configure(text=str(exc))
            return
        self.source['values'] = list(self.tables)
        self.source.set('ZCURVE' if 'ZCURVE' in self.tables else next(iter(self.tables)))
        self.refresh()

    def refresh(self, event=None):
        table = self.tables[self.source.get()]
        labels = list(table)
        for box in (self.x, self.y):
            box['values'] = labels
        self.x.set(next((k for k in labels if k == FREQ or '[freq]' in k.lower() or k.startswith('Время ')), labels[1] if len(labels)>2 else INDEX))
        self.y.set(REAL if REAL in labels else next((k for k in labels if k == VOLT or '[vf]' in k.lower()), labels[min(2, len(labels)-1)]))
        if self.items[self.file.current()][1] == 'fixed' and REAL in table:
            self.x.set(next((k for k in labels if k.startswith('Время ')), INDEX))
        self.points.set(False)
        self.preview.delete(*self.preview.get_children())
        ids = [str(i) for i in range(len(labels))]
        self.preview.configure(columns=ids)
        for col, label in zip(ids, labels):
            self.preview.heading(col, text=label)
            self.preview.column(col, width=max(125, len(label)*10+20), stretch=False)
        count = len(table[INDEX])
        for i in range(min(count, 6)):
            self.preview.insert('', 'end', values=[f'{v[i]:.9g}' if np.isfinite(v[i]) else '—' for v in table.values()])
        self.preview.xview_moveto(0)
        self.status.configure(text=f'Строк в таблице: {count}. Показаны первые {min(count, 6)}. Строки без чисел по X или Y пропускаются.')
        self.button.configure(state='normal')

    def draw(self):
        x, y = self.x.get(), self.y.get()
        key = self.source.get()
        item = self.items[self.file.current()]
        try:
            xy = pairs(self.tables[key], x, y)
        except ValueError as exc:
            messagebox.showwarning('Выбор столбцов', str(exc), parent=self.win)
            return
        series = [(item[0], 'columns', xy)]
        skipped = 0
        if self.multi.get():
            for other, checked in zip(self.app.data, self.app.vars):
                if not checked.get() or other[0] == item[0]:
                    continue
                try:
                    other_xy = pairs(tables_for(self.app, other)[key], x, y)
                    series.append((other[0], 'columns', other_xy))
                except (KeyError, ValueError, OSError):
                    skipped += 1
        self.status.configure(text=f'Кривых: {len(series)}. Пропущено несовместимых файлов: {skipped}.')
        return LivePlot(self.app, 'columns', series=series, selected={d[0] for d in series},
                        labels=(x, y), title=f'{y} от {x}', points=self.points.get())
