"""The row that a cited line belongs to, and the lines that give its figures a meaning."""

import pytest

from local_crawler.source_parts import Line, table_context

CELLS = """before
<table>
<thead>
<tr>
<th rowspan="2">Pollutant</th>
<th colspan="2">Guideline</th>
</tr>
<tr>
<th>2005</th>
<th>2021</th>
</tr>
</thead>
<tbody>
<tr>
<td rowspan="2">PM<sub>2.5</sub>
</td>
<td>10</td>
<td>5</td>
</tr>
<tr>
<td>25</td>
<td>15</td>
</tr>
<tr>
<td>Ozone</td>
<td>100</td>
</tr>
</tbody>
</table>
after"""
ROWS = """<table>
<tr><th>Pollutant</th><th>Time</th><th>2005</th></tr>
<tr><td>PM2.5</td><td>Annual</td><td>10</td></tr>
<tr><td></td><td>24-hour</td><td>25</td></tr>
</table>
after"""
MARKDOWN = """| Pollutant | Time | 2005 |
| --- | --- | --- |
| PM2.5 | Annual | 10 |
|  | 24-hour | 25 |

a | b"""


@pytest.mark.parametrize("text, number, row, frame", [
    (CELLS, 22, range(20, 24), [*range(2, 14), 15]), (CELLS, 18, range(14, 20), range(2, 14)),
    (CELLS, 26, range(24, 28), range(2, 14)), (CELLS, 1, [1], []), (CELLS, 30, [30], []),
    (ROWS, 4, [4], [1, 2, 3]), (ROWS, 3, [3], [1, 2]), (ROWS, 6, [6], []),
    (MARKDOWN, 4, [4], [1, 2, 3]), (MARKDOWN, 3, [3], [1, 2]), (MARKDOWN, 6, [6], []),
], ids=lambda v: "" if isinstance(v, str) else None)
def test_row_and_frame(text, number, row, frame):
    lines = [Line(n, line, n) for n, line in enumerate(text.split("\n"), 1) if line]
    found = table_context(lines, next(i for i, line in enumerate(lines) if line.number == number))
    assert [[line.number for line in part] for part in found] == [list(row), list(frame)]
