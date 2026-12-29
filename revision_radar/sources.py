"""Publisher-specific vintage adapters. All transports retain the exact input bytes."""

import csv
import io
import json
import logging
import math
import os
import re
import time
import zipfile
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from urllib.parse import urljoin

import httpx
import openpyxl
import xlrd

from revision_radar.store import Series, Store, Vintage, month_end

LOG = logging.getLogger(__name__)
FRED = "https://api.stlouisfed.org/fred"
ONS = "https://www.ons.gov.uk/economy/grossdomesticproductgdp/datasets/revisionstrianglesforukgdpabmi"
ONS_FIRST = (
    "https://www.ons.gov.uk/economy/grossdomesticproductgdp/bulletins/gdpfirstquarterlyestimateuk/latest"
)
ECB = "https://data-api.ecb.europa.eu/service/data/RTD"
DALLAS = "https://www.dallasfed.org/research/international/oecd/"
PHILLY = (
    "https://www.philadelphiafed.org/-/media/FRBP/Assets/Surveys-And-Data/real-time-data/data-files/xlsx/"
)
OECD = "https://sdmx.oecd.org/public/rest/v1/data"

# A separate publisher-native ID keeps source coverage and attribution auditable.
US_SERIES = {
    "GDPC1": "real_gdp",
    "PCECC96": "real_consumption",
    "GPDIC1": "real_investment",
    "EXPGSC1": "real_exports",
    "IMPGSC1": "real_imports",
    "GCEC1": "real_government",
    "GDPDEF": "gdp_deflator",
    "PAYEMS": "payrolls",
    "USPRIV": "private_payrolls",
    "MANEMP": "manufacturing_payrolls",
    "USCONS": "construction_payrolls",
    "INDPRO": "industrial_production",
    "IPMAN": "manufacturing_production",
    "RSAFS": "retail_sales",
    "RRSFS": "real_retail_sales",
    "CPIAUCSL": "cpi",
    "CPILFESL": "core_cpi",
    "PCEPI": "pce_prices",
    "PCEPILFE": "core_pce_prices",
    "DSPIC96": "real_disposable_income",
}
QUARTERLY_US = {"GDPC1", "PCECC96", "GPDIC1", "EXPGSC1", "IMPGSC1", "GCEC1", "GDPDEF"}
COUNTRIES = {
    "australia": "AUS",
    "austria": "AUT",
    "belgium": "BEL",
    "canada": "CAN",
    "denmark": "DNK",
    "finland": "FIN",
    "france": "FRA",
    "germany": "DEU",
    "greece": "GRC",
    "iceland": "ISL",
    "ireland": "IRL",
    "italy": "ITA",
    "japan": "JPN",
    "korea": "KOR",
    "luxembourg": "LUX",
    "mexico": "MEX",
    "netherlands": "NLD",
    "newzealand": "NZL",
    "norway": "NOR",
    "portugal": "PRT",
    "spain": "ESP",
    "sweden": "SWE",
    "switzerland": "CHE",
    "turkey": "TUR",
}
PHILLY_FILES = {
    "routputMvQd": ("real_gdp", 3, "routput"),
    "rconMvQd": ("real_consumption", 3, "rcon"),
    "rinvbfMvQd": ("real_business_investment", 3, "rinvbf"),
    "rexMvQd": ("real_exports", 3, "rex"),
    "rimpMvQd": ("real_imports", 3, "rimp"),
    "rgMvQd": ("real_government", 3, "rg"),
    "rgfMvQd": ("real_federal_government", 3, "rgf"),
    "rgslMvQd": ("real_state_local_government", 3, "rgsl"),
    "rcongMvQd": ("real_goods_consumption", 3, "rcong"),
    "rconndMvQd": ("real_nondurable_consumption", 3, "rconnd"),
    "rcondMvQd": ("real_durable_consumption", 3, "rcond"),
    "rconsMvQd": ("real_services_consumption", 3, "rcons"),
    "pMvQd": ("gdp_deflator", 3, "p"),
    "employMvMd": ("payrolls", 1, "employ"),
    "iptMvMd": ("industrial_production", 1, "ipt"),
    "ipmMvMd": ("manufacturing_production", 1, "ipm"),
    "pcpiMvMd": ("cpi", 1, "pcpi"),
    "rconmMvMd": ("monthly_real_consumption", 1, "rconm"),
}


def period(text: str) -> date:
    match = re.fullmatch(r"(\d{4})[\s:\-]?Q([1-4])", text)
    if match:
        return date(int(match[1]), 3 * (int(match[2]) - 1) + 1, 1)
    match = re.fullmatch(r"(\d{4})[\s:\-]?M(\d{1,2})", text)
    if match:
        return date(int(match[1]), int(match[2]), 1)
    match = re.fullmatch(r"(\d{4}):(\d{1,2})", text)
    if match:
        return date(int(match[1]), int(match[2]), 1)
    return date.fromisoformat(text + "-01" if len(text) == 7 else text)


def number(value):
    try:
        result = float(value)
    except (ValueError, TypeError):
        return None
    return result if math.isfinite(result) else None


def csv_rows(body: bytes):
    return csv.DictReader(io.StringIO(body.decode("utf-8-sig")))


class Fetch:
    def __init__(self, store: Store, client: httpx.Client):
        self.store = store
        self.client = client
        self.raw: list[str] = []

    def get(self, url, *, params=None, secret=False) -> bytes:
        for attempt in range(3):
            try:
                response = self.client.get(url, params=params)
                if response.status_code not in {429, 500, 502, 503, 504}:
                    break
            except httpx.TransportError:
                if attempt == 2:
                    raise RuntimeError(f"Transport failed for {url}") from None
            if attempt < 2:
                time.sleep(2**attempt)
        if response.status_code >= 400:
            # FRED transmits the API key in the query string.
            detail = "" if secret else f": {response.reason_phrase}"
            raise RuntimeError(f"HTTP {response.status_code} for {url}{detail}")
        self.raw.append(self.store.archive(response.content))
        return response.content

    def save(self, series, origin, rows):
        self.store.save(series, datetime.now(UTC), origin, self.raw, list(rows))


def fred_pages(fetch, endpoint, root_key, params):
    url = f"{FRED}/series/{endpoint}"
    offset = 0
    while True:
        payload = json.loads(fetch.get(url, params={**params, "offset": offset}, secret=True))
        rows = payload[root_key]
        yield from rows
        offset += len(rows)
        if offset >= int(payload["count"]):
            return
        if not rows:
            raise ValueError(f"Unexpected empty page from FRED {endpoint}")


def alfred_rows(records):
    values = {}
    ends = []
    for record in records:
        reference = period(record["date"])
        available = date.fromisoformat(record["realtime_start"])
        values[reference, available] = number(record["value"])
        if record["realtime_end"] != "9999-12-31":
            ends.append((reference, date.fromisoformat(record["realtime_end"]) + timedelta(days=1)))
    for key in ends:
        values.setdefault(key, None)
    return [Vintage(reference, available, value) for (reference, available), value in values.items()]


def alfred(store, client, selected=None, recent=False):
    """The observations endpoint returned HTTP 400 without a key. Keyed ranges use output type 1."""
    key = os.environ.get("FRED_API_KEY")
    if not key:
        raise ValueError("Set FRED_API_KEY for ALFRED observations and update polling")
    params = {"api_key": key, "file_type": "json"}
    selected = set(selected or US_SERIES)
    if recent:
        updated = set()
        since = (datetime.now(UTC) - timedelta(days=7)).strftime("%Y%m%d%H%M")
        for row in fred_pages(Fetch(store, client), "updates", "seriess", {**params, "start_time": since}):
            updated.add(row["id"])
        existing = {series.native_id for series, _, _ in store.captures() if series.source == "alfred"}
        selected &= updated | (selected - existing)
    for identifier in sorted(selected):
        step = 3 if identifier in QUARTERLY_US else 1
        fetch = Fetch(store, client)
        revisions = fred_pages(
            fetch,
            "observations",
            "observations",
            {
                **params,
                "series_id": identifier,
                "realtime_start": "1776-07-04",
                "realtime_end": "9999-12-31",
                "observation_start": "1984-01-01",
                "output_type": 1,
                "units": "lin",
                "limit": 100000,
            },
        )
        config = Series(
            "alfred",
            identifier,
            "USA",
            US_SERIES[identifier],
            step,
            "annualized" if step == 3 else "yoy",
            "day",
            True,
            True,
        )
        fetch.save(config, f"{FRED}/series/observations?series_id={identifier}", alfred_rows(revisions))


def ecb_rows(body):
    """RTD includeHistory returned explicit ACTION and VALID_FROM fields in the GDP CSV."""
    final = {}
    for row in csv_rows(body):
        timestamp = row["VALID_FROM"]
        if not timestamp:
            continue
        key = period(row["TIME_PERIOD"]), date.fromisoformat(timestamp[:10])
        if key not in final or timestamp >= final[key][0]:
            final[key] = (
                timestamp,
                None if row["ACTION"].lower().startswith("delete") else number(row["OBS_VALUE"]),
            )
    return [
        Vintage(reference, available, stamp_value[1]) for (reference, available), stamp_value in final.items()
    ]


def ecb(store, client):
    fetch = Fetch(store, client)
    native_id = "Q.S0.S.G_GDPM_TO_C.E"
    url = f"{ECB}/{native_id}"
    body = fetch.get(url, params={"format": "csvdata", "includeHistory": "true", "startPeriod": "1995"})
    fetch.save(Series("ecb", native_id, "EA", "real_gdp", 3, "annualized", "day", True), url, ecb_rows(body))


def xlsx_rows(body, sheet=None):
    book = openpyxl.load_workbook(io.BytesIO(body), read_only=True, data_only=True)
    try:
        yield from (book[sheet] if sheet else book.active).values
    finally:
        book.close()


def ons_rows(body):
    """Verified the ABMI ZIP edition and its quarter-on-quarter triangle with monthly labels."""
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        (name,) = [
            name for name in archive.namelist() if "quarterly" in name.lower() and name.endswith(".xlsx")
        ]
        rows = xlsx_rows(archive.read(name), "triangle")
        header = next(row for row in rows if str(row[0]).strip().lower() == "relating to period")
        columns = {
            index: period(label)
            for index, label in enumerate(header)
            if isinstance(label, str) and re.fullmatch(r"\d{4}\sQ[1-4]", label)
        }
        for row in rows:
            label = row[0]
            if isinstance(label, datetime):
                vintage = label.date()
            elif isinstance(label, str) and re.fullmatch(r"[A-Za-z]{3}-\d{2}", label):
                vintage = datetime.strptime(label, "%b-%y").date()
            else:
                continue
            for index, reference in columns.items():
                value = number(row[index])
                if value is not None and value > -100:
                    yield Vintage(reference, month_end(vintage), 100 * ((1 + value / 100) ** 4 - 1))


def ons(store, client):
    fetch = Fetch(store, client)
    page = fetch.get(ONS).decode()
    paths = re.findall(r'href="([^"]+/revisionstrianglesforukgdpabmi/[^"]+\.zip)"', page)
    if not paths:
        raise ValueError("No versioned ONS ABMI ZIP download found")
    url = urljoin(ONS, paths[0])
    config = Series("ons", "ABMI", "GBR", "real_gdp", 3, "published_growth", "month", True)
    triangle = list(ons_rows(fetch.get(url)))
    historic = {}
    for series, meta, rows in store.captures():
        if series == config:
            historic = {(row.period, row.available): row for row in rows if row.verified_release}
            fetch.raw = list(dict.fromkeys([*fetch.raw, *meta["raw"]]))
            break
    try:
        first = ons_first_release(fetch)
        historic.setdefault((first.period, first.available), first)
    except (RuntimeError, ValueError) as error:
        LOG.warning("ONS first estimate verification failed: %s", error)
    by_key = {(row.period, row.available): row for row in triangle}
    by_key.update(historic)
    fetch.save(config, url, by_key.values())


def ons_first_release(fetch):
    """Verified the latest GDP first quarterly estimate bulletin and its QQ chart CSV."""
    html = fetch.get(ONS_FIRST).decode()
    publication = re.search(r'"datePublished"\s*:\s*"(\d{4}-\d{2}-\d{2})T', html)
    chart = re.search(r'href="([^"]+/gdpfirstquarterlyestimateuk/[^"]+&format=csv)"', html)
    if publication is None or chart is None:
        raise ValueError("No dated ONS first estimate or chart link found")
    body = fetch.get(urljoin(ONS_FIRST, chart[1])).decode("utf-8-sig")
    if "quarter-on-previous-quarter growth" not in body.lower() or "GDP first quarterly estimate" not in body:
        raise ValueError("ONS chart did not identify the quarter-on-quarter first estimate")
    observations = []
    for row in csv.reader(io.StringIO(body)):
        if len(row) == 2 and (match := re.fullmatch(r"Q([1-4]) (\d{4})", row[0])):
            change = number(row[1])
            if change is not None:
                observations.append((date(int(match[2]), (int(match[1]) - 1) * 3 + 1, 1), change))
    if not observations:
        raise ValueError("No quarterly GDP observations in the ONS chart")
    reference, growth = max(observations)
    available = date.fromisoformat(publication[1])
    if not 0 < (available - month_end(date(reference.year, reference.month + 2, 1))).days <= 120:
        raise ValueError("The last chart observation did not match the bulletin's release window")
    return Vintage(reference, available, 100 * ((1 + growth / 100) ** 4 - 1), verified_release=True)


def philly_rows(body):
    rows = xlsx_rows(body)
    columns = next(rows)
    dates = {}
    for index, label in enumerate(columns):
        match = re.search(r"(\d{2})M(\d{1,2})$", str(label), re.I)
        if match:
            year = int(match[1])
            year += 1900 if year >= 60 else 2000
            dates[index] = month_end(date(year, int(match[2]), 1))
    if not dates:
        raise ValueError("No monthly Philadelphia Fed vintage columns")
    for row in rows:
        if not re.fullmatch(r"\d{4}(?:[:\-]?[QM]\d{1,2}|[:-]\d{1,2})", str(row[0]), re.I):
            continue
        reference = period(row[0].upper())
        yield from matrix_values(reference, ((available, row[index]) for index, available in dates.items()))


def matrix_values(reference, cells):
    # Blank matrix cells mean the publisher did not report the value in that snapshot.
    previous = None
    for available, cell in cells:
        value = number(cell)
        if value != previous:
            yield Vintage(reference, available, value)
        previous = value


def philly(store, client, selected=None):
    """The Philadelphia Fed ROUTPUT monthly-vintage quarterly workbook returned HTTP 200."""
    failures = []
    for identifier in selected or PHILLY_FILES:
        indicator, step, slug = PHILLY_FILES[identifier]
        fetch = Fetch(store, client)
        url = f"{PHILLY}{identifier}.xlsx"
        config = Series(
            "philly", identifier, "USA", indicator, step, "annualized" if step == 3 else "yoy", "month", True
        )
        try:
            body = fetch.get(url)
            if not zipfile.is_zipfile(io.BytesIO(body)):
                page = f"https://www.philadelphiafed.org/surveys-and-data/real-time-data-research/{slug}"
                html = fetch.get(page).decode().replace("&amp;", "&")
                download = re.search(r'href="([^"]+/' + re.escape(identifier) + r'\.xlsx[^"]*)"', html, re.I)
                if not download:
                    raise ValueError("No published workbook link")
                url = urljoin(page, download[1])
                body = fetch.get(url)
            fetch.save(config, url, philly_rows(body))
        except (RuntimeError, ValueError, zipfile.BadZipFile) as error:
            failures.append(f"{identifier}: {error}")
    if failures:
        raise RuntimeError("Philadelphia Fed collection failures: " + "; ".join(failures))


def dallas_rows(body):
    """Verified the Dallas Fed Canada real-GDP XLS: date cells across row 4 and quarterly rows."""
    book = xlrd.open_workbook(file_contents=body)
    sheet = book.sheet_by_index(0)
    dates = {
        index: month_end(xlrd.xldate_as_datetime(cell.value, book.datemode).date())
        for index, cell in enumerate(sheet.row(3))
        if cell.ctype == xlrd.XL_CELL_DATE
    }
    if not dates:
        raise ValueError("No Dallas Fed vintage date cells")
    for index in range(4, sheet.nrows):
        row = sheet.row_values(index)
        if number(row[1]) not in {1, 2, 3, 4} or number(row[2]) is None:
            continue
        reference = date(int(row[2]), (int(row[1]) - 1) * 3 + 1, 1)
        # The archive often omits old cells because the print issue had a limited table.
        cells = (
            (available, row[column]) for column, available in dates.items() if number(row[column]) is not None
        )
        yield from matrix_values(reference, cells)


def dallas(store, client, selected=None):
    failures = []
    for slug, country in COUNTRIES.items():
        if selected and country not in selected:
            continue
        fetch = Fetch(store, client)
        page = f"{DALLAS}{slug}.aspx"
        try:
            body = fetch.get(page).decode()
            links = re.findall(r'href="([^"]+real(?:GDP|GNP)\.xls)"', body, re.I)
            if not links:
                raise ValueError("No real-GDP workbook link")
            url = urljoin(page, links[0])
            config = Series("dallas", country, country, "real_gdp", 3, "annualized", "quarter", False)
            fetch.save(config, url, dallas_rows(fetch.get(url)))
        except (RuntimeError, ValueError, xlrd.XLRDError) as error:
            failures.append(f"{country}: {error}")
    if failures:
        raise RuntimeError("Dallas Fed collection failures: " + "; ".join(failures))


def oecd_snapshot(store, client, observed):
    """OECD dataflow registry exposed CLI, with no identifiable ORDRD vintage flow."""
    capture_oecd_index(store, client, observed, "cli", "DF_CLI", ".M.LI.IX._Z.AA.IX._Z.H")
    capture_oecd_index(store, client, observed, "business_orders", "DF_BTS", ".M.OB.PB.C.Y._Z.C.N")


def capture_oecd_index(store, client, observed, indicator, flow, key):
    fetch = Fetch(store, client)
    url = f"{OECD}/OECD.SDD.STES,DSD_STES@{flow},/{key}"
    body = fetch.get(url, params={"format": "csvfile", "startPeriod": f"{observed.year - 2}"})
    groups = defaultdict(list)
    seen = set()
    for row in csv_rows(body):
        key = row["REF_AREA"], period(row["TIME_PERIOD"])
        if key in seen:
            raise ValueError(f"Ambiguous OECD {indicator} dimensions for {key}")
        seen.add(key)
        groups[key[0]].append(Vintage(key[1], observed, number(row["OBS_VALUE"])))
    if not groups:
        raise ValueError(f"No OECD {indicator} observations found")
    source = f"oecd_{indicator}"
    previous = {
        series.native_id: (meta, rows) for series, meta, rows in store.captures() if series.source == source
    }
    for country, rows in groups.items():
        config = Series(
            source, country, country, indicator, 1, "published_growth", "day", True, predictor_only=True
        )
        meta, earlier = previous.get(country, ({}, []))
        # Within a day only the latest captured snapshot is used; other-series reads use the prior day.
        retained = [row for row in earlier if row.available < observed]
        checksum = list(dict.fromkeys([*meta.get("raw", ()), *fetch.raw]))
        store.save(config, datetime.now(UTC), url, checksum, [*retained, *rows])


def import_oecd(store, file, indicator, frequency, value_kind, seasonal):
    """Import one pre-filtered ORDRD measure exported with explicit vintage periods."""
    body = file.read_bytes()
    step = 3 if frequency == "Q" else 1
    if not re.fullmatch(r"[a-z][a-z0-9_]*", indicator):
        raise ValueError("An indicator must be a lowercase identifier")
    groups = defaultdict(list)
    for row in csv_rows(body):
        if row["FREQ"] != frequency:
            raise ValueError("The export must contain only the selected frequency")
        country = row["REF_AREA"]
        if not re.fullmatch(r"[A-Z0-9]{2,8}", country):
            raise ValueError(f"Invalid country code {country}")
        vintage = row["VINTAGE_PERIOD"]
        available = month_end(period(vintage)) if len(vintage) == 7 else date.fromisoformat(vintage)
        precision = "month" if len(vintage) == 7 else "day"
        groups[country, precision].append(
            Vintage(period(row["TIME_PERIOD"]), available, number(row["OBS_VALUE"]))
        )
    if not groups:
        raise ValueError("The OECD vintage export is empty")
    transforms = {"levels": "annualized" if step == 3 else "yoy", "growth_pp": "published_growth"}
    raw = store.archive(body)
    for (country, precision), rows in groups.items():
        series = Series(
            "oecd_archive",
            f"{country}-{indicator}-{precision}",
            country,
            indicator,
            step,
            transforms[value_kind],
            precision,
            seasonal,
        )
        store.save(series, datetime.now(UTC), file.name, [raw], rows)
