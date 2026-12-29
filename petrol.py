#!/usr/bin/env python3
"""See README.txt
Petrol prices, Saudi CPI and Saudi and US M2.

    python3 petrol.py --show
    python3 petrol.py --fetch --csv petrol.csv --plot petrol.svg
    python3 petrol.py --input petrol.csv --posted --base-year 2020 --show
    python3 petrol.py --csv - | python3 petrol.py --input - --plot - > chart.png

Python 3.10+. Only plotting needs matplotlib. No output files by default.
Default and --fetch cover 2015 through September 2026. The last observation
covers January to September. CPI rates compare period averages a year apart.
US CPI for 2025 uses the 11 months published by BLS.
M2 averages monthly levels in billions of local currency. Saudi pump prices
are day-weighted. US Gulf Coast spot prices average trading days, converted
at 3.75 SAR/USD. --posted selects 1 September and September's US mean.

--input reads a UTF-8 CSV without a BOM from a file or stdin. It requires
exactly the columns written by --csv, in any order. The saved base year applies unless --base-year is set.
--fetch refreshes FRED, World Bank and KAPSARC data. The October 2026 SAMA
bulletin is the fixed source for Saudi CPI in Jan–Sep 2026 and August
and September 2026 Saudi M2.
Both RON grades use the dated Saudi price schedule below. The US benchmark
is regular petrol for both grades.
Use --sources for links. CSV or PNG on stdout sends the report to stderr.
"""
import argparse
import csv
import io
import json
import math
import statistics as stats
import sys
from collections import namedtuple
from datetime import date
from pathlib import Path
from urllib.request import urlopen

SOURCES = {
    "US Gulf Coast spot petrol, EIA via FRED": "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGASUSGULF",
    "SAR per USD, SAMA": "https://www.sama.gov.sa/en-US/Currency/FinExc/pages/currency.aspx",
    "US CPI-U, BLS via FRED": "https://fred.stlouisfed.org/graph/fredgraph.csv?id=CPIAUCNS",
    "US M2, Federal Reserve": "https://fred.stlouisfed.org/graph/fredgraph.csv?id=M2NS",
    "Saudi CPI, IMF via World Bank": "https://api.worldbank.org/v2/country/SAU/indicator/FP.CPI.TOTL.ZG?format=json",
    "Saudi M2, SAMA via KAPSARC": "https://datasource.kapsarc.org/api/explore/v2.1/catalog/datasets/saudi-arabia-money-supply-2000-2009/exports/json",
    "Saudi petrol, KAPSARC 2015–2018": "https://www.kapsarc.org/wp-content/uploads/2019/09/KS-2019-II08-Gasoline-Price-Reform-in-Saudi-Arabia-2.pdf#page=4",
    "Aramco January 2019, SPA": "https://www.spa.gov.sa/1873563",
    "April and July 2019 changes": "https://www.thefuelprice.com/Fsa/en/07-14-2019",
    "Aramco October 2019, SPA": "https://www.spa.gov.sa/w1193850",
    "Aramco January–July 2020, Argaam": "https://www.argaam.com/en/article/articledetail/id/1390306",
    "Aramco August 2020, Argaam": "https://www.argaam.com/en/article/articledetail/id/1397590",
    "Saudi pump price archive": "https://www.thefuelprice.com/Fsa/en",
    "Saudi petrol price ceiling, July 2021": "https://www.argaam.com/en/article/articledetail/id/1480833",
    "Petrol, Aramco": "https://www.aramco.com/en/what-we-do/energy-products/retail-fuels",
    "SAMA October 2026, money table 3 and GASTAT prices table 1": "https://www.sama.gov.sa/en-US/Statistics/MonthlyStatistics/Monthly_Statistical_Bulletin__Oct2026.pdf",
    "July 2020 change": "https://english.mubasher.info/news/21151427/Saudi-Aramco-adjusts-fuel-prices-after-latest-VAT-hike",
    "BLS October 2025 gap": "https://www.bls.gov/cpi/additional-resources/2025-federal-government-shutdown-impact-cpi-faq.htm",
}

# Saudi pump schedule. Effective date, RON 91 and RON 95 in SAR per litre.
# The first date records the prices already in effect. The June 2021 prices
# became the ceiling in July. Use each change through the eve of the next.
PUMP = (
    ("2015-01-01", 0.45, 0.60),
    ("2015-12-29", 0.75, 0.90),
    ("2018-01-01", 1.37, 2.04),
    ("2019-01-12", 1.37, 2.02),
    ("2019-04-14", 1.44, 2.10),
    ("2019-07-14", 1.53, 2.18),
    ("2019-10-20", 1.50, 2.05),
    ("2020-02-16", 1.55, 2.11),
    ("2020-03-11", 1.55, 2.05),
    ("2020-04-11", 1.31, 1.47),
    ("2020-05-11", 0.67, 0.82),
    ("2020-06-11", 0.90, 1.08),
    ("2020-07-01", 0.98, 1.18),
    ("2020-07-11", 1.29, 1.44),
    ("2020-08-11", 1.43, 1.60),
    ("2020-09-11", 1.47, 1.63),
    ("2020-10-11", 1.44, 1.59),
    ("2020-11-11", 1.44, 1.58),
    ("2020-12-11", 1.42, 1.55),
    ("2021-01-11", 1.62, 1.75),
    ("2021-02-11", 1.81, 1.94),
    ("2021-03-11", 1.90, 2.04),
    ("2021-04-11", 1.99, 2.13),
    ("2021-05-11", 2.08, 2.23),
    ("2021-06-11", 2.18, 2.33),
)


# The built-in data and --input use one CSV schema.
Row = namedtuple("Row", """
    year months us_cpi_pct sa_cpi_pct m2_usd_bn m2_sar_bn
    ron91_avg_sar_l ron91_sep_sar_l ron95_avg_sar_l ron95_sep_sar_l usgc_petrol_avg_sar_l usgc_petrol_sep_sar_l
    base_year sa_cpi_index sa_m2_index us_m2_index
""")
SNAPSHOT = """\
year,months,us_cpi_pct,sa_cpi_pct,m2_usd_bn,m2_sar_bn,ron91_avg_sar_l,ron91_sep_sar_l,ron95_avg_sar_l,ron95_sep_sar_l,usgc_petrol_avg_sar_l,usgc_petrol_sep_sar_l,base_year,sa_cpi_index,sa_m2_index,us_m2_index
2015,12,0.118627,1.18395,12074.466667,1612.662625,0.452466,0.45,0.602466,0.6,1.539329,1.339305,2015,100.0,100.0,100.0
2016,12,1.261583,2.916576,12892.641667,1594.2252,0.75,0.75,0.9,0.9,1.322154,1.38228,2015,102.916576,98.856709,106.776076
2017,12,2.13011,-0.859587,13621.633333,1632.625328,0.75,0.75,0.9,0.9,1.586851,1.723574,2015,102.031918,101.237872,112.81354
2018,12,2.442583,2.473309,14141.225,1633.371686,1.37,1.37,2.04,2.04,1.869443,2.016641,2015,104.555483,101.284153,117.116767
2019,12,1.81221,-2.036687,14863.041667,1699.20193,1.456411,1.53,2.089507,2.18,1.685052,1.664383,2015,102.426015,105.366237,123.094809
2020,12,1.233584,3.186771,17696.7,1868.900939,1.33388,1.43,1.595055,1.6,1.113006,1.16481,2015,105.690098,115.889146,146.562995
2021,12,4.697859,3.129955,20546.291667,1984.820256,2.035342,2.18,2.17989,2.33,2.045805,2.178523,2015,108.99815,123.077216,170.16314
2022,12,8.0028,2.544164,21585.166667,2113.358769,2.18,2.18,2.33,2.33,2.921747,2.553459,2015,111.771242,131.047792,178.76704
2023,12,4.116338,2.473912,20847.5,2297.788841,2.18,2.18,2.33,2.33,2.462143,2.797384,2015,114.536364,142.484163,172.65773
2024,12,2.949525,1.500985,21107.708333,2537.417794,2.18,2.18,2.33,2.33,2.218534,1.96227,2015,116.255538,157.343375,174.812759
2025,12,2.631323,2.035599,21936.175,2806.308943,2.18,2.18,2.33,2.33,1.998227,2.071533,2015,118.622034,174.017113,181.67407
2026,9,3.352209,1.773621,22908.611111,3024.021519,2.18,2.18,2.33,2.33,2.982483,3.696805,2015,120.454035,187.517307,189.727727
"""


def read_rows(stream):
    reader = csv.DictReader(stream, strict=True)
    header = reader.fieldnames or []
    if not header:
        raise ValueError("Missing CSV header")
    if header[0].startswith("\ufeff"):
        raise ValueError("Expected UTF-8 without a BOM")
    if len(set(header)) != len(header):
        raise ValueError("Repeated CSV column name")
    missing = set(Row._fields) - set(header)
    extra = set(header) - set(Row._fields)
    if missing:
        raise ValueError("Missing CSV columns: " + ", ".join(sorted(missing)))
    if extra:
        raise ValueError("Unexpected CSV columns: " + ", ".join(sorted(extra)))

    rows = []
    for record in reader:
        if None in record:
            raise ValueError(f"Extra values on CSV line {reader.line_num}")
        for field, value in record.items():
            parse = int if field in ("year", "months", "base_year") else float
            try:
                record[field] = parse(value)
            except (TypeError, ValueError):
                raise ValueError(f"Invalid {field} on CSV line {reader.line_num}") from None
        rows.append(Row(**record))
    return sorted(rows, key=lambda row: row.year)


def validate(rows):
    if not rows:
        raise ValueError("No observations")
    base = next((r for r in rows if r.year == rows[0].base_year and r.months == 12), None)
    if base is None:
        raise ValueError("The stored base_year must identify a full year in the data")
    if min(base.m2_usd_bn, base.m2_sar_bn) <= 0:
        raise ValueError("Base year M2 must be positive")
    if base.sa_cpi_index != 100:
        raise ValueError("Saudi CPI must equal 100 in the stored base year")
    previous = None
    for r in rows:
        if r.base_year != base.year:
            raise ValueError("Inconsistent base_year values")
        if not 1 <= r.year <= 9999 or not 9 <= r.months <= 12:
            raise ValueError(f"Invalid period for {r.year}. September observations are required")
        for field, value in r._asdict().items():
            minimum = -100 if field in ("us_cpi_pct", "sa_cpi_pct") else 0
            if not math.isfinite(value) or value <= minimum:
                raise ValueError(f"Invalid {field} in {r.year}")
        # Allow for the six-decimal precision of the source data.
        for value, level, ref in ((r.sa_m2_index, r.m2_sar_bn, base.m2_sar_bn),
                                  (r.us_m2_index, r.m2_usd_bn, base.m2_usd_bn)):
            if not math.isclose(value, 100 * level / ref, abs_tol=0.000001):
                raise ValueError(f"M2 index and level disagree in {r.year}")
        if previous:
            if previous.months != 12 or r.year != previous.year + 1:
                raise ValueError("Use consecutive years, one row each. Only the last can be partial")
            # A partial-year inflation rate compares two partial periods.
            # Its price level comes from the file, not the prior full-year rate.
            if r.months == 12:
                implied = previous.sa_cpi_index * (1 + r.sa_cpi_pct / 100)
                if not math.isclose(implied, r.sa_cpi_index, rel_tol=1e-7, abs_tol=2e-6):
                    raise ValueError(f"Saudi CPI index and inflation disagree in {r.year}")
        previous = r


def rebase(rows, year):
    if year is None or year == rows[0].base_year:
        return rows
    base = next((r for r in rows if r.year == year and r.months == 12), None)
    if base is None:
        raise ValueError("--base-year must identify a full year in the data")
    return [r._replace(base_year=year, sa_cpi_index=100 * (r.sa_cpi_index / base.sa_cpi_index),
                       sa_m2_index=100 * (r.m2_sar_bn / base.m2_sar_bn),
                       us_m2_index=100 * (r.m2_usd_bn / base.m2_usd_bn)) for r in rows]


def write_rows(rows, stream):
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(Row._fields)
    writer.writerows(rows)


def download(source):
    try:
        with urlopen(SOURCES[source], timeout=30) as response:
            return response.read().decode("utf-8")
    except OSError as exc:
        raise ValueError(f"Could not download {source}: {exc}") from exc


def fred(source, series):
    reader = csv.DictReader(io.StringIO(download(source)))
    if reader.fieldnames != ["observation_date", series]:
        raise ValueError(f"Unexpected FRED response for {series}")
    values = {}
    for record in reader:
        day = date.fromisoformat(record["observation_date"])
        if day in values:
            raise ValueError(f"Duplicate {series} date {day}")
        if record[series] in ("", "."):
            continue
        value = float(record[series])
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"Invalid {series} quote on {day}")
        values[day] = value
    return values


def period_mean(series, year, months, *, us_cpi=False):
    values = []
    for m in range(1, months + 1):
        day = date(year, m, 1)
        # BLS published 11 observations for 2025. Use October if ever supplied.
        if us_cpi and day == date(2025, 10, 1) and day not in series:
            continue
        values.append(series[day])
    return stats.mean(values)


def spot_prices(daily, year, months):
    monthly = {m: [] for m in range(1, months + 1)}
    for day, value in daily.items():
        if day.year == year and day.month <= months:
            monthly[day.month].append(value)
    for month, quotes in monthly.items():
        if not quotes:
            raise ValueError(f"No spot prices for {year}-{month:02d}")
    conversion = 3.75 / 3.785411784  # USD per US gallon to SAR per litre
    period = stats.mean(v for quotes in monthly.values() for v in quotes)
    return period * conversion, stats.mean(monthly[9]) * conversion


def pump_prices(year, months):
    """Day-weighted average and 1 September price for each grade."""
    start = date(year, 1, 1)
    end = date(year + 1, 1, 1) if months == 12 else date(year, months + 1, 1)
    september = date(year, 9, 1)
    changes = [(date.fromisoformat(day), p91, p95) for day, p91, p95 in PUMP]
    totals = [0.0, 0.0]
    for i, (day, p91, p95) in enumerate(changes):
        following = changes[i+1][0] if i + 1 < len(changes) else end
        days = max(0, (min(following, end) - max(day, start)).days)
        totals[0] += days * p91
        totals[1] += days * p95
    _, sep91, sep95 = max(change for change in changes if change[0] <= september)
    count = (end - start).days
    return round(totals[0] / count, 6), sep91, round(totals[1] / count, 6), sep95


def fetch_rows():
    cpi = fred("US CPI-U, BLS via FRED", "CPIAUCNS")
    usd = fred("US M2, Federal Reserve", "M2NS")
    spot = fred("US Gulf Coast spot petrol, EIA via FRED", "DGASUSGULF")
    _, annual = json.loads(download("Saudi CPI, IMF via World Bank"))
    inflation = {int(r["date"]): r["value"] for r in annual
                 if r["countryiso3code"] == "SAU" and r["value"] is not None}
    money = json.loads(download("Saudi M2, SAMA via KAPSARC"))
    sar = {}
    for item in money:
        if item["periodicity"] == "Monthly" and item["name"] == "Money Supply M2":
            day = date.fromisoformat(item["date_object"] + "-01")
            if day >= date(2026, 8, 1):
                continue  # August and September come directly from the cited bulletin.
            if day in sar:
                raise ValueError(f"Duplicate Saudi M2 observation for {day}")
            sar[day] = item["value"] / 1000

    # Fixed observations from the SAMA October 2026 bulletin, money table 3
    # and prices table 1. Quarterly CPI is rounded to one decimal place.
    sar[date(2026, 8, 1)] = 3073.158
    sar[date(2026, 9, 1)] = 3069.627
    jan_sep_2025 = stats.mean([102.8, 103.5, 103.8])
    jan_sep_2026 = stats.mean([104.6, 105.3, 105.7])

    rows = []
    sa_cpi = 100.0
    for year in range(2015, 2027):
        months = 9 if year == 2026 else 12
        current = period_mean(cpi, year, months, us_cpi=True)
        prior = period_mean(cpi, year - 1, months, us_cpi=True)
        if year == 2026:
            rate = round(100 * (jan_sep_2026 / jan_sep_2025 - 1), 6)
            # Link Jan–Sep 2026 to the full 2025 mean, not Jan–Sep 2025.
            sa_cpi *= jan_sep_2026 / 103.6
        else:
            rate = round(inflation[year], 6)
            if year > 2015:
                sa_cpi *= 1 + rate / 100
        us_m2 = round(period_mean(usd, year, months), 6)
        sa_m2 = round(period_mean(sar, year, months), 6)
        if year == 2015:
            us_base, sa_base = us_m2, sa_m2
        prices = (*pump_prices(year, months), *spot_prices(spot, year, months))
        rows.append(Row(year, months, round(100 * (current / prior - 1), 6), rate,
                        us_m2, sa_m2, *(round(v, 6) for v in prices),
                        base_year=2015, sa_cpi_index=round(sa_cpi, 6),
                        sa_m2_index=round(100 * sa_m2 / sa_base, 6),
                        us_m2_index=round(100 * us_m2 / us_base, 6)))
    return rows


def petrol_prices(rows, posted):
    """Return Saudi RON 91, Saudi RON 95 and US Gulf regular in SAR/L."""
    if posted:
        return [(r.ron91_sep_sar_l, r.ron95_sep_sar_l, r.usgc_petrol_sep_sar_l) for r in rows]
    return [(r.ron91_avg_sar_l, r.ron95_avg_sar_l, r.usgc_petrol_avg_sar_l) for r in rows]


def plot_comparison(rows, posted):
    import matplotlib.pyplot as plt
    from matplotlib.ticker import NullLocator

    base = rows[0].base_year
    years = [r.year for r in rows]
    cpi = [r.sa_cpi_index for r in rows]
    sa_m2 = [r.sa_m2_index for r in rows]
    us_m2 = [r.us_m2_index for r in rows]
    partial = rows[-1].months < 12
    n = len(rows) - int(partial)
    ron91, ron95, spot = zip(*petrol_prices(rows, posted))
    fig, left = plt.subplots(figsize=(13, 7.3))
    fig.subplots_adjust(left=.085, right=.915, top=.726, bottom=.16)
    right = left.twinx()
    ink, cool, warm = "#132B40", "#4B555C", "#A93812"
    fig.text(.085, .92, "Saudi petrol prices, consumer prices and money supply",
             fontsize=20, color=ink, weight="bold")
    fig.text(.085, .847, f"LEFT    /    Index  ·  {base} = 100", color=cool, weight="bold", fontsize=12)
    fig.text(.915, .847, "Petrol prices  ·  SAR per litre    /    RIGHT", ha="right",
             color=warm, weight="bold", fontsize=12)

    # One doubling takes the same vertical distance on either logarithmic axis.
    # Index positions and price positions have different units.
    powers = [math.log2(v / 100) for seq in (cpi, sa_m2, us_m2) for v in seq]
    powers += [math.log2(v) for v in (*ron91, *ron95, *spot)]
    low, high = min(-2, math.floor(min(powers))), max(2, math.ceil(max(powers)))
    for ax, unit, side, color in ((left, 100, "left", cool), (right, 1, "right", warm)):
        ax.set_yscale("log", base=2)
        ticks = [unit * 2**k for k in range(low, high + 1)]
        labels = [f"{v:g}" if ax is left else f"{v:.2f}" for v in ticks]
        ax.set_yticks(ticks, labels)
        ax.yaxis.set_minor_locator(NullLocator())
        ax.set_ylim(ticks[0] / 1.10, ticks[-1] * 1.10)
        ax.spines[:].set_visible(False)
        ax.spines[side].set_visible(True)
        ax.spines[side].set_color(color)
        ax.spines[side].set_linewidth(1.5)
        ax.tick_params(axis="y", colors=color, length=4, pad=7, labelsize=11)

    def draw(ax, values, label, color, marker):
        price = ax is right
        style = dict(color=color, linewidth=3.3 if price else 1.75,
                     marker=marker, markersize=6.5 if price else 7,
                     markeredgecolor="white", markeredgewidth=.7)
        latest = f"{values[-1]:.2f}" if price else f"{values[-1]:.1f}"
        ax.plot(years[:n], values[:n], label=f"{label}  {latest}", **style)
        if partial:
            style.update(markeredgecolor=color, markeredgewidth=1.5, markerfacecolor="white")
            ax.plot(years[-2:], values[-2:], linestyle="--", markevery=[1], **style)

    draw(left, cpi, "Saudi CPI", "#7C8286", "P")
    draw(left, sa_m2, "Saudi M2", "#626C70", "s")
    draw(left, us_m2, "US M2", "#414B52", "^")
    draw(right, ron91, "RON 91", "#008363", "o")
    draw(right, ron95, "RON 95", "#B32035", "H")
    draw(right, spot, "US Gulf regular", "#DC7100", "D")
    for ax, loc, x in ((left, "upper left", .085), (right, "upper right", .915)):
        ax.legend(loc=loc, bbox_to_anchor=(x, .825), bbox_transform=fig.transFigure,
                  ncol=3, frameon=False, fontsize=10.6,
                  labelcolor="linecolor" if ax is right else cool,
                  columnspacing=1.15, handletextpad=.55, borderaxespad=0, borderpad=0)
    left.set_xticks(years, [str(r.year) + ("*" if r.months < 12 else "") for r in rows])
    left.margins(x=.02)
    left.grid(axis="y", color="#D6E1EA")
    left.set_axisbelow(True)
    left.tick_params(axis="x", length=0, pad=10, colors=ink, labelsize=10.5)
    period = f"Jan–{date(years[-1], rows[-1].months, 1):%b %Y}" if partial else str(years[-1])
    fig.text(.085, .062, f"Legend values show {period}. Each grid step doubles the value on its own logarithmic axis.",
             color="#496274", fontsize=10)
    timing = "Saudi pump on 1 September and September US spot average." if posted else "Period averages."
    note = "* Dashed lines mark the partial year. " if partial else ""
    fig.text(.085, .025, note + timing + " US Gulf regular is a wholesale benchmark.",
             color="#496274", fontsize=9.5)
    return fig


def report(rows, posted, stream):
    print("Petrol in SAR/L. Saudi RON 91 and RON 95 alongside US Gulf Coast regular wholesale.", file=stream)
    print("1 September pump prices and September spot averages." if posted else
          "Day-weighted Saudi prices and trading-day US spot averages.", file=stream)
    print("Year  Months   US CPI %   SA CPI %    M2 USD bn    M2 SAR bn   RON 91   RON 95     Spot", file=stream)
    for r, (ron91, ron95, spot) in zip(rows, petrol_prices(rows, posted)):
        print(f"{r.year} {r.months:7} {r.us_cpi_pct:10.2f} {r.sa_cpi_pct:10.2f}"
              f" {r.m2_usd_bn:12,.2f} {r.m2_sar_bn:12,.2f} {ron91:8.3f} {ron95:8.3f} {spot:8.3f}", file=stream)
    print(f"\nIndexed levels ({rows[0].base_year} = 100)", file=stream)
    print("Year         Saudi CPI      Saudi M2         US M2", file=stream)
    for r in rows:
        print(f"{r.year}{r.sa_cpi_index:14.2f}{r.sa_m2_index:14.2f}{r.us_m2_index:14.2f}", file=stream)


def output_plot(fig, path, show):
    import matplotlib.pyplot as plt

    if path == "-":
        fig.savefig(sys.stdout.buffer, format="png", dpi=160)
    elif path:
        fig.savefig(path, dpi=160)
    if show:
        plt.show()
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--input", "-i", metavar="CSV", help="read processed CSV, or - for stdin")
    source.add_argument("--fetch", action="store_true", help="download the same date range with published revisions")
    parser.add_argument("--csv", metavar="FILE", help="write processed CSV, or - for stdout")
    parser.add_argument("--plot", metavar="FILE", help="write PNG, SVG or PDF, or - for PNG on stdout")
    parser.add_argument("--show", action="store_true", help="open the chart interactively")
    parser.add_argument("--base-year", type=int, help="set CPI and both M2 indices to 100 in this year (default: stored base year)")
    parser.add_argument("--posted", action="store_true", help="analyse September prices instead of averages")
    parser.add_argument("--sources", action="store_true", help="list sources and exit")
    args = parser.parse_args()
    if args.sources:
        for label, url in SOURCES.items():
            print(label, url, sep="\n  ")
        for day, _, _ in PUMP:
            if day >= "2020-01-01":
                print(f"https://www.thefuelprice.com/Fsa/en/{date.fromisoformat(day):%m-%d-%Y}")
        return
    outputs = [p for p in (args.csv, args.plot) if p]
    if outputs.count("-") > 1:
        parser.error("Only one output can use stdout")
    paths = [Path(p).resolve() for p in (args.input, *outputs) if p and p != "-"]
    if len(paths) != len(set(paths)) or Path(__file__).resolve() in paths:
        parser.error("Use distinct paths for the script, input and outputs")
    if args.plot and args.plot != "-" and Path(args.plot).suffix.lower() not in {".png", ".svg", ".pdf"}:
        parser.error("Use a .png, .svg or .pdf chart filename, or - for PNG")
    try:
        if args.input == "-":
            sys.stdin.reconfigure(encoding="utf-8", errors="strict", newline="")
            rows = read_rows(sys.stdin)
        elif args.input:
            with open(args.input, encoding="utf-8", newline="") as src:
                rows = read_rows(src)
        elif args.fetch:
            rows = fetch_rows()
        else:
            rows = read_rows(io.StringIO(SNAPSHOT))
        validate(rows)
        rows = rebase(rows, args.base_year)
        stream = sys.stderr if "-" in outputs else sys.stdout
        if not args.input:
            print("SAMA bulletin data: Jan–Sep 2026 Saudi CPI (rounded quarters) and Aug–Sep 2026 Saudi M2.", file=stream)
        report(rows, args.posted, stream)
        if args.csv == "-":
            sys.stdout.reconfigure(encoding="utf-8", newline="")
            write_rows(rows, sys.stdout)
        elif args.csv:
            with open(args.csv, "w", encoding="utf-8", newline="") as out:
                write_rows(rows, out)
        if args.plot or args.show:
            fig = plot_comparison(rows, args.posted)
            output_plot(fig, args.plot, args.show)
    except ImportError:
        parser.error("Plotting requires matplotlib")
    except KeyError as exc:
        parser.error(f"Missing source field or observation: {exc.args[0]}")
    except (OSError, ValueError, TypeError, OverflowError, csv.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
