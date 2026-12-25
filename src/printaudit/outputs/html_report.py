"""HTML report generator."""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

from ..analysis import AnalysisReport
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
    document.addEventListener('DOMContentLoaded', function() {{
      const queueCtx = document.getElementById('queueChart');
      if (queueCtx) {{
        new Chart(queueCtx, {{
          type: 'bar',
          data: {{
            labels: data.queue.slice(0, 10).map(row => row.queue),
            datasets: [{{
              label: 'Pages',
              data: data.queue.slice(0, 10).map(row => row.pages),
              backgroundColor: '#4a90e2'
            }}]
          }},
          options: {{
            responsive: true,
            maintainAspectRatio: false,
            plugins: {{ legend: {{ display: false }} }}
          }}
        }});
      }}

      const hourlyCtx = document.getElementById('hourlyChart');
      if (hourlyCtx) {{
        new Chart(hourlyCtx, {{
          type: 'bar',
          data: {{
            labels: data.hourly.map(point => point.key),
            datasets: [{{
              label: 'Pages',
              data: data.hourly.map(point => point.pages),
              backgroundColor: '#36a2eb'
            }}]
          }},
          options: {{
            responsive: true,
            maintainAspectRatio: false,
            plugins: {{ legend: {{ display: false }} }}
          }}
        }});
      }}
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

      ctx.fillStyle = '#4a90e2';
      ctx.textBaseline = 'top';

      // Adapt font size and label density to available bar width
      const baseFontSize = Math.max(8, Math.min(12, barWidth * 0.4));
      ctx.font = baseFontSize + 'px sans-serif';

      let labelStep = 1;
      if (barWidth < 25) {{
        labelStep = 2;  // show every 2nd label on narrow layouts
      }}
      if (barWidth < 12) {{
        labelStep = 3;  // show every 3rd label on very narrow layouts
      }}

      labels.forEach((label, index) => {{
        const value = values[index];
        const barHeight = (value / maxVal) * (cssHeight - 28);
        const x = index * barWidth + 4;
        const y = cssHeight - barHeight - 20;

        // Draw bar
        ctx.fillRect(x, y, barWidth - 8, barHeight);

        // Optionally skip some labels to avoid overlap
        if (index % labelStep !== 0) {{
          return;
        }}

        // Draw label centered under the bar (no rotation)
        const maxLabelWidth = barWidth - 8;
        let text = label;
        while (text.length > 0 &&
               ctx.measureText(text).width > maxLabelWidth) {{
          text = text.slice(0, -1);
        }}
        if (text !== label && text.length > 1) {{
          text = text.slice(0, -1) + "…";
        }}
        const textWidth = ctx.measureText(text).width;
        const textX = x + (barWidth - 8 - textWidth) / 2;
        const textY = cssHeight - 15;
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
    }});
  </script>"""

        return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>PrintAudit Report</title>
  <style>
    body {{ font-family: Arial, sans-serif; margin: 2rem; background:#f5f5f5; }}
    section {{ margin-bottom: 2rem; background:#fff; padding:1rem 1.5rem; border-radius:8px; box-shadow:0 1px 3px rgba(0,0,0,0.1); }}
    table {{ width:100%; border-collapse:collapse; margin-top:1rem; }}
    th, td {{ text-align:left; padding:0.35rem 0.5rem; border-bottom:1px solid #ddd; }}
    h1 {{ margin-bottom:0; }}
    .chart-container {{ position:relative; width:100%; height:200px; }}
    canvas {{ display:block; width:100%; max-width:100%; height:100%; }}
  </style>
</head>
<body>
  <h1>PrintAudit Executive Summary</h1>
  <p>Requests: {summary["requests"]} | Pages: {summary["pages"]} | Window: {summary["start"]} → {summary["end"]}</p>

  <section>
    <h2>Queue Analysis</h2>
    <div class="chart-container">
      <canvas id="queueChart"></canvas>
    </div>
    {self._table_html(["Queue", "%Req", "%Pages", "Req", "Pages"], data["queue"][:10], ["queue", "requests_pct", "pages_pct", "requests", "pages"])}
  </section>

  <section>
    <h2>User Analysis</h2>
    {self._table_html(["User", "Requests", "Pages", "Pages/Request"], data["users"][:row_limit], ["user", "requests", "pages", "pages_per_request"])}
  </section>

  <section>
    <h2>Temporal Analysis</h2>
    <div class="chart-container">
      <canvas id="hourlyChart"></canvas>
    </div>
  </section>

  <section>
    <h2>Job & Copy Distribution</h2>
    {self._table_html(["Bucket", "% Requests", "Requests"], data["job_buckets"], ["label", "pct_requests", "request_count"])}
    <h3>Copies</h3>
    {self._table_html(["Bucket", "% Requests", "Requests"], data["copy_buckets"], ["label", "pct_requests", "request_count"])}
  </section>

  <section>
    <h2>Cost Analysis</h2>
    {self._table_html(["Label", "Pages", "Amount", "Top Users", "Top Queues"], data["cost"], ["label", "pages", "amount", "per_user", "per_queue"])}
  </section>

  <section>
    <h2>Media & Clients</h2>
    {self._table_html(["Media", "Pages"], data["media"], ["label", "pages"])}
    <h3>Clients</h3>
    {self._table_html(["Client", "Pages"], data["clients"][:row_limit], ["label", "pages"])}
    <h3>Document Types</h3>
    {self._table_html(["Extension", "Pages"], data["document_types"], ["label", "pages"])}
    <h3>Duplex</h3>
    {self._table_html(["Mode", "Pages"], data["duplex"], ["label", "pages"])}
  </section>

{charts_block}
</body>
</html>
"""  # noqa: E501,E231

    def _table_html(
        self, headers: list[str], rows: list[dict[str, Any]], keys: list[str]
    ) -> str:
        if not rows:
            return "<p>(no data)</p>"
        head = "".join(f"<th>{html.escape(header)}</th>" for header in headers)
        body_rows = []
        for row in rows:
            cells = []
            for key in keys:
                value = row.get(key, "")
                if isinstance(value, list):
                    if value and isinstance(value[0], (list, tuple)):
                        value = ", ".join(f"{a}:{b}" for a, b in value)
                    else:
                        value = ", ".join(str(item) for item in value)
                cells.append(f"<td>{html.escape(str(value))}</td>")
            body_rows.append("<tr>" + "".join(cells) + "</tr>")
        body = "".join(body_rows)
        return (
            f"<table><thead><tr>{head}</tr></thead>"
            f"<tbody>{body}</tbody></table>"
        )


def _script_safe_json(data: object) -> str:
    """JSON that can't close the surrounding <script> tag."""

    return (
        json.dumps(data)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )
