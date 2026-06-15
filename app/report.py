from __future__ import annotations

import csv
import html
import io
from datetime import datetime, timedelta, timezone
from typing import Any, Optional


def parse_period(
    from_str: Optional[str], to_str: Optional[str], *, now: Optional[datetime] = None
) -> tuple[datetime, datetime]:
    """Resolves a [start, end) UTC window from optional YYYY-MM-DD inputs.

    With no inputs, defaults to the current calendar month. `to` is inclusive
    (end is the day after). Raises ValueError on malformed dates.
    """
    now = now or datetime.now(timezone.utc)
    if from_str and to_str:
        start = datetime.strptime(from_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        end = datetime.strptime(to_str, "%Y-%m-%d").replace(tzinfo=timezone.utc) + timedelta(days=1)
        if end <= start:
            raise ValueError("'to' must not be before 'from'")
        return start, end
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = start.replace(year=start.year + 1, month=1) if start.month == 12 else start.replace(month=start.month + 1)
    return start, end


def period_label(start: datetime, end: datetime) -> str:
    last_day = end - timedelta(days=1)
    return f"{start:%d/%m/%Y} a {last_day:%d/%m/%Y}"


def _fmt_phone(number: Optional[str]) -> str:
    if not number:
        return "—"
    return "websocket" if number.startswith("ws") else f"+{number}"


def _fmt_duration(seconds: int) -> str:
    seconds = int(seconds or 0)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _fmt_dt(iso: Optional[str]) -> str:
    if not iso:
        return "—"
    try:
        return datetime.fromisoformat(iso).strftime("%d/%m/%Y %H:%M:%S")
    except ValueError:
        return iso


def _money(value: float, currency: str) -> str:
    return f"{currency} {value:,.4f}"


def call_total(call: dict[str, Any]) -> float:
    return round(call.get("carrier_cost_usd", 0.0) + call.get("ai_cost_usd", 0.0), 6)


def build_statement_csv(data: dict[str, Any]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        ["data_hora", "origem", "destino", "duracao_seg", "transferida", "tokens", "custo_operadora_usd", "custo_ia_usd", "total_usd"]
    )
    for call in data["calls"]:
        writer.writerow(
            [
                call["started_at"] or "",
                call["caller"] or "",
                call["called"] or "",
                call["duration_seconds"],
                "sim" if call["transferred"] else "nao",
                call["total_tokens"],
                f"{call['carrier_cost_usd']:.6f}",
                f"{call['ai_cost_usd']:.6f}",
                f"{call_total(call):.6f}",
            ]
        )
    return buffer.getvalue()


def build_statement_html(
    account: dict[str, Any], data: dict[str, Any], start: datetime, end: datetime, currency: str
) -> str:
    summary = data["summary"]
    total_cost = summary["carrier_cost_usd"] + summary["ai_cost_usd"]
    esc = html.escape

    rows = "\n".join(
        f"<tr>"
        f"<td>{i}</td>"
        f"<td>{_fmt_dt(c['started_at'])}</td>"
        f"<td>{esc(_fmt_phone(c['caller']))}</td>"
        f"<td>{esc(_fmt_phone(c['called']))}</td>"
        f"<td class='num'>{_fmt_duration(c['duration_seconds'])}</td>"
        f"<td>{'Transferida' if c['transferred'] else ''}</td>"
        f"<td class='num'>{c['total_tokens']:,}</td>"
        f"<td class='num'>{_money(call_total(c), currency)}</td>"
        f"</tr>"
        for i, c in enumerate(data["calls"], start=1)
    ) or "<tr><td colspan='8' class='empty'>Nenhuma chamada no período.</td></tr>"

    holder = esc(account.get("holder") or "—")
    document = esc(account.get("document") or "")
    address = esc(account.get("address") or "")
    line = esc(_fmt_phone(account.get("line")))

    return f"""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Conta de Chamadas — {line}</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ font: 13px/1.5 -apple-system, "Segoe UI", Roboto, sans-serif; color: #111; background: #f3f4f6; margin: 0; padding: 24px; }}
  .sheet {{ max-width: 900px; margin: 0 auto; background: #fff; padding: 36px 40px; box-shadow: 0 1px 4px rgba(0,0,0,.15); }}
  header {{ display: flex; justify-content: space-between; align-items: flex-start; border-bottom: 3px solid #2f3b52; padding-bottom: 16px; }}
  h1 {{ font-size: 20px; margin: 0 0 4px; color: #2f3b52; }}
  .muted {{ color: #6b7280; }}
  .ident {{ margin-top: 18px; display: grid; grid-template-columns: 1fr 1fr; gap: 4px 24px; }}
  .ident .k {{ color: #6b7280; font-size: 11px; text-transform: uppercase; letter-spacing: .04em; }}
  .ident .v {{ font-weight: 600; margin-bottom: 6px; }}
  .cards {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin: 24px 0; }}
  .card {{ border: 1px solid #e5e7eb; border-radius: 8px; padding: 12px; }}
  .card .label {{ color: #6b7280; font-size: 11px; text-transform: uppercase; }}
  .card .value {{ font-size: 18px; font-weight: 700; margin-top: 2px; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 8px; }}
  th, td {{ padding: 7px 8px; border-bottom: 1px solid #e5e7eb; text-align: left; }}
  th {{ background: #f9fafb; font-size: 11px; text-transform: uppercase; letter-spacing: .03em; color: #4b5563; }}
  td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .empty {{ text-align: center; color: #9ca3af; padding: 18px; }}
  .totals {{ margin-top: 18px; margin-left: auto; width: 340px; }}
  .totals tr td {{ border: none; padding: 4px 8px; }}
  .totals .grand {{ border-top: 2px solid #2f3b52; font-size: 16px; font-weight: 700; }}
  .actions {{ max-width: 900px; margin: 0 auto 12px; text-align: right; }}
  button {{ background: #2f3b52; color: #fff; border: 0; border-radius: 6px; padding: 8px 16px; cursor: pointer; font-size: 13px; }}
  footer {{ margin-top: 28px; color: #9ca3af; font-size: 11px; border-top: 1px solid #e5e7eb; padding-top: 12px; }}
  @media print {{ body {{ background: #fff; padding: 0; }} .sheet {{ box-shadow: none; }} .actions {{ display: none; }} }}
</style></head>
<body>
<div class="actions"><button onclick="window.print()">Imprimir / Salvar PDF</button></div>
<div class="sheet">
  <header>
    <div>
      <h1>Conta de Chamadas</h1>
      <div class="muted">Período: {period_label(start, end)}</div>
    </div>
    <div class="muted" style="text-align:right">
      Emitida em<br><b>{datetime.now(timezone.utc):%d/%m/%Y %H:%M} UTC</b>
    </div>
  </header>

  <div class="ident">
    <div><div class="k">Titular</div><div class="v">{holder}</div></div>
    <div><div class="k">Linha</div><div class="v">{line}</div></div>
    {f'<div><div class="k">Documento</div><div class="v">{document}</div></div>' if document else ''}
    {f'<div><div class="k">Endereço</div><div class="v">{address}</div></div>' if address else ''}
  </div>

  <div class="cards">
    <div class="card"><div class="label">Chamadas</div><div class="value">{summary['calls']}</div></div>
    <div class="card"><div class="label">Duração total</div><div class="value">{_fmt_duration(summary['seconds'])}</div></div>
    <div class="card"><div class="label">Transferências</div><div class="value">{summary['transfers']}</div></div>
    <div class="card"><div class="label">Total</div><div class="value">{_money(total_cost, currency)}</div></div>
  </div>

  <h3>Detalhamento de chamadas</h3>
  <table>
    <thead><tr>
      <th>#</th><th>Data / hora</th><th>Origem</th><th>Destino</th>
      <th class="num">Duração</th><th>Obs.</th><th class="num">Tokens</th><th class="num">Valor</th>
    </tr></thead>
    <tbody>
      {rows}
    </tbody>
  </table>

  <table class="totals">
    <tr><td>Custo operadora (Vonage)</td><td class="num">{_money(summary['carrier_cost_usd'], currency)}</td></tr>
    <tr><td>Custo IA (modelo de voz)</td><td class="num">{_money(summary['ai_cost_usd'] - summary['transcription_cost_usd'], currency)}</td></tr>
    <tr><td>Custo transcrição</td><td class="num">{_money(summary['transcription_cost_usd'], currency)}</td></tr>
    <tr class="grand"><td>Total do período</td><td class="num">{_money(total_cost, currency)}</td></tr>
  </table>

  <footer>
    Valores em {esc(currency)}. Custo de operadora conforme tarifação Vonage; custo de IA estimado a partir
    do consumo de tokens do modelo de voz e da transcrição. Documento gerado automaticamente.
  </footer>
</div>
</body></html>"""
