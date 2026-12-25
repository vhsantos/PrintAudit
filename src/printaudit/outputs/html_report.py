"""HTML report generator."""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

from ..analysis import AnalysisReport
from ..analysis.aggregator import only_unknown
from ..formatting import format_currency, format_date
from ..periods import dated_name
from .base import OutputModule, register_output

# Pinned so the CDN can't swap the script; bump both together
CHARTJS_URL = (
    "https://cdn.jsdelivr.net/npm/chart.js@4.6.4/dist/chart.umd.min.js"
)
CHARTJS_SRI = (
    "sha384-QNblkbyxBIEDBeWMlGbRmPym07awAt0w3j/IL6gBfgQ85NJYarUUYonyyUpT8zPS"
)


@register_output("html")
class HtmlOutput(OutputModule):
    def render(self, report: AnalysisReport) -> None:
        path = dated_name(
            Path(self.context.config.html_path), self.context.label
        )
        path.parent.mkdir(parents=True, exist_ok=True)

        template = self._build_template(report)
        path.write_text(template, encoding="utf-8")
        self.context.attachments.append(str(path))

    def _build_template(self, report: AnalysisReport) -> str:
        totals = report.totals
        summary = {
            "requests": totals.requests,
            "pages": totals.pages,
            "start": format_date(totals.first_event),
            "end": format_date(totals.last_event),
        }
        data = {
            "queue": [vars(stat) for stat in report.queue_stats],
            "users": [vars(stat) for stat in report.user_stats],
            "hourly": [vars(point) for point in report.hourly],
            "daily": [vars(point) for point in report.daily],
            "job_buckets": [vars(bucket) for bucket in report.job_buckets],
            "copy_buckets": [vars(bucket) for bucket in report.copy_buckets],
            "cost": [
                {
                    "label": stat.label,
                    "pages": stat.pages,
                    "amount": format_currency(
                        stat.amount,
                        self.context.config.currency_symbol,
                        self.context.config.currency_code,
                    ),
                    "amount_value": stat.amount,
                    "per_user": stat.per_user,
                    "per_queue": stat.per_queue,
                }
                for stat in report.cost_stats
            ],
            "clients": [vars(stat) for stat in report.client_stats],
            "document_types": [vars(stat) for stat in report.document_types],
            "media": [vars(stat) for stat in report.media_stats],
            "duplex": [vars(stat) for stat in report.duplex_stats],
        }
        data_json = _script_safe_json(data)

        row_limit = self.context.config.cli_max_rows

        # Choose chart implementation: external Chart.js or built-in canvas.
        if getattr(self.context.config, "html_use_chartjs", False):
            charts_block = f"""
  <script src="{CHARTJS_URL}"
          integrity="{CHARTJS_SRI}"
          crossorigin="anonymous"></script>
  <script>
    const data = {data_json};

    function barChart(id, labels, values) {{
      const canvas = document.getElementById(id);
      if (!canvas || !labels.length) return;
      const style = getComputedStyle(document.body);
      Chart.defaults.color = style.getPropertyValue('--fg').trim();
      new Chart(canvas, {{
        type: 'bar',
        data: {{
          labels: labels,
          datasets: [{{
            label: 'Pages',
            data: values,
            backgroundColor: style.getPropertyValue('--bar').trim()
          }}]
        }},
        options: {{
          responsive: true,
          maintainAspectRatio: false,
          plugins: {{ legend: {{ display: false }} }}
        }}
      }});
    }}

    document.addEventListener('DOMContentLoaded', function() {{
      const queue = data.queue.slice(0, 10);
      barChart('queueChart', queue.map(r => r.queue), queue.map(r => r.pages));
      barChart('hourlyChart', data.hourly.map(p => p.key),
               data.hourly.map(p => p.pages));
      barChart('dailyChart', data.daily.map(p => p.key.slice(5)),
               data.daily.map(p => p.pages));
    }});
  </script>"""
        else:
            charts_block = f"""
  <script>
    const data = {data_json};

    function drawBarChart(ctxId, labels, values) {{
      const canvas = document.getElementById(ctxId);
      if (!canvas || !labels.length) return;

      const ctx = canvas.getContext('2d');
      const dpr = window.devicePixelRatio || 1;

      // Get the display size in CSS pixels
      const rect = canvas.getBoundingClientRect();
      const displayWidth = Math.floor((rect.width || 600) * dpr);
      const displayHeight = Math.floor((rect.height || 160) * dpr);

      // Resize internal buffer if needed, then scale to DPR
      if (canvas.width !== displayWidth || canvas.height !== displayHeight) {{
        canvas.width = displayWidth;
        canvas.height = displayHeight;
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      }}

      const cssWidth = rect.width || 600;
      const cssHeight = rect.height || 160;

      ctx.clearRect(0, 0, cssWidth, cssHeight);
      const maxVal = Math.max(...values, 1);
      const barWidth = cssWidth / labels.length;

      const style = getComputedStyle(document.body);
      const barColor = style.getPropertyValue('--bar').trim();
      const textColor = style.getPropertyValue('--fg').trim();
      ctx.textBaseline = 'top';

      // Adapt font size and label density to available bar width
      const baseFontSize = Math.max(8, Math.min(12, barWidth * 0.4));
      ctx.font = baseFontSize + 'px sans-serif';

      // Gutter and label spacing scale so long histories stay readable
      const gutter = Math.min(8, barWidth * 0.2);
      const labelStep = Math.max(1, Math.ceil(36 / barWidth));

      labels.forEach((label, index) => {{
        const value = values[index];
        const barHeight = (value / maxVal) * (cssHeight - 28);
        const x = index * barWidth + gutter / 2;
        const y = cssHeight - barHeight - 20;

        ctx.fillStyle = barColor;
        ctx.fillRect(x, y, barWidth - gutter, barHeight);

        if (index % labelStep !== 0) {{
          return;
        }}

        // Label may use the room of the bars it skips
        const maxLabelWidth = barWidth * labelStep - gutter;
        let text = label;
        while (text.length > 0 &&
               ctx.measureText(text).width > maxLabelWidth) {{
          text = text.slice(0, -1);
        }}
        if (text !== label && text.length > 1) {{
          text = text.slice(0, -1) + "…";
        }}
        const textWidth = ctx.measureText(text).width;
        // Keep wide labels inside the canvas on both edges
        const textX = Math.max(0, Math.min(
          x + (barWidth - gutter - textWidth) / 2, cssWidth - textWidth));
        const textY = cssHeight - 15;
        ctx.fillStyle = textColor;
        ctx.fillText(text, textX, textY);
      }});
    }}

    document.addEventListener('DOMContentLoaded', function() {{
      const queueLabels = data.queue.slice(0, 10).map(row => row.queue);
      const queuePages = data.queue.slice(0, 10).map(row => row.pages);
      drawBarChart('queueChart', queueLabels, queuePages);

      const hourlyLabels = data.hourly.map(point => point.key);
      const hourlyPages = data.hourly.map(point => point.pages);
      drawBarChart('hourlyChart', hourlyLabels, hourlyPages);

      const dailyLabels = data.daily.map(point => point.key.slice(5));
      const dailyPages = data.daily.map(point => point.pages);
      drawBarChart('dailyChart', dailyLabels, dailyPages);
    }});
  </script>"""

        warnings_block = "".join(
            f'<p class="note">{html.escape(warning)}</p>'
            for warning in report.warnings
        )
        breakdowns = [
            ("Media", "Media", report.media_stats, data["media"], None),
            (
                "Clients",
                "Client",
                report.client_stats,
                data["clients"],
                row_limit,
            ),
            (
                "Document Types",
                "Extension",
                report.document_types,
                data["document_types"],
                None,
            ),
            ("Duplex", "Mode", report.duplex_stats, data["duplex"], None),
        ]
        # The default CUPS log often has no media or sides at all
        media_block = (
            "".join(
                f"<h3>{title}</h3>"
                + self.table_html(
                    [header, "Pages"], rows[:limit], ["label", "pages"]
                )
                for title, header, stats, rows, limit in breakdowns
                if not only_unknown(stats)
            )
            or "<p>(no data)</p>"
        )

        return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta name="color-scheme" content="light dark" />
  <title>PrintAudit Report</title>
  <style>
    :root {{ --bg:#f5f5f5; --card:#fff; --fg:#222; --muted:#ddd; --bar:#4a90e2; --note:#fff4d6; }}
    @media (prefers-color-scheme: dark) {{
      :root {{ --bg:#16181c; --card:#22252b; --fg:#e4e6eb; --muted:#3a3f47; --bar:#5b9ef0; --note:#4a3f1c; }}
    }}
    body {{ font-family: Arial, sans-serif; margin: 2rem; background:var(--bg); color:var(--fg); }}
    section {{ margin-bottom: 2rem; background:var(--card); padding:1rem 1.5rem; border-radius:8px; box-shadow:0 1px 3px rgba(0,0,0,0.1); overflow-x:auto; }}
    table {{ width:100%; border-collapse:collapse; margin-top:1rem; }}
    th, td {{ text-align:left; padding:0.35rem 0.5rem; border-bottom:1px solid var(--muted); }}
    button.sort {{ all:unset; cursor:pointer; font-weight:bold; }}
    button.sort:focus-visible {{ outline:2px solid var(--bar); }}
    th[aria-sort="ascending"]::after {{ content:" ▲"; }}
    th[aria-sort="descending"]::after {{ content:" ▼"; }}
    h1 {{ margin-bottom:0; }}
    .note {{ background:var(--note); padding:0.5rem 1rem; border-radius:6px; }}
    .chart-container {{ position:relative; width:100%; height:200px; }}
    canvas {{ display:block; width:100%; max-width:100%; height:100%; }}
    @media (max-width: 600px) {{
      body {{ margin: 0.5rem; }}
      section {{ padding:0.75rem; }}
    }}
  </style>
</head>
<body>
  <h1>PrintAudit Executive Summary</h1>
  <p>Requests: {summary["requests"]} | Pages: {summary["pages"]} | Window: {summary["start"]} → {summary["end"]}</p>
  {warnings_block}

  <section>
    <h2>Queue Analysis</h2>
    <div class="chart-container">
      <canvas id="queueChart"></canvas>
    </div>
    {self.table_html(["Queue", "%Req", "%Pages", "Req", "Pages"], data["queue"][:10], ["queue", "requests_pct", "pages_pct", "requests", "pages"])}
  </section>

  <section>
    <h2>User Analysis</h2>
    {self.table_html(["User", "Requests", "Pages", "Pages/Request"], data["users"][:row_limit], ["user", "requests", "pages", "pages_per_request"])}
  </section>

  <section>
    <h2>Temporal Analysis</h2>
    <h3>By hour</h3>
    <div class="chart-container">
      <canvas id="hourlyChart" aria-hidden="true"></canvas>
    </div>
    <details>
      <summary>Hourly table</summary>
      {self.hourly_table(report)}
    </details>
    <h3>By day</h3>
    <div class="chart-container">
      <canvas id="dailyChart" aria-hidden="true"></canvas>
    </div>
    <details>
      <summary>Daily table</summary>
      {self.table_html(["Date", "Requests", "Pages"], data["daily"], ["key", "requests", "pages"])}
    </details>
  </section>

  <section>
    <h2>Job & Copy Distribution</h2>
    {self.table_html(["Bucket", "% Requests", "Requests"], data["job_buckets"], ["label", "pct_requests", "request_count"])}
    <h3>Copies</h3>
    {self.table_html(["Bucket", "% Requests", "Requests"], data["copy_buckets"], ["label", "pct_requests", "request_count"])}
  </section>

  <section>
    <h2>Cost Analysis</h2>
    {self.table_html(["Label", "Pages", "Amount", "Top Users", "Top Queues"], data["cost"], ["label", "pages", "amount", "per_user", "per_queue"], {"amount": "amount_value"})}
  </section>

  <section>
    <h2>Media & Clients</h2>
    {media_block}
  </section>

{charts_block}
{SORT_SCRIPT}
</body>
</html>
"""  # noqa: E501,E231

    @classmethod
    def hourly_table(cls, report: AnalysisReport) -> str:
        work = {True: "yes", False: "no", None: ""}
        return cls.table_html(
            ["Hour", "Requests", "Pages", "Work hours"],
            [
                {**vars(point), "work": work[point.within_hours]}
                for point in report.hourly
            ],
            ["key", "requests", "pages", "work"],
        )

    @staticmethod
    def table_html(
        headers: list[str],
        rows: list[dict[str, Any]],
        keys: list[str],
        sort_values: dict[str, str] | None = None,
    ) -> str:
        if not rows:
            return "<p>(no data)</p>"
        # Raw values let formatted cells (e.g. currency) sort as numbers
        sort_keys = [(sort_values or {}).get(key, key) for key in keys]
        numeric = [
            all(_is_number(row.get(sort_key)) for row in rows)
            for sort_key in sort_keys
        ]
        head = "".join(
            f'<th data-type="{"number" if is_num else "text"}">'
            f"{html.escape(header)}</th>"
            for header, is_num in zip(headers, numeric, strict=True)
        )
        body_rows = []
        for row in rows:
            cells = []
            for key, sort_key, is_num in zip(
                keys, sort_keys, numeric, strict=True
            ):
                value = row.get(key, "")
                if isinstance(value, list):
                    if value and isinstance(value[0], (list, tuple)):
                        value = ", ".join(f"{a}:{b}" for a, b in value)
                    else:
                        value = ", ".join(str(item) for item in value)
                attr = f' data-value="{row[sort_key]}"' if is_num else ""
                cells.append(f"<td{attr}>{html.escape(str(value))}</td>")
            body_rows.append("<tr>" + "".join(cells) + "</tr>")
        body = "".join(body_rows)
        return (
            f"<table><thead><tr>{head}</tr></thead>"
            f"<tbody>{body}</tbody></table>"
        )


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _script_safe_json(data: object) -> str:
    """JSON that can't close the surrounding <script> tag."""

    return (
        json.dumps(data)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


# Buttons are added here so sorting works from the keyboard too
SORT_SCRIPT = """  <script>
    document.querySelectorAll('table').forEach(function(table) {
      const headers = table.querySelectorAll('th');
      headers.forEach(function(th, col) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'sort';
        button.textContent = th.textContent;
        th.textContent = '';
        th.appendChild(button);
        const numeric = th.dataset.type === 'number';
        button.addEventListener('click', function() {
          const asc = th.getAttribute('aria-sort') !== 'ascending';
          headers.forEach(h => h.removeAttribute('aria-sort'));
          th.setAttribute('aria-sort', asc ? 'ascending' : 'descending');
          const body = table.tBodies[0];
          const rows = Array.from(body.rows);
          const cell = r => r.cells[col];
          rows.sort(function(a, b) {
            const cmp = numeric
              ? parseFloat(cell(a).dataset.value) - parseFloat(cell(b).dataset.value)
              : cell(a).textContent.trim().localeCompare(cell(b).textContent.trim());
            return asc ? cmp : -cmp;
          });
          rows.forEach(r => body.appendChild(r));
        });
      });
    });
  </script>"""  # noqa: E501
