"""Native Sheets text shaping inside the supervised network child."""
import math
from urllib.parse import quote

MAX_TABS = 20
MAX_CELLS = 50_000
MAX_TEXT_CHARS = 500_000


class SheetBudgetError(ValueError):
    pass


def collect_sheet_text(file_id, request):
    base = 'https://sheets.googleapis.com/v4/spreadsheets/' + quote(file_id, safe='')
    metadata = request(base, {'fields': 'sheets.properties.title'})
    tabs = metadata.get('sheets', [])
    if not isinstance(tabs, list): raise ValueError('Invalid sheet tabs.')
    if len(tabs) > MAX_TABS: raise SheetBudgetError('Sheet tab budget exceeded.')
    sections = []; cells = 0; characters = 0
    for tab in tabs:
        title = tab['properties']['title']
        if not isinstance(title, str): raise ValueError('Invalid sheet title.')
        quoted = "'" + title.replace("'", "''") + "'"
        response = request(base + '/values/' + quote(quoted, safe=''), {})
        values = response.get('values', [])
        if not isinstance(values, list): raise ValueError('Invalid sheet values.')
        if not values: continue
        rows = []
        header = f'[시트: {title}]\n'
        characters += len(header) + 2
        for row in values:
            if not isinstance(row, list): raise ValueError('Invalid sheet row.')
            cells += max(1, len(row))
            if cells > MAX_CELLS: raise SheetBudgetError('Sheet cell budget exceeded.')
            for cell in row:
                if not isinstance(cell, (str, int, float, bool)) or isinstance(cell, float) and not math.isfinite(cell):
                    raise ValueError('Invalid sheet cell.')
            text = '\t'.join(str(cell) for cell in row)
            characters += len(text) + 1
            if characters > MAX_TEXT_CHARS: raise SheetBudgetError('Sheet text budget exceeded.')
            rows.append(text)
        sections.append(header + '\n'.join(rows))
    return '\n\n'.join(sections)
