
#!/usr/bin/env python3
"""Download NFLverse data and build the Sleeper-based player ID map."""

import csv
import json
from collections import defaultdict
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError
import gzip
import sys

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "_site" / "data"
DATA.mkdir(parents=True, exist_ok=True)

YEARS_BACK = 7
ROSTER_YEARS_BACK = 7

BASE = "https://github.com/nflverse/nflverse-data/releases/download"
SLEEPER_URL = "https://api.sleeper.app/v1/players/nfl"
# Zentrale Sleeper-Datenbank mit täglichem Cache
SLEEPER_CACHE_DIR = ROOT / "data"
SLEEPER_CACHE_DIR.mkdir(parents=True, exist_ok=True)

SLEEPER_CACHE_FILE = SLEEPER_CACHE_DIR / "sleeper_players.json"
SLEEPER_UPDATE_FILE = SLEEPER_CACHE_DIR / "sleeper_last_update.json"

LOCAL_TIMEZONE = ZoneInfo("Europe/Berlin")

# Zentrale Zeit- und Saisonsteuerung.
TODAY = datetime.now(LOCAL_TIMEZONE).date()

# Das aktive Saisonjahr wechselt jedes Jahr am 01.03.
CURRENT_YEAR = (
    TODAY.year if TODAY.month >= 3 else TODAY.year - 1
)

# Kompatibler Verweis für bestehende Saisonlogik.
CURRENT_SEASON = CURRENT_YEAR

LAST_COMPLETED_SEASON = CURRENT_YEAR - 1

# Dauerhaftes Saisonarchiv
ARCHIVE_PATH = ROOT / "data" / "history_archive.json"
# Dauerhafte, unveränderliche Datenbank historischer Spieler
HISTORICAL_PLAYER_DB_PATH = (
    ROOT / "data" / "historical_player_database.json")

# Historische Spielerdatenbank nur auf ausdrückliche Anforderung initialisieren.
INITIALIZE_HISTORICAL_PLAYER_DB = (
    "--initialize-historical-player-db" in sys.argv
)

# Prüfliste für historische Spieler erstellen, ohne eine DB zu verändern.
REVIEW_HISTORICAL_PLAYER_DB = (
    "--review-historical-player-db" in sys.argv
)

if (
    INITIALIZE_HISTORICAL_PLAYER_DB
    and HISTORICAL_PLAYER_DB_PATH.exists()
):
    raise RuntimeError(
        "Historische Spielerdatenbank existiert bereits. "
        "Eine erneute Initialisierung ist nicht erlaubt."
    )

if not ARCHIVE_PATH.exists():
    raise RuntimeError("HistoryDB: Archivdatei fehlt.")

ARCHIVE_DATA = json.loads(
    ARCHIVE_PATH.read_text(encoding="utf-8")
)

ARCHIVED_SEASONS = {
    int(season)
    for season in ARCHIVE_DATA["meta"]["archived_seasons"]
}

# Nur noch nicht archivierte Saisons verarbeiten.
SEASONS_TO_PROCESS = [
    season
    for season in range(2013, CURRENT_SEASON + 1)
    if season not in ARCHIVED_SEASONS
]


def load_sleeper_players():
    today = datetime.now(LOCAL_TIMEZONE).date().isoformat()

    # Prüfen, ob die Daten heute bereits erfolgreich gespeichert wurden.
    try:
        metadata = json.loads(
            SLEEPER_UPDATE_FILE.read_text(encoding="utf-8")
        )

        cached_players = json.loads(
            SLEEPER_CACHE_FILE.read_text(encoding="utf-8")
        )

        if (
            metadata.get("last_successful_date") == today
            and isinstance(cached_players, dict)
            and cached_players
        ):
            print(f"Sleeper-Daten bereits heute geladen ({today}).")
            print(f"Verwende gespeicherte {len(cached_players)} Spieler.")
            return cached_players

    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError, AttributeError):
        pass

    # Kein gültiger Tages-Cache vorhanden: neu herunterladen.
    print(f"Sleeper-Daten müssen aktualisiert werden ({today}).")

    downloaded = request_bytes(SLEEPER_URL)
    fresh_players = json.loads(downloaded.decode("utf-8"))

    if not isinstance(fresh_players, dict) or not fresh_players:
        raise RuntimeError("Sleeper-Datenbank leer oder ungültig.")

    # Erst nach erfolgreicher Prüfung dauerhaft speichern.
    temp_data = SLEEPER_CACHE_FILE.with_suffix(".tmp")
    temp_data.write_bytes(downloaded)
    temp_data.replace(SLEEPER_CACHE_FILE)

    update_metadata = {
        "last_successful_date": today,
        "downloaded_at": datetime.now(LOCAL_TIMEZONE).isoformat(),
        "source": SLEEPER_URL,
        "player_count": len(fresh_players)
    }

    temp_metadata = SLEEPER_UPDATE_FILE.with_suffix(".tmp")
    temp_metadata.write_text(
        json.dumps(update_metadata, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8"
    )
    temp_metadata.replace(SLEEPER_UPDATE_FILE)

    print(f"Sleeper-Daten erfolgreich gespeichert: {len(fresh_players)} Spieler.")

    return fresh_players
# Einheitliche Fantasy-Positionsgruppen
POSITION_GROUPS = {
    "QB": {"QB"},
    "RB": {"RB"},
    "WR": {"WR"},
    "TE": {"TE"},
    "K": {"K", "PK"},
    "DL": {"DL", "DE", "DT", "NT", "EDGE"},
    "LB": {"LB", "ILB", "OLB", "MLB"},
    "DB": {
        "DB", "CB", "S", "FS", "SS",
        "SAF", "SAFETY", "CORNERBACK"
    }
}

POSITION_NORMALIZATION = {
    position: group
    for group, positions in POSITION_GROUPS.items()
    for position in positions
}


def normalize_fantasy_position(value):
    position = (clean(value) or "").strip().upper()
    return POSITION_NORMALIZATION.get(position)


def has_supported_sleeper_position(player):
    fantasy_positions = player.get("fantasy_positions")

    if not isinstance(fantasy_positions, list):
        fantasy_positions = []

    positions = [
        player.get("position"),
        *fantasy_positions
    ]

    return any(
        normalize_fantasy_position(position)
        for position in positions
    )
def is_eligible_sleeper_player(sleeper_id, player):

    # Explizit ausgeschlossene Spieler ignorieren.
    if sleeper_id in {"2110", "6618"}:
        return False

    # Ungültige Datensätze ignorieren.
    if not isinstance(player, dict):
        return False

    if clean(player.get("full_name")) == "Duplicate Player":
        return False

    # Nur aktive Sleeper-Spieler zulassen.
    if player.get("active") is not True:
        return False

    # Nur unterstützte Fantasy-Positionen zulassen.
    if not has_supported_sleeper_position(player):
        return False

    return True


def request_bytes(url):
    request = Request(
        url,
        headers={"User-Agent": "Dynasty-IDP-Trade-Calculator/1.0"}
    )
    with urlopen(request, timeout=180) as response:
        return response.read()


def download(url, target, optional=False):
    try:
        data = request_bytes(url)
        if not data:
            raise RuntimeError(f"Empty download: {target.name}")
        target.write_bytes(data)
        print(f"OK: {target.name}")

    except HTTPError as exc:
        target.unlink(missing_ok=True)
        if optional and exc.code in (404, 410):
            print(f"Optional file not available: {target.name}")
            return
        raise

def download_depth_chart(year):
    url = f"{BASE}/depth_charts/depth_charts_{year}.parquet"
    target = DATA / f"depth_charts_{year}.parquet"
    temp_target = target.with_suffix(".parquet.tmp")

    try:
        data = request_bytes(url)
    except HTTPError as exc:
        if exc.code in (404, 410):
            print(f"Optional file not available: {target.name}")
            return
        raise

    if not data:
        raise RuntimeError(f"Depth Chart Download leer: {target.name}")

    temp_target.write_bytes(data)
    temp_target.replace(target)

    print(f"OK: {target.name}")

def download_contracts():
    url = f"{BASE}/contracts/historical_contracts.parquet"
    parquet_file = DATA / "historical_contracts.parquet"
    target = DATA / "historical_contracts.csv"

    try:
        import pyarrow.parquet as pq

        parquet_file.write_bytes(request_bytes(url))

        table = pq.read_table(parquet_file)

        # Diagnose: Mehrere aktive Snapshot-Datensätze je OTC-ID
        source_rows = table.to_pylist()
        active_snapshot_counts = defaultdict(int)

        for source_row in source_rows:
            otc_id = str(source_row.get("otc_id") or "").strip()
            is_active = str(
                source_row.get("is_active") or ""
            ).strip().lower() in {"true", "1"}

            if otc_id and is_active:
                active_snapshot_counts[otc_id] += 1

        review_otc_ids = {
            otc_id
            for otc_id, count in active_snapshot_counts.items()
            if count > 1
        }

        audit_fields = [
            "record_source", "otc_id", "player", "team",
            "contract_type", "status", "year_signed",
            "is_active", "position", "years", "value"
        ]

        audit_rows = []

        for source_row in source_rows:
            otc_id = str(source_row.get("otc_id") or "").strip()
            is_active = str(
                source_row.get("is_active") or ""
            ).strip().lower() in {"true", "1"}

            if otc_id not in review_otc_ids or not is_active:
                continue

            audit_rows.append({
                "record_source": "active_snapshot",
                "otc_id": otc_id,
                "player": source_row.get("player"),
                "team": source_row.get("team"),
                "contract_type": "",
                "status": "",
                "year_signed": source_row.get("year_signed"),
                "is_active": source_row.get("is_active"),
                "position": source_row.get("position"),
                "years": source_row.get("years"),
                "value": source_row.get("value")
            })

        audit_target = DATA / "contract_active_audit.csv"

        with audit_target.open("w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=audit_fields)
            writer.writeheader()
            writer.writerows(audit_rows)

        print(
            f"OK: {audit_target.name} "
            f"({len(review_otc_ids)} Spieler, {len(audit_rows)} aktive Datensätze)"
        )
        
        
        # Aktuelle Verträge separat und ohne Vertragshistorie exportieren.
        current_contract_fields = [
            "otc_id",
            "player",
            "position",
            "team",
            "contract_start",
            "contract_end"
        ]

        current_contract_rows = []

        for source_row in source_rows:
            is_active = str(
                source_row.get("is_active") or ""
            ).strip().lower() in {"true", "1"}

            if not is_active:
                continue

            contract_start = None
            contract_end = None

            try:
                year_signed = int(float(source_row.get("year_signed")))
                years = int(float(source_row.get("years")))

                if 1900 <= year_signed <= 2200 and years > 0:
                    contract_start = year_signed
                    contract_end = year_signed + years - 1

                    history_by_key = {}

                    for item in source_row.get("contract_history") or []:
                        if not isinstance(item, dict):
                            continue

                        try:
                            history_year = int(float(item.get("year_signed")))
                            history_years = int(float(item.get("yrs")))
                        except (TypeError, ValueError):
                            continue

                        history_type = str(
                            item.get("contract_type") or ""
                        ).strip().lower()

                        key = (
                            history_year,
                            history_type,
                            history_years
                        )

                        history_by_key[key] = {
                            "year": history_year,
                            "years": history_years,
                            "type": history_type
                        }

                    history = sorted(
                        history_by_key.values(),
                        key=lambda item: item["year"]
                    )

                    running_end = None

                    for item in history:
                        if item["years"] <= 0:
                            continue

                        if "extension" in item["type"]:
                            if running_end is not None:
                                running_end += item["years"]
                            else:
                                running_end = (
                                    item["year"] + item["years"] - 1
                                )
                        else:
                            running_end = (
                                item["year"] + item["years"] - 1
                            )

                        if (
                            item["year"] == year_signed
                            and item["years"] == years
                        ):
                            contract_end = running_end

            except (TypeError, ValueError):
                pass

            current_contract_rows.append({
                "otc_id": source_row.get("otc_id"),
                "player": source_row.get("player"),
                "position": source_row.get("position"),
                "team": source_row.get("team"),
                "contract_start": contract_start,
                "contract_end": contract_end
            })

        current_contract_path = DATA / "current_contracts.csv"

        with current_contract_path.open(
            "w", encoding="utf-8", newline=""
        ) as file:
            writer = csv.DictWriter(
                file,
                fieldnames=current_contract_fields
            )
            writer.writeheader()
            writer.writerows(current_contract_rows)

        missing_dates = sum(
            1 for row in current_contract_rows
            if row["contract_start"] is None
            or row["contract_end"] is None
        )
        
        print(
            f"OK: {current_contract_path.name} "
            f"({len(current_contract_rows)} aktive Verträge, "
            f"{missing_dates} ohne vollständige Vertragsjahre)"
        )


        required = [
    "player",
    "position",
    "team",
    "is_active",
    "year_signed",
    "years",
    "value",
    "otc_id"
]

        missing = [col for col in required if col not in table.column_names]

        if missing:
            raise RuntimeError(
                f"Contract Parquet missing columns: {missing}"
            )

        table = table.select(required)

        with target.open("w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=required)
            writer.writeheader()
            writer.writerows(table.to_pylist())

        if target.stat().st_size == 0:
            raise RuntimeError("Contract CSV is empty")

        print(f"OK: {target.name}")

    except Exception:
        target.unlink(missing_ok=True)
        raise

    finally:
        parquet_file.unlink(missing_ok=True)




def clean(value):
    value = str(value or "").strip()
    return value if value and value.lower() not in {"nan", "none", "null"} else None

def validate_profile_value(field, value):
    value = clean(value)

    if not value or value.lower() in {"na", "n/a", "0"}:
        return None

    if field == "birth_date":
        try:
            return datetime.strptime(
                value[:10], "%Y-%m-%d"
            ).date().isoformat()
        except ValueError:
            return None

    if field == "height":
        try:
            if "-" in value:
                feet, inches = value.split("-", 1)
                number = int(feet) * 12 + int(inches)
            else:
                number = float(value)

            if not 1 <= number <= 100:
                return None

            return int(number) if float(number).is_integer() else None

        except (ValueError, TypeError):
            return None

    if field == "weight":
        try:
            number = float(value)

            if not 1 <= number <= 1000:
                return None

            return int(number) if number.is_integer() else None

        except (ValueError, TypeError):
            return None

    return None

def load_nflverse_players():
    path = DATA / "players.csv"
    with path.open("r", encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))

def check_historical_player_selection(players):
    total = len(players)

    checks = {
        "GSIS_ID": lambda p: bool(clean(p.get("gsis_id"))),
        "Name": lambda p: bool(clean(p.get("display_name"))),
        "Position": lambda p: bool(clean(p.get("position"))),
        "Geburtsdatum": lambda p: bool(
            validate_profile_value("birth_date", p.get("birth_date"))
        ),
        "Größe": lambda p: bool(
            validate_profile_value("height", p.get("height"))
        ),
        "Gewicht": lambda p: bool(
            validate_profile_value("weight", p.get("weight"))
        ),
        "Draftinformationen": lambda p: (
            bool(clean(p.get("draft_pick")))
            or (
                not clean(p.get("draft_year"))
                and bool(clean(p.get("rookie_season")))
            )
        )
    }

    print("\n" + "=" * 45)
    print("HISTORISCHE SPIELERDB – AUSWAHLPRÜFUNG")
    print("=" * 45)

    for name, check in checks.items():
        count = sum(1 for player in players if check(player))
        print(f"{name}: {count} / {total}")

    selected = [
        player
        for player in players
        if all(check(player) for check in checks.values())
    ]

    print("-" * 45)
    print(f"Alle Kriterien erfüllt: {len(selected)} / {total}")
    print(f"Ausgeschlossen: {total - len(selected)}")
    print("=" * 45 + "\n")

    return selected

def load_nflverse_draft_picks():
    path = DATA / "draft_picks.csv"

    with path.open("r", encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)

        required = {
            "season",
            "round",
            "pick",
            "gsis_id"
        }

        if not required.issubset(reader.fieldnames or []):
            raise RuntimeError(
                "Draft-Picks-CSV: Benötigte Spalten fehlen."
            )

        rows = list(reader)

    if not rows:
        raise RuntimeError(
            "Draft-Picks-CSV enthält keine Datensätze."
        )

    return rows

def create_historical_player_review(
    players,
    draft_picks,
    current_gsis_ids
):
    draft_by_gsis = {}

    for pick in draft_picks:
        gsis_id = clean(pick.get("gsis_id"))

        if gsis_id:
            draft_by_gsis.setdefault(gsis_id, []).append(pick)

    review_entries = []
    missing_gsis_count = 0
    excluded_current_count = 0
    seen_gsis_ids = set()

    for player in players:
        gsis_id = clean(player.get("gsis_id"))

        if not gsis_id:
            missing_gsis_count += 1
            continue

        if gsis_id in current_gsis_ids:
            excluded_current_count += 1
            continue

        if gsis_id in seen_gsis_ids:
            raise RuntimeError(
                f"Doppelte GSIS-ID in NFLverse-Spielerliste: {gsis_id}"
            )

        seen_gsis_ids.add(gsis_id)

        missing = []

        first_name = clean(player.get("first_name"))
        last_name = clean(player.get("last_name"))

        if not first_name or not last_name:
            display_name = clean(player.get("display_name")) or ""
            name_parts = display_name.split()

            if not first_name and len(name_parts) >= 2:
                first_name = " ".join(name_parts[:-1])

            if not last_name and name_parts:
                last_name = name_parts[-1]

        if not first_name:
            missing.append("Vorname")

        if not last_name:
            missing.append("Nachname")

        position = clean(player.get("position"))

        if not normalize_fantasy_position(position):
            missing.append("Position")

        for field, label in (
            ("birth_date", "Geburtsdatum"),
            ("height", "Größe"),
            ("weight", "Gewicht")
        ):
            if not validate_profile_value(field, player.get(field)):
                missing.append(label)

        player_draft = draft_by_gsis.get(gsis_id, [])

        if not player_draft and not clean(player.get("draft_pick")):
            missing.append(
                "Draftposition – möglicherweise Undrafted"
            )

        if missing:
            review_entries.append({
                "gsis_id": gsis_id,
                "line": (
                    f"{last_name or 'FEHLT'}, "
                    f"{first_name or 'FEHLT'}, "
                    f"{position or 'FEHLT'}, "
                    f"{'; '.join(missing)}"
                )
            })

    review_entries.sort(
        key=lambda item: item["line"].casefold()
    )

    output_lines = [
        "HISTORISCHE SPIELER – MANUELLE PRÜFLISTE",
        "",
        "Bitte fehlende Angaben ergänzen.",
        "Die GSIS-ID-Zeilen unbedingt unverändert lassen.",
        ""
    ]

    for entry in review_entries:
        output_lines.append(entry["line"])
        output_lines.append(f"# GSIS-ID: {entry['gsis_id']}")
        output_lines.append("")

    output_path = ROOT / "historical_player_review.txt"

    output_path.write_text(
        "\n".join(output_lines),
        encoding="utf-8"
    )

    print("")
    print("=" * 50)
    print("HISTORISCHE SPIELER – MANUELLE PRÜFLISTE")
    print("=" * 50)
    print(f"Spieler mit fehlenden Angaben: {len(review_entries)}")
    print(f"Bereits in SpielerDB ausgeschlossen: {excluded_current_count}")
    print(f"Ohne GSIS-ID nicht zuordenbar: {missing_gsis_count}")
    print(f"Prüfliste erstellt: {output_path.name}")
    print("=" * 50)
                    


def normalize_external_id(value):
    value = clean(value)

    if not value or value.lower() in {"na", "n/a", "0"}:
        return None

    return value

def load_current_gsis_ids_for_review():
    map_path = ROOT / "player_id_map.json"

    if not map_path.exists():
        raise RuntimeError(
            "SpielerDB fehlt. Prüfliste kann nicht sicher erstellt werden."
        )

    try:
        data = json.loads(map_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise RuntimeError(
            "SpielerDB kann für die Prüfliste nicht gelesen werden."
        ) from exc

    players = data.get("players")

    if not isinstance(players, dict):
        raise RuntimeError(
            "SpielerDB enthält keine gültige Spielerliste."
        )

    current_gsis_ids = set()

    for player in players.values():
        gsis_id = clean(player.get("gsis_id"))

        if gsis_id:
            current_gsis_ids.add(gsis_id)

        external_ids = player.get("external_ids")

        if isinstance(external_ids, dict):
            gsis_id = clean(external_ids.get("gsis_id"))

            if gsis_id:
                current_gsis_ids.add(gsis_id)

    return current_gsis_ids
    
def build_external_id_resolver(players):
    indexes = defaultdict(set)

    for bs_id, player in players.items():
        external_ids = player.get("external_ids")

        if isinstance(external_ids, dict):
            for id_type, value in external_ids.items():
                value = normalize_external_id(value)

                if value:
                    indexes[(id_type.lower(), value)].add(bs_id)

        # Legacy-Felder weiterhin berücksichtigen.
        for id_type in (
            "sleeper_id",
            "gsis_id",
            "pfr_id",
            "otc_id"
        ):
            value = normalize_external_id(player.get(id_type))

            if value:
                indexes[(id_type, value)].add(bs_id)

    def resolve(id_type, external_id):
        id_type = str(id_type or "").strip().lower()
        external_id = normalize_external_id(external_id)

        if not id_type or not external_id:
            return {
                "status": "missing",
                "bs_id": None
            }

        matches = indexes.get((id_type, external_id), set())

        if len(matches) == 1:
            return {
                "status": "matched",
                "bs_id": next(iter(matches))
            }

        if len(matches) > 1:
            return {
                "status": "ambiguous",
                "bs_id": None,
                "candidates": sorted(matches)
            }

        return {
            "status": "not_found",
            "bs_id": None
        }

    return resolve


def build_player_id_map():
    raw_players = load_sleeper_players()
    public_sleeper_file = DATA / "sleeper_players.json"
    public_sleeper_file.write_bytes(SLEEPER_CACHE_FILE.read_bytes())
    nflverse_rows = load_nflverse_players()
    selected_historical_players = check_historical_player_selection(
    nflverse_rows)

    # Bisherige Datenbank laden.
    map_path = ROOT / "player_id_map.json"

    try:
        previous = json.loads(map_path.read_text(encoding="utf-8"))
        previous_players = previous.get("players", {})
    except (FileNotFoundError, json.JSONDecodeError):
        previous = {}
        previous_players = {}

    # Bisherige Spielerdatensätze vereinheitlichen.
    old_records = []

    for old_key, old_record in previous_players.items():
        record = dict(old_record)
        record["internal_id"] = record.get("internal_id") or old_key
        old_records.append(record)


    # Einmalige Bereinigung unzulässiger Altspieler.
    if previous.get("legacy_player_cleanup_version", 0) < 1:
        eligible_sleeper_ids = {
            str(sleeper_id)
            for sleeper_id, player in raw_players.items()
            if is_eligible_sleeper_player(sleeper_id, player)
        }

        old_count = len(old_records)

        removed_old_records = [
            record
            for record in old_records
            if str(record.get("sleeper_id") or "").strip()
            not in eligible_sleeper_ids
        ]

        old_records = [
            record
            for record in old_records
            if str(record.get("sleeper_id") or "").strip()
            in eligible_sleeper_ids
        ]

        removed_count = len(removed_old_records)

        print(
            f"Einmalige Altspieler-Bereinigung: "
            f"{removed_count} unzulässige Datensätze entfernt."
        )
    else:
        print("Einmalige Altspieler-Bereinigung bereits abgeschlossen.")
    
    # BS-ID-Format auf BS_ + vierstellige Hex-ID umstellen.
    new_id_format = "BS_0001-BS_FFFF"
    old_id_format = previous.get("id_format")

    reserved_sleeper_ids = dict(previous.get("reserved_sleeper_ids", {}))
    reserved_internal_ids = set(previous.get("reserved_internal_ids", []))

    def convert_bs_id(value):
        if not isinstance(value, str):
            raise RuntimeError(f"Ungültige BS-ID: {value}")

        if len(value) == 7 and value.startswith("BS_") and all(
            c in "0123456789ABCDEF" for c in value[3:]
        ):
            return value

        if len(value) == 6 and value.startswith("BS") and all(
            c in "0123456789ABCDEF" for c in value[2:]
        ):
            return f"BS_{value[2:]}"

        raise RuntimeError(f"Ungültige bisherige BS-ID: {value}")

    # Bestehende IDs umformatieren, aber niemals neu vergeben.
    if old_id_format == "BS0001-BSFFFF":
        for record in old_records:
            record["internal_id"] = convert_bs_id(record["internal_id"])

        reserved_sleeper_ids = {
            sleeper_id: convert_bs_id(internal_id)
            for sleeper_id, internal_id in reserved_sleeper_ids.items()
        }

        reserved_internal_ids = {
            convert_bs_id(internal_id)
            for internal_id in reserved_internal_ids
        }

    elif old_id_format != new_id_format:
        raise RuntimeError(
            f"Unbekanntes BS-ID-Format in Registry: {old_id_format}"
        )

    # Separate historische Spielerdatenbank laden.
    if HISTORICAL_PLAYER_DB_PATH.exists():
        try:
            historical_database = json.loads(
                HISTORICAL_PLAYER_DB_PATH.read_text(encoding="utf-8")
            )
        except (json.JSONDecodeError, OSError) as exc:
            raise RuntimeError(
                "Historische Spielerdatenbank kann nicht gelesen werden."
            ) from exc

        historical_players = historical_database.get("players")

        if not isinstance(historical_players, dict):
            raise RuntimeError(
                "Ungültige historische Spielerdatenbank."
            )

    elif INITIALIZE_HISTORICAL_PLAYER_DB:
        historical_players = {}

    else:
        raise RuntimeError(
            "Historische Spielerdatenbank fehlt. "
            "Eine automatische Neuerstellung ist nicht erlaubt."
        )

    # Historische BS-IDs prüfen und dauerhaft reservieren.
    for historical_bs_id, historical_player in historical_players.items():
        historical_bs_id = convert_bs_id(historical_bs_id)

        if not isinstance(historical_player, dict):
            raise RuntimeError(
                f"Ungültiger historischer Spielerdatensatz: "
                f"{historical_bs_id}"
            )

        if historical_bs_id in {
            record.get("internal_id") for record in old_records
        }:
            raise RuntimeError(
                f"BS_ID doppelt vergeben: {historical_bs_id}"
            )

        reserved_internal_ids.add(historical_bs_id)

    # Alle jemals vergebenen BS-IDs dauerhaft reservieren.
    for record in old_records:
        sleeper_id = clean(record.get("sleeper_id"))
        internal_id = record.get("internal_id")

        if sleeper_id and internal_id:
            previous_id = reserved_sleeper_ids.get(sleeper_id)

            if previous_id and previous_id != internal_id:
                raise RuntimeError(
                    f"Widersprüchliche BS-ID für Sleeper-ID {sleeper_id}"
                )

            reserved_sleeper_ids[sleeper_id] = internal_id

        if internal_id:
            reserved_internal_ids.add(internal_id)

    # Doppelte BS-IDs in den bisherigen Spielerdatensätzen erkennen.
    old_internal_ids = [
        record.get("internal_id")
        for record in old_records
        if record.get("internal_id")
    ]

    if len(old_internal_ids) != len(set(old_internal_ids)):
        raise RuntimeError(
            "Doppelte BS-IDs in bisherigen Spielerdatensätzen."
        )

    # Historische Sleeper-IDs dürfen dieselbe BS-ID referenzieren.
    # Eine BS-ID bleibt auch bei einer Änderung der Sleeper-ID erhalten.
    # Die Eindeutigkeit der aktuell aktiven Spieler wird separat geprüft.
    for sleeper_id, internal_id in reserved_sleeper_ids.items():
        convert_bs_id(internal_id)

    used_numbers = {
        int(internal_id[3:], 16)
        for internal_id in reserved_internal_ids
    }

    next_number = max(used_numbers, default=0) + 1

    def new_internal_id():
        nonlocal next_number

        if next_number > 0xFFFF:
            raise RuntimeError("Alle verfügbaren BS-Hex-IDs sind vergeben.")

        result = f"BS_{next_number:04X}"
        next_number += 1
        reserved_internal_ids.add(result)
        return result


    # Alte Datensätze anhand der Sleeper-ID wiederfinden.
    old_by_sleeper = {}

    for record in old_records:
        sleeper_id = clean(record.get("sleeper_id"))

        if sleeper_id:
            if sleeper_id in old_by_sleeper:
                raise RuntimeError(
                    f"Doppelte Sleeper-ID in bisheriger Datenbank: {sleeper_id}"
                )

            old_by_sleeper[sleeper_id] = record

    # Alte Datensätze zusätzlich über eindeutige GSIS-IDs wiederfinden.
    # Mehrdeutige GSIS-Zuordnungen werden niemals automatisch verwendet.
    old_by_gsis = defaultdict(dict)

    for record in old_records:
        external_ids = record.get("external_ids")
        if not isinstance(external_ids, dict):
            external_ids = {}

        gsis_values = {
            value
            for value in (
                clean(record.get("gsis_id")),
                clean(external_ids.get("gsis_id"))
            )
            if value
        }

        for gsis_id in gsis_values:
            internal_id = record.get("internal_id")
            if internal_id:
                old_by_gsis[gsis_id][internal_id] = record

    
    # NFLverse-Verknüpfungen vorbereiten.
    nflverse_by_gsis = defaultdict(set)
    nflverse_profile_by_gsis = defaultdict(lambda: defaultdict(set))
    otc_to_gsis = defaultdict(set)
    pfr_to_gsis = defaultdict(set)

    # Unabhängige Zuordnung: PFR-ID -> OTC-ID.
    pfr_to_otc = defaultdict(set)

    for row in nflverse_rows:
        gsis = clean(row.get("gsis_id"))
        otc_id = clean(row.get("otc_id"))
        pfr_id = clean(row.get("pfr_id"))

        if gsis:
            profile = nflverse_profile_by_gsis[gsis]

            for field in ("birth_date", "height", "weight"):
                value = clean(row.get(field))

                if value and value.lower() not in {"na", "n/a", "0"}:
                    profile[field].add(value)

        # PFR und OTC unabhängig von GSIS erfassen.
        if pfr_id and otc_id:
            pfr_to_otc[pfr_id].add(otc_id)

        # Bisherige GSIS-Zuordnung vorerst beibehalten.
        if gsis:
            nflverse_by_gsis[gsis].add((otc_id, pfr_id))

            if otc_id:
                otc_to_gsis[otc_id].add(gsis)

            if pfr_id:
                pfr_to_gsis[pfr_id].add(gsis)


    
    # Doppelte GSIS-IDs nur unter den tatsächlich zugelassenen
    # Sleeper-Spielern erkennen.
    sleeper_gsis_counts = defaultdict(int)

    for sleeper_id, player in raw_players.items():
        sleeper_id = str(sleeper_id)

        if not is_eligible_sleeper_player(sleeper_id, player):
            continue

        gsis = clean(player.get("gsis_id"))
        if gsis:
            sleeper_gsis_counts[gsis] += 1

        # Die zentrale Datenbank enthält ausschließlich aktuelle Sleeper-Spieler.
    # Alte Spieler-IDs bleiben lediglich reserviert.
    players = {}
    unresolved = []
  
    # Nur Spieler übernehmen, die auch in der App zugelassen sind.
    for sleeper_id, player in raw_players.items():
        sleeper_id = str(sleeper_id)

        if not is_eligible_sleeper_player(sleeper_id, player):
            continue

        gsis = clean(player.get("gsis_id"))

        old_record = old_by_sleeper.get(sleeper_id)

        if old_record:
            internal_id = old_record["internal_id"]
            record = dict(old_record)

        elif sleeper_id in reserved_sleeper_ids:
            internal_id = reserved_sleeper_ids[sleeper_id]
            record = {}

        elif gsis and len(old_by_gsis.get(gsis, {})) == 1:
            old_record = next(iter(old_by_gsis[gsis].values()))
            internal_id = old_record["internal_id"]
            record = dict(old_record)

        else:
            internal_id = new_internal_id()
            record = {}

        reserved_sleeper_ids[sleeper_id] = internal_id

        record.update({
            "bs_id": internal_id,
            "internal_id": internal_id,
            "sleeper_id": sleeper_id,
            "gsis_id": gsis or clean(record.get("gsis_id")),
            "otc_id": clean(record.get("otc_id")),
            "pfr_id": clean(record.get("pfr_id")),
            "name": clean(player.get("full_name")) or (
                f"{clean(player.get('first_name')) or ''} "
                f"{clean(player.get('last_name')) or ''}"
            ).strip(),
            "position": clean(player.get("position")),
            "team": clean(player.get("team")),
            "active": player.get("active"),
            "in_sleeper": True
        })

        if not gsis:
            unresolved.append({
                "internal_id": internal_id,
                "sleeper_id": sleeper_id,
                "reason": "Sleeper player has no GSIS ID"
            })

        elif sleeper_gsis_counts[gsis] != 1:
            unresolved.append({
                "internal_id": internal_id,
                "sleeper_id": sleeper_id,
                "gsis_id": gsis,
                "reason": "GSIS ID is shared by multiple Sleeper players"
            })

        else:
            nflverse_matches = nflverse_by_gsis.get(gsis, set())

            if len(nflverse_matches) == 1:
                otc_id, pfr_id = next(iter(nflverse_matches))

                if otc_id and otc_to_gsis[otc_id] == {gsis}:
                    record["otc_id"] = otc_id

                if pfr_id and pfr_to_gsis[pfr_id] == {gsis}:
                    record["pfr_id"] = pfr_id

            elif len(nflverse_matches) > 1:
                unresolved.append({
                    "internal_id": internal_id,
                    "sleeper_id": sleeper_id,
                    "gsis_id": gsis,
                    "reason": "Multiple conflicting NFLverse records for GSIS ID"
                })

        players[internal_id] = record
        

    # Alle verfügbaren externen IDs aus dem Crosswalk
    # unabhängig von einer vorhandenen GSIS-ID übernehmen.
    crosswalk_fields = [
        "mfl_id", "sportradar_id", "fantasypros_id",
        "gsis_id", "pff_id", "nfl_id", "espn_id",
        "yahoo_id", "fleaflicker_id", "cbs_id",
        "pfr_id", "cfbref_id", "rotowire_id",
        "rotoworld_id", "ktc_id", "stats_id",
        "stats_global_id", "fantasy_data_id", "swish_id"
    ]

    def clean_crosswalk_id(value):
        value = clean(value)
        if not value or value.lower() in {"na", "n/a", "0"}:
            return None
        return value

    crosswalk_path = ROOT / "data" / "db_playerids.csv"
    crosswalk_candidates = defaultdict(lambda: defaultdict(set))
    crosswalk_names = defaultdict(set)
    crosswalk_by_name = defaultdict(list)
    crosswalk_profile_candidates = defaultdict(lambda: defaultdict(set))
    
    with crosswalk_path.open(
        "r", encoding="utf-8-sig", newline=""
    ) as file:
        for row in csv.DictReader(file):
            row = dict(row)

            name = clean(row.get("name"))
            if name:
                normalized_name = " ".join(name.casefold().split())
                crosswalk_by_name[normalized_name].append(row)

            sleeper_id = clean_crosswalk_id(row.get("sleeper_id"))
            if not sleeper_id:
                continue
                
            for field in ("birth_date", "height", "weight"):
                crosswalk_field = "birthdate" if field == "birth_date" else field
                value = clean(row.get(crosswalk_field))

                if value and value.lower() not in {"na", "n/a", "0"}:
                    crosswalk_profile_candidates[sleeper_id][field].add(value)

            if name:
                crosswalk_names[sleeper_id].add(
                    " ".join(name.casefold().split())
                )

            for field in crosswalk_fields:
                value = clean_crosswalk_id(row.get(field))
                if value:
                    crosswalk_candidates[sleeper_id][field].add(value)

    players_by_name = defaultdict(list)

    for bs_id, record in players.items():
        name = clean(record.get("name"))

        if name:
            normalized_name = " ".join(name.casefold().split())
            players_by_name[normalized_name].append((bs_id, record))

    crosswalk_rows_by_bs = {}

    for normalized_name, csv_rows in crosswalk_by_name.items():
        # Nur genau einen CSV-Datensatz ohne Sleeper-ID akzeptieren.
        if len(csv_rows) != 1:
            continue

        csv_row = csv_rows[0]

        if clean_crosswalk_id(csv_row.get("sleeper_id")):
            continue

        # Auch der Spielername muss in der SpielerDB eindeutig sein.
        db_matches = players_by_name.get(normalized_name, [])

        if len(db_matches) != 1:
            continue

        bs_id, player_record = db_matches[0]

        csv_position = normalize_fantasy_position(
            csv_row.get("position")
        )
        player_position = normalize_fantasy_position(
            player_record.get("position")
        )

        # Keine Zuordnung bei fehlender oder abweichender Positionsgruppe.
        if not csv_position or csv_position != player_position:
            continue

        crosswalk_rows_by_bs[bs_id] = csv_row
    
    external_ids_by_bs = {}

    # Alle bisherigen und neu gefundenen IDs zusammenführen.
    id_fields = set(crosswalk_fields) | {"otc_id"}

    for bs_id, record in players.items():
        sleeper_id = clean_crosswalk_id(record.get("sleeper_id"))
        candidates = defaultdict(set)

        # Neue IDs nur bei widerspruchsfreien Sleeper-Zuordnungen übernehmen.
        if sleeper_id and len(crosswalk_names[sleeper_id]) <= 1:
            for field, values in crosswalk_candidates[sleeper_id].items():
                candidates[field].update(values)

        # Fehlende Sleeper-ID-Zuordnungen über den geprüften Namen ergänzen.
        name_matched_row = crosswalk_rows_by_bs.get(bs_id)

        if name_matched_row:
            for field in crosswalk_fields:
                value = clean_crosswalk_id(name_matched_row.get(field))
                if value:
                    candidates[field].add(value)

        # Bereits gespeicherte externe IDs erhalten.
        previous_external_ids = record.get("external_ids")
        if isinstance(previous_external_ids, dict):
            for field, value in previous_external_ids.items():
                if field in id_fields:
                    value = clean_crosswalk_id(value)
                    if value:
                        candidates[field].add(value)

        # Vorhandene Legacy-Felder ebenfalls berücksichtigen.
        for field in ("gsis_id", "pfr_id", "otc_id"):
            value = clean_crosswalk_id(record.get(field))
            if value:
                candidates[field].add(value)

        external_ids = {}

        for field, values in candidates.items():
            if len(values) == 1:
                external_ids[field] = next(iter(values))
                continue

            # Bei widersprüchlichen Werten eine bisherige ID bevorzugen.
            previous_value = None
            if isinstance(previous_external_ids, dict):
                previous_value = clean_crosswalk_id(
                    previous_external_ids.get(field)
                )

            if not previous_value:
                previous_value = clean_crosswalk_id(record.get(field))

            if previous_value:
                external_ids[field] = previous_value

            unresolved.append({
                "internal_id": bs_id,
                "sleeper_id": sleeper_id,
                "id_type": field,
                "reason": "Conflicting values for external ID",
                "values": sorted(values)
            })
            
        
        if sleeper_id:
            external_ids["sleeper_id"] = sleeper_id

        external_ids_by_bs[bs_id] = external_ids

    # PFR-IDs zunächst eindeutig einem BS-Spieler zuordnen.
    pfr_owners = defaultdict(set)

    for bs_id, external_ids in external_ids_by_bs.items():
        pfr_id = external_ids.get("pfr_id")
        if pfr_id:
            pfr_owners[pfr_id].add(bs_id)

    # Fehlende OTC-IDs nur bei eindeutiger PFR-Zuordnung ergänzen.
    for bs_id, external_ids in external_ids_by_bs.items():
        pfr_id = external_ids.get("pfr_id")

        if not pfr_id:
            continue

        if len(pfr_owners[pfr_id]) > 1:
            unresolved.append({
                "internal_id": bs_id,
                "id_type": "pfr_id",
                "reason": "PFR ID belongs to multiple players",
                "pfr_id": pfr_id,
                "players": sorted(pfr_owners[pfr_id])
            })
            continue

        otc_candidates = pfr_to_otc.get(pfr_id, set())
        existing_otc_id = external_ids.get("otc_id")

        if len(otc_candidates) == 1:
            mapped_otc_id = next(iter(otc_candidates))

            if not existing_otc_id:
                external_ids["otc_id"] = mapped_otc_id

            elif existing_otc_id != mapped_otc_id:
                unresolved.append({
                    "internal_id": bs_id,
                    "id_type": "otc_id",
                    "reason": "PFR mapping conflicts with existing OTC ID",
                    "existing_value": existing_otc_id,
                    "mapped_value": mapped_otc_id
                })

        elif len(otc_candidates) > 1:
            unresolved.append({
                "internal_id": bs_id,
                "id_type": "otc_id",
                "reason": "Multiple OTC IDs found for PFR ID",
                "pfr_id": pfr_id,
                "values": sorted(otc_candidates)
            })

        # Alle externen IDs ihren Spielern zuordnen.
    external_id_owners = defaultdict(set)

    for bs_id, external_ids in external_ids_by_bs.items():
        for field, value in external_ids.items():
            external_id_owners[(field, value)].add(bs_id)

    # Doppelte externe IDs als ungelöste Konflikte speichern.
    # Die IDs bleiben in der PlayerDB erhalten.
    # Der zentrale Resolver behandelt sie später als mehrdeutig.
    for (field, value), owners in external_id_owners.items():
        if len(owners) > 1:
            # PFR-Konflikte wurden bereits gesondert erfasst.
            if field == "pfr_id":
                continue

            unresolved.append({
                "id_type": field,
                "external_id": value,
                "reason": "External ID belongs to multiple players",
                "players": sorted(owners)
            })
 

    # Geprüfte IDs in die SpielerDB übernehmen.
    for bs_id, external_ids in external_ids_by_bs.items():
        record = players[bs_id]
        record["external_ids"] = external_ids

        # Bestehende Felder für die App kompatibel halten.
        for field in ("gsis_id", "pfr_id", "otc_id"):
            record[field] = external_ids.get(field)

        gsis = clean(record.get("gsis_id"))
        sleeper_id = clean(record.get("sleeper_id"))

        profile_fields = {
            "birth_date": "birth_date",
            "height": "height_inches",
            "weight": "weight_lbs"
        }

        for source_field, target_field in profile_fields.items():
            value = None

            # Quelle 1: NFLverse – nur bei eindeutiger GSIS-Zuordnung
            if (
                gsis
                and len(external_id_owners.get(("gsis_id", gsis), set())) == 1
            ):
                candidates = nflverse_profile_by_gsis.get(
                    gsis, {}
                ).get(source_field, set())

                if len(candidates) == 1:
                    value = validate_profile_value(
                        source_field, next(iter(candidates))
                    )

            # Quelle 2: Crosswalk – nur bei eindeutiger Angabe
            if value is None and sleeper_id:
                candidates = crosswalk_profile_candidates.get(
                    sleeper_id, {}
                ).get(source_field, set())

                if len(candidates) == 1:
                    value = validate_profile_value(
                        source_field, next(iter(candidates))
                    )

            # Quelle 3: Sleeper
            if value is None and sleeper_id:
                sleeper_record = raw_players.get(sleeper_id, {})
                value = validate_profile_value(
                    source_field,
                    sleeper_record.get(source_field)
                )

            # Nur gültige Werte übernehmen.
            # Ohne gültige Quelle bleibt der bisherige DB-Wert erhalten.
            if value is not None:
                record[target_field] = value

    # Spieler aus der aktuellen SpielerDB aus der historischen
    # Spielerauswahl ausschließen.
    current_gsis_ids = set()

    for current_player in players.values():
        gsis_id = clean(current_player.get("gsis_id"))

        if gsis_id:
            current_gsis_ids.add(gsis_id)

        external_ids = current_player.get("external_ids")

        if isinstance(external_ids, dict):
            gsis_id = clean(external_ids.get("gsis_id"))

            if gsis_id:
                current_gsis_ids.add(gsis_id)

    historical_before_exclusion = len(selected_historical_players)

    selected_historical_players = [
        player
        for player in selected_historical_players
        if clean(player.get("gsis_id")) not in current_gsis_ids
    ]

    excluded_current_players = (
        historical_before_exclusion - len(selected_historical_players)
    )

    print(
        "Historische Spieler bereits in SpielerDB: "
        f"{excluded_current_players} ausgeschlossen."
    )
    print(
        "Verbleibende historische Spieler: "
        f"{len(selected_historical_players)}"
    )

    # Historische Spielerdatenbank genau einmal initialisieren.
    if INITIALIZE_HISTORICAL_PLAYER_DB:
        historical_gsis_ids = set()

        for player in selected_historical_players:
            gsis_id = clean(player.get("gsis_id"))

            if not gsis_id:
                raise RuntimeError(
                    "Historischer Spieler ohne GSIS-ID erkannt."
                )

            if gsis_id in historical_gsis_ids:
                raise RuntimeError(
                    f"Doppelte GSIS-ID in historischer Auswahl: {gsis_id}"
                )

            historical_gsis_ids.add(gsis_id)

        for player in selected_historical_players:
            internal_id = new_internal_id()

            historical_players[internal_id] = {
                "gsis_id": clean(player.get("gsis_id")),
                "name": clean(player.get("display_name")),
                "position": clean(player.get("position")),
                "team": clean(player.get("team")),
                "birth_date": clean(player.get("birth_date")),
                "height": clean(player.get("height")),
                "weight": clean(player.get("weight")),
                "draft_year": clean(player.get("draft_year")),
                "draft_round": clean(player.get("draft_round")),
                "draft_pick": clean(player.get("draft_pick")),
                "rookie_season": clean(player.get("rookie_season"))
            }

        historical_database = {
            "version": 1,
            "initialized_at": datetime.now(timezone.utc).isoformat(),
            "source": "NFLverse historical player registry",
            "id_format": "BS_0001-BS_FFFF",
            "player_count": len(historical_players),
            "players": historical_players
        }

        HISTORICAL_PLAYER_DB_PATH.write_text(
            json.dumps(
                historical_database,
                indent=2,
                ensure_ascii=False
            ) + "\n",
            encoding="utf-8"
        )

        print(
            "Historische Spielerdatenbank initialisiert: "
            f"{len(historical_players)} Spieler"
        )
    
    # Spieler, deren GSIS-ID nun über den Crosswalk gefunden wurde,
    # nicht länger als ungelöst führen.
    unresolved = [
        item for item in unresolved
        if not (
            item.get("reason") == "Sleeper player has no GSIS ID"
            and players.get(item.get("internal_id"), {}).get("gsis_id")
        )
    ]

    # Abschließende Eindeutigkeitsprüfung.
    all_ids = [record["internal_id"] for record in players.values()]

    if len(all_ids) != len(set(all_ids)):
        raise RuntimeError("Doppelte interne BS-IDs erkannt.")

    result = {
        "legacy_player_cleanup_version": 1,
        "version": 2,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": "Sleeper NFL player database",
        "id_format": "BS_0001-BS_FFFF",
        "player_count": sum(
            1 for p in players.values() if p.get("in_sleeper")
        ),
        "registry_count": len(players),
        "reserved_sleeper_ids": reserved_sleeper_ids,
        "reserved_internal_ids": sorted(reserved_internal_ids),
        "unresolved_count": len(unresolved),
        "players": players,
        "unresolved": unresolved
    }

    # Vollständige BS-ID-Registry speichern.
    output = json.dumps(result, indent=2, ensure_ascii=False) + "\n"

    map_path.write_text(output, encoding="utf-8")

    (ROOT / "_site" / "player_id_map.json").write_text(
        output, encoding="utf-8"
    )

    # Unveränderte historische Datenbank für die Website bereitstellen.
    historical_site_path = (
        ROOT / "_site" / "historical_player_database.json"
    )

    historical_site_path.write_bytes(
        HISTORICAL_PLAYER_DB_PATH.read_bytes()
    )

    # Eigenständige Spielerdatenbank ohne ID-Reservierungsverwaltung.
    player_database = {
        "version": 1,
        "generated_at": result["generated_at"],
        "source": "Sleeper + NFLverse",
        "id_format": "BS_0001-BS_FFFF",
        "player_count": result["player_count"],
        "registry_count": result["registry_count"],
        "unresolved_count": result["unresolved_count"],
        "players": players,
        "unresolved": unresolved
    }

    player_database_output = json.dumps(
        player_database, indent=2, ensure_ascii=False
    ) + "\n"

    (ROOT / "_site" / "player_database.json").write_text(
        player_database_output, encoding="utf-8"
    )

    print(f"Player ID map created: {result['player_count']} Sleeper players")
    print(f"Total registered IDs: {result['registry_count']}")
    print(f"Unresolved ID links: {len(unresolved)}")

def build_contract_database():
    player_db_path = ROOT / "_site" / "player_database.json"
    current_contract_path = DATA / "current_contracts.csv"

    output_path = ROOT / "_site" / "contract_database.json"
    unmatched_path = ROOT / "_site" / "unmatched_contract_records.json"

    for path in (player_db_path, current_contract_path):
        if not path.exists():
            raise RuntimeError(
                f"VertragsDB kann nicht erstellt werden. "
                f"Quelldatei fehlt: {path}"
            )

    player_db = json.loads(
        player_db_path.read_text(encoding="utf-8")
    )

    players = player_db.get("players", {})

    if not players:
        raise RuntimeError("SpielerDB enthält keine Spieler.")

    resolve_external_id = build_external_id_resolver(players)

    def parse_contract_year(value):
        try:
            year = int(float(str(value or "").strip()))
            if year < 1900 or year > 2200:
                return None
            return year
        except (TypeError, ValueError):
            return None

    candidates_by_bs = {}
    unmatched_records = []
    source_record_count = 0

    with current_contract_path.open(
        "r", encoding="utf-8-sig", newline=""
    ) as file:
        reader = csv.DictReader(file)

        required_fields = {
            "otc_id",
            "contract_start",
            "contract_end"
        }

        if not reader.fieldnames or not required_fields.issubset(
            set(reader.fieldnames)
        ):
            raise RuntimeError(
                "current_contracts.csv: "
                "Benötigte Spalten fehlen."
            )

        for row_number, row in enumerate(reader, start=2):
            source_record_count += 1
            raw_record = dict(row)

            otc_id = normalize_external_id(row.get("otc_id"))

            if not otc_id:
                unmatched_records.append({
                    "source_row": row_number,
                    "player": raw_record.get("player"),
                    "reason": "Missing OTC-ID",
                    "raw_record": raw_record
                })
                continue

            resolution = resolve_external_id("otc_id", otc_id)

            if resolution["status"] != "matched":
                unmatched_records.append({
                    "source_row": row_number,
                    "player": raw_record.get("player"),
                    "otc_id": otc_id,
                    "reason": (
                        "Ambiguous OTC-ID"
                        if resolution["status"] == "ambiguous"
                        else "No unique BS-ID mapping"
                    ),
                    "candidate_bs_ids": resolution.get(
                        "candidates", []
                    ),
                    "raw_record": raw_record
                })
                continue

            bs_id = resolution["bs_id"]

            contract_start = parse_contract_year(
                row.get("contract_start")
            )
            contract_end = parse_contract_year(
                row.get("contract_end")
            )

            if contract_start is None or contract_end is None:
                missing_fields = []

                if contract_start is None:
                    missing_fields.append("contract_start")

                if contract_end is None:
                    missing_fields.append("contract_end")

                unmatched_records.append({
                    "source_row": row_number,
                    "player": raw_record.get("player"),
                    "otc_id": otc_id,
                    "bs_id": bs_id,
                    "reason": "Incomplete contract dates",
                    "missing_fields": missing_fields,
                    "raw_record": raw_record
                })
                continue

            if contract_start > contract_end:
                unmatched_records.append({
                    "source_row": row_number,
                    "player": raw_record.get("player"),
                    "otc_id": otc_id,
                    "bs_id": bs_id,
                    "reason": "Invalid contract date range",
                    "raw_record": raw_record
                })
                continue

            candidates_by_bs.setdefault(bs_id, []).append({
                "source_row": row_number,
                "otc_id": otc_id,
                "contract_start": contract_start,
                "contract_end": contract_end,
                "raw_record": raw_record
            })

    
    contract_players = {}

    for bs_id, candidates in candidates_by_bs.items():
        # Neuester Vertragsbeginn (= year_signed) gewinnt.
        latest_start = max(
            candidate["contract_start"]
            for candidate in candidates
        )

        latest_candidates = [
            candidate
            for candidate in candidates
            if candidate["contract_start"] == latest_start
        ]

        # Bei gleichem Vertragsbeginn gewinnt das späteste Vertragsende.
        latest_end = max(
            candidate["contract_end"]
            for candidate in latest_candidates
        )

        selected_candidates = [
            candidate
            for candidate in latest_candidates
            if candidate["contract_end"] == latest_end
        ]

        # Bei identischem Beginn und Ende sind die Datensätze gleichwertig.
        selected = selected_candidates[0]

        contract_players[bs_id] = {
            "contract_start": selected["contract_start"],
            "contract_end": selected["contract_end"]
        }

        # Genau ein Quelldatensatz wird als aktueller Vertrag übernommen.
        selected_rows = {selected["source_row"]}

        for candidate in candidates:
            if candidate["source_row"] in selected_rows:
                continue

            if (
                candidate["contract_start"] == selected["contract_start"]
                and candidate["contract_end"] == selected["contract_end"]
            ):
                reason = "Duplicate active contract record; equivalent record selected"
            else:
                reason = "Older active contract record; newer record selected"

            unmatched_records.append({
                "source_row": candidate["source_row"],
                "player": candidate["raw_record"].get("player"),
                "otc_id": candidate["otc_id"],
                "bs_id": bs_id,
                "reason": reason,
                "raw_record": candidate["raw_record"]
            })

    
    matched_count = len(contract_players)
    unmatched_count = len(unmatched_records)
    if source_record_count != matched_count + unmatched_count:
        raise RuntimeError(
            "VertragsDB: Datensatzanzahl stimmt nicht. "
            "Es könnten Quelldatensätze verloren gegangen sein."
        )

    generated_at = datetime.now(timezone.utc).isoformat()

    result = {
        "version": 1,
        "generated_at": generated_at,
        "source": "NFLverse active contracts",
        "id_format": "BS_0001-BS_FFFF",
        "player_count": matched_count,
        "players": contract_players
    }

    unmatched_result = {
        "version": 1,
        "generated_at": generated_at,
        "source": "NFLverse active contracts",
        "record_count": unmatched_count,
        "records": unmatched_records
    }

    for path, data in (
        (output_path, result),
        (unmatched_path, unmatched_result)
    ):
        temporary_path = path.with_suffix(".tmp")

        temporary_path.write_text(
            json.dumps(
                data,
                ensure_ascii=False,
                indent=2
            ) + "\n",
            encoding="utf-8"
        )

        temporary_path.replace(path)

    print(
        "Contract database created: "
        f"{matched_count} players with unique BS-ID mappings"
    )
    print(
        f"Unmatched active contracts: {unmatched_count}"
    )

def build_player_draft_data():
    player_db_path = ROOT / "_site" / "player_database.json"
    performance_path = ROOT / "_site" / "performance_database.json"

    player_db = json.loads(
        player_db_path.read_text(encoding="utf-8")
    )
    performance_db = json.loads(
        performance_path.read_text(encoding="utf-8")
    )

    players = player_db.get("players", {})
    resolve_external_id = build_external_id_resolver(players)

    def to_int(value):
        value = clean(value)

        if value is None:
            return None

        try:
            return int(float(value))
        except (ValueError, TypeError):
            return None

    # Draft-Maximalpositionen je Jahr erfassen.
    draft_max_pick_by_year = {}

    # Sekundärquelle: Draft-Picks.
    secondary_by_bs_id = {}
    secondary_conflicts = set()

    for row in load_nflverse_draft_picks():
        draft_year = to_int(row.get("season"))
        draft_round = to_int(row.get("round"))
        draft_pick = to_int(row.get("pick"))

        if (
            draft_year is None
            or draft_year < 1936
            or draft_pick is None
            or draft_pick < 1
        ):
            continue

        draft_max_pick_by_year[draft_year] = max(
            draft_max_pick_by_year.get(draft_year, 0),
            draft_pick
        )

        resolution = resolve_external_id(
            "gsis_id",
            row.get("gsis_id")
        )

        if resolution["status"] != "matched":
            resolution = resolve_external_id(
                "pfr_id",
                row.get("pfr_player_id")
            )

        if resolution["status"] != "matched":
            continue

        bs_id = resolution["bs_id"]

        pick_info = {
            "draft_year": draft_year,
            "draft_round": draft_round,
            "draft_pick": draft_pick
        }

        existing = secondary_by_bs_id.get(bs_id)

        if existing and existing != pick_info:
            secondary_conflicts.add(bs_id)
        else:
            secondary_by_bs_id[bs_id] = pick_info

    for bs_id in secondary_conflicts:
        secondary_by_bs_id.pop(bs_id, None)

    # Primärquelle: players.csv.
    primary_by_bs_id = {}
    primary_conflicts = set()

    for row in load_nflverse_players():
        resolution = resolve_external_id(
            "gsis_id",
            row.get("gsis_id")
        )

        if resolution["status"] != "matched":
            continue

        bs_id = resolution["bs_id"]

        draft_year = to_int(row.get("draft_year"))

        if draft_year is None or draft_year < 1936:
            continue

        draft_info = {
            "draft_year": draft_year,
            "draft_round": to_int(row.get("draft_round")),
            "draft_pick": to_int(row.get("draft_ovr"))
        }

        existing = primary_by_bs_id.get(bs_id)

        if existing and existing != draft_info:
            primary_conflicts.add(bs_id)
        else:
            primary_by_bs_id[bs_id] = draft_info

    for bs_id in primary_conflicts:
        primary_by_bs_id.pop(bs_id, None)

    # Erste nachweisbare Snap-Saison je Spieler ermitteln.
    first_snap_year_by_bs_id = {}
    invalid_snap_year_by_bs_id = {}

    for bs_id, player_data in performance_db.get(
        "players", {}
    ).items():

        for season, season_data in player_data.get(
            "seasons", {}
        ).items():

            try:
                season_year = int(season)
            except (ValueError, TypeError):
                continue

            for row in season_data.get("snap_counts", []):
                if clean(row.get("game_type")).upper() != "REG":
                    continue

                snap_values = [
                    row.get("offense_snaps"),
                    row.get("defense_snaps"),
                    row.get("st_snaps")
                ]

                valid_values = []
                invalid_data = False

                for raw_value in snap_values:
                    value = clean(raw_value)

                    if value is None:
                        continue

                    try:
                        number = float(value)

                        if number < 0:
                            invalid_data = True
                        else:
                            valid_values.append(number)

                    except (ValueError, TypeError):
                        invalid_data = True

                if invalid_data:
                    invalid_snap_year_by_bs_id[bs_id] = min(
                        season_year,
                        invalid_snap_year_by_bs_id.get(
                            bs_id, season_year
                        )
                    )

                if any(value > 0 for value in valid_values):
                    first_snap_year_by_bs_id[bs_id] = min(
                        season_year,
                        first_snap_year_by_bs_id.get(
                            bs_id, season_year
                        )
                    )

    # Draftdaten für jeden Spieler der SpielerDB festlegen.
    for bs_id, player in players.items():
        draft_year = None
        draft_round = None
        draft_pick = None

        primary = primary_by_bs_id.get(bs_id)
        secondary = secondary_by_bs_id.get(bs_id)

        # 1. Primärquelle hat Vorrang.
        if primary:
            draft_year = primary["draft_year"]
            draft_round = primary["draft_round"]
            draft_pick = primary["draft_pick"]

            # Sekundärquelle nur bei identischem Draftjahr verwenden.
            if secondary and secondary["draft_year"] == draft_year:
                if draft_round is None:
                    draft_round = secondary["draft_round"]

                if draft_pick is None:
                    draft_pick = secondary["draft_pick"]

        # 2. Sekundärquelle nur, wenn Primärquelle kein Draftjahr liefert.
        elif secondary:
            draft_year = secondary["draft_year"]
            draft_round = secondary["draft_round"]
            draft_pick = secondary["draft_pick"]

        # 3. Draftjahr nur bei fehlendem echten Draftjahr ableiten.
        inferred_draft_year = False

        if draft_year is None:
            invalid_year = invalid_snap_year_by_bs_id.get(bs_id)
            first_year = first_snap_year_by_bs_id.get(bs_id)

            if invalid_year is not None:
                draft_year = invalid_year
                inferred_draft_year = True

            elif first_year is not None:
                draft_year = first_year
                inferred_draft_year = True

        # 4. Fehlende Draftposition kennzeichnen.
        if draft_pick is None:
            if inferred_draft_year:
                draft_pick = 499

            elif draft_year is not None:
                draft_pick = 399

        draft_max_pick = None

        if draft_year is not None:
            draft_max_pick = draft_max_pick_by_year.get(
                draft_year
            )

        player["draft_year"] = draft_year
        player["draft_round"] = draft_round
        player["draft_pick"] = draft_pick
        player["draft_max_pick"] = draft_max_pick

        # Aktuelles Vergleichsalter berechnen
        birth_date_raw = clean(player.get("birth_date"))
        current_age = None

        if birth_date_raw:
            try:
                birth_date = datetime.strptime(
                    birth_date_raw[:10], "%Y-%m-%d"
                ).date()

                today = datetime.now(LOCAL_TIMEZONE).date()

                current_age = (
                    today.year
                    - birth_date.year
                    - (
                        (today.month, today.day)
                        < (birth_date.month, birth_date.day)
                    )
                )
            except (ValueError, TypeError):
                current_age = None

        # Ersatzalter nur ohne gültiges Geburtsdatum
        if current_age is None and draft_year is not None:
            current_age = CURRENT_YEAR - draft_year + 22

        player["current_age"] = current_age

    # SpielerDB sicher und vollständig speichern.
    output = json.dumps(
        player_db,
        indent=2,
        ensure_ascii=False
    ) + "\n"

    temp_path = player_db_path.with_suffix(".tmp")
    temp_path.write_text(output, encoding="utf-8")
    temp_path.replace(player_db_path)

    print(
        f"Draftdaten in SpielerDB aktualisiert: "
        f"{len(players)} Spieler"
    )

def build_history_database():
    player_db_path = ROOT / "_site" / "player_database.json"
    performance_path = ROOT / "_site" / "performance_database.json"
    output_path = ROOT / "_site" / "history_database.json"
    archive_path = ROOT / "data" / "history_archive.json"

    # Vor der Archivierung alle Pflichtdaten abgeschlossener
    # Saisons auf Vollständigkeit und Lesbarkeit prüfen.
    seasons_to_archive = [
        season
        for season in SEASONS_TO_PROCESS
        if season <= LAST_COMPLETED_SEASON
    ]

    required_sources = (
        (
            "Regular-Season-Statistiken",
            "stats_player_reg_{}.csv",
            "player_id"
        ),
        (
            "Weekly-Statistiken",
            "stats_player_week_{}.csv.gz",
            "player_id"
        ),
        (
            "Snap Counts",
            "snap_counts_{}.csv",
            "pfr_player_id"
        )
    )

    missing_sources = []

    for season in seasons_to_archive:
        for source_name, filename, id_column in required_sources:
            source_path = DATA / filename.format(season)

            try:
                if not source_path.exists() or source_path.stat().st_size == 0:
                    raise RuntimeError("Datei fehlt oder ist leer")

                if source_path.suffix == ".gz":
                    source_file = gzip.open(
                        source_path,
                        "rt",
                        encoding="utf-8-sig",
                        newline=""
                    )
                else:
                    source_file = source_path.open(
                        "r",
                        encoding="utf-8-sig",
                        newline=""
                    )

                with source_file as file:
                    reader = csv.DictReader(file)

                    if not reader.fieldnames or id_column not in reader.fieldnames:
                        raise RuntimeError("Erwartete Spalte fehlt")

                    has_player_data = any(
                        clean(row.get(id_column))
                        for row in reader
                    )

                    if not has_player_data:
                        raise RuntimeError("Keine Spieler-Datensätze vorhanden")

            except Exception as exc:
                missing_sources.append(
                    f"{season}: {source_name} ({exc})"
                )

    if missing_sources:
        raise RuntimeError(
            "HistoryDB: Archivierung abgebrochen. "
            "Pflichtdaten sind unvollständig: "
            + ", ".join(missing_sources)
        )

    # Dauerhaftes historisches Archiv laden
    if not archive_path.exists():
        raise RuntimeError(
            "HistoryDB: Das dauerhafte Archiv wurde nicht gefunden."
        )

    existing_history_db = json.loads(
        archive_path.read_text(encoding="utf-8")
    )

    if not isinstance(existing_history_db, dict):
        raise RuntimeError(
            "HistoryDB: Ungültige Archivstruktur."
        )

    if not isinstance(existing_history_db.get("meta"), dict):
        raise RuntimeError(
            "HistoryDB: Archiv-Metadaten fehlen."
        )

    existing_history_players = existing_history_db.get(
        "players", {}
    )

    if not isinstance(existing_history_players, dict):
        raise RuntimeError(
            "HistoryDB: Ungültige Datenstruktur in players."
        )

    # Alte Draftfelder aus allen vorhandenen HistoryDB-Einträgen entfernen.
    for existing_bs_id, existing_player in existing_history_players.items():
        if not isinstance(existing_player, dict):
            raise RuntimeError(
                f"HistoryDB: Ungültiger Spielerdatensatz für {existing_bs_id}."
            )

        existing_seasons = existing_player.get("seasons", {})

        if not isinstance(existing_seasons, dict):
            raise RuntimeError(
                f"HistoryDB: Ungültige Saisondaten für {existing_bs_id}."
            )

        for existing_season, existing_record in existing_seasons.items():
            if not isinstance(existing_record, dict):
                raise RuntimeError(
                    f"HistoryDB: Ungültiger Saisondatensatz "
                    f"für {existing_bs_id}, {existing_season}."
                )

            for field in (
                "draft_year",
                "draft_round",
                "draft_pick",
                "draft_max_pick"
            ):
                existing_record.pop(field, None)

    # Saison 2012 vollständig aus dem historischen Archiv entfernen.
    for existing_player in existing_history_players.values():
        existing_player.get("seasons", {}).pop("2012", None)

    player_db = json.loads(
        player_db_path.read_text(encoding="utf-8")
    )

    performance_db = json.loads(
        performance_path.read_text(encoding="utf-8")
    )

    players = player_db.get("players", {})
    resolve_external_id = build_external_id_resolver(players)

    # Historische Stammdaten über die zentrale SpielerDB zuordnen
    player_info_by_bs_id = {}

    for bs_id, player in players.items():
        if not isinstance(player, dict):
            continue

        player_info_by_bs_id[bs_id] = {
            "position": clean(player.get("position")),
            "birth_date": clean(player.get("birth_date")),
            "height_inches": clean(player.get("height_inches")),
            "weight_lbs": clean(player.get("weight_lbs"))
        }
    
    # Regular-Season-Spiele je Team und Woche erfassen
    team_week_games = defaultdict(set)

    games_path = DATA / "games.csv"

    with games_path.open(
        "r", encoding="utf-8-sig", newline=""
    ) as file:
        reader = csv.DictReader(file)

        required = {
            "season", "week", "game_type", "game_id",
            "home_team", "away_team"
        }

        if not required.issubset(reader.fieldnames or []):
            raise RuntimeError(
                "HistoryDB: Benötigte Spalten in games.csv fehlen."
            )

        for row in reader:
            if clean(row.get("game_type")) != "REG":
                continue

            season = int(row["season"])
            week = clean(row.get("week"))
            game_id = clean(row.get("game_id"))

            if not week or not game_id:
                continue

            for team_field in ("home_team", "away_team"):
                team = clean(row.get(team_field))

                if team:
                    team_week_games[
                        (season, team, week)
                    ].add(game_id)

    # Anzahl der Regular-Season-Spiele je Team und Saison
    team_regular_games = defaultdict(set)

    for (season, team, week), game_ids in team_week_games.items():
        team_regular_games[(season, team)].update(game_ids)

    
    # Historische Verfügbarkeit anhand der Roster-Daten erfassen
    availability_games = defaultdict(dict)

    for season in SEASONS_TO_PROCESS:
        if season < 2019:
            continue

        roster_path = DATA / f"roster_weekly_{season}.csv"

        if not roster_path.exists():
            raise RuntimeError(
                f"HistoryDB: Roster-Datei {roster_path.name} fehlt."
            )

        with roster_path.open(
            "r", encoding="utf-8-sig", newline=""
        ) as file:
            reader = csv.DictReader(file)

            required = {
                "gsis_id", "team", "week", "status"
            }

            if not required.issubset(reader.fieldnames or []):
                raise RuntimeError(
                    f"HistoryDB: Spalten in {roster_path.name} fehlen."
                )

            for row in reader:
                if clean(row.get("status")) != "ACT":
                    continue

                gsis_id = clean(row.get("gsis_id"))
                team = clean(row.get("team"))
                week = clean(row.get("week"))

                if not gsis_id or not team or not week:
                    continue

                resolution = resolve_external_id(
                    "gsis_id", gsis_id
                )

                if resolution["status"] != "matched":
                    continue

                bs_id = resolution["bs_id"]

                for game_id in team_week_games.get(
                    (season, team, week), set()
                ):
                    availability_games[(bs_id, season)][game_id] = team
    # Fantasy-Punkte und Spiele je Spieler und Saison aggregieren
    fantasy_points_by_season = {}

    for bs_id, player_data in performance_db.get(
        "players", {}
    ).items():

        for season, season_data in player_data.get(
            "seasons", {}
        ).items():

            regular_rows = season_data.get(
                "regular_season", []
            )

            if not regular_rows:
                continue

            # Die Regular-Season-Daten enthalten eine Saisonzeile.
            row = regular_rows[0]

            raw_points = clean(
                row.get("fantasy_points_ppr")
            )
            raw_games = clean(row.get("games"))

            # Fehlende Werte bleiben fehlend und werden nicht zu 0.
            if not raw_points or not raw_games:
                continue

            try:
                total_points = float(raw_points)
                games_played = int(float(raw_games))
            except (ValueError, TypeError):
                continue

            if games_played <= 0:
                continue

            fantasy_points_by_season[
                (bs_id, int(season))
            ] = {
                "total_points": total_points,
                "games_played": games_played,
                "ppg": total_points / games_played
            }

       # Offensive Statistiken je Spieler und Saison aggregieren
    weekly_stats_by_season = {}

    weekly_fields = (
        "targets",
        "receptions",
        "carries",
        "receiving_yards",
        "rushing_yards",
        "receiving_tds",
        "rushing_tds"
    )

    for bs_id, player_data in performance_db.get(
        "players", {}
    ).items():

        for season, season_data in player_data.get(
            "seasons", {}
        ).items():

            weekly_rows = season_data.get("weekly", [])
            totals = {
                field: 0.0 for field in weekly_fields
            }
            counts = {
                field: 0 for field in weekly_fields
            }

            for row in weekly_rows:
                if clean(row.get("season_type")).upper() != "REG":
                    continue

                for field in weekly_fields:
                    raw_value = clean(row.get(field))

                    if raw_value == "":
                        continue

                    try:
                        value = float(raw_value)
                    except (ValueError, TypeError):
                        continue

                    if value != value or abs(value) == float("inf"):
                        continue

                    totals[field] += value
                    counts[field] += 1

            weekly_stats_by_season[
                (bs_id, int(season))
            ] = {
                field: (
                    totals[field]
                    if counts[field] > 0
                    else None
                )
                for field in weekly_fields
            } 


    # Snap-Datensätze je Spieler und Saison sammeln
    snap_counts_by_season = {}

    for bs_id, player_data in performance_db.get(
        "players", {}
    ).items():

        for season, season_data in player_data.get(
            "seasons", {}
        ).items():

            snap_rows = season_data.get(
                "snap_counts", []
            )

            if not snap_rows:
                continue

            snap_counts_by_season[
                (bs_id, int(season))
            ] = snap_rows

    # Team-Offense-Snaps je Spiel rekonstruieren
    team_offensive_snaps_by_game = {}

    team_snap_candidates = {}

    for (bs_id, season), snap_rows in snap_counts_by_season.items():
        for row in snap_rows:
            if clean(row.get("game_type")).upper() != "REG":
                continue

            game_id = clean(row.get("game_id"))
            team = clean(row.get("team"))

            try:
                offense_snaps = float(
                    row.get("offense_snaps") or 0
                )
                offense_pct = float(
                    row.get("offense_pct") or 0
                )
            except (ValueError, TypeError):
                continue

            if 0 < offense_pct <= 1:
                offense_pct *= 100

            if (
                not game_id
                or not team
                or offense_snaps <= 0
                or offense_pct <= 0
            ):
                continue

            key = (season, game_id, team)
            existing = team_snap_candidates.get(key)

            if (
                existing is None
                or offense_pct > existing["offense_pct"]
            ):
                team_snap_candidates[key] = {
                    "offense_snaps": offense_snaps,
                    "offense_pct": offense_pct
                }

    # Team-Offense-Snaps je Spiel speichern
    for key, candidate in team_snap_candidates.items():
        team_snaps = round(
            candidate["offense_snaps"]
            / (candidate["offense_pct"] / 100)
        )

        if team_snaps > 0:
            team_offensive_snaps_by_game[key] = team_snaps

    # Spieler-Offense-Snaps je Spiel erfassen
    player_offensive_snaps_by_game = {}

    for (bs_id, season), snap_rows in snap_counts_by_season.items():
        for row in snap_rows:
            if clean(row.get("game_type")).upper() != "REG":
                continue

            game_id = clean(row.get("game_id"))
            team = clean(row.get("team"))
            raw_snaps = clean(row.get("offense_snaps"))

            if not game_id or not team or raw_snaps == "":
                continue

            try:
                player_snaps = float(raw_snaps)
            except (ValueError, TypeError):
                continue

            if player_snaps < 0:
                continue

            key = (bs_id, season, game_id)

            player_offensive_snaps_by_game[key] = {
                "snaps": player_snaps,
                "team": team
            }

    # Snapanteil je Spieler und Saison berechnen
    snap_share_by_season = {}

    for (bs_id, season), active_games in availability_games.items():
        total_player_snaps = 0
        total_team_snaps = 0

        for game_id, roster_team in active_games.items():
            player_game = player_offensive_snaps_by_game.get(
                (bs_id, season, game_id)
            )

            # Fehlende Spielersnapdaten: Spiel überspringen
            if player_game is None:
                continue

            # Abweichende Teamzuordnung: Spiel überspringen
            if player_game["team"] != roster_team:
                continue

            team_snaps = team_offensive_snaps_by_game.get(
                (season, game_id, roster_team)
            )

            # Fehlende Team-Snapdaten: Spiel überspringen
            if team_snaps is None or team_snaps <= 0:
                continue

            total_player_snaps += player_game["snaps"]
            total_team_snaps += team_snaps

        # Alle eindeutig zuordenbaren Spiele verwenden
        if total_team_snaps > 0:
            snap_share_by_season[(bs_id, season)] = (
                total_player_snaps / total_team_snaps * 100
            )

    # Verfügbarkeit je Spieler und Saison berechnen
    availability_by_season = {}

    for (bs_id, season), active_games in availability_games.items():
        active_game_count = len(active_games)

        team_game_counts = [
            len(team_regular_games[(season, team)])
            for team in set(active_games.values())
        ]

        if not team_game_counts:
            continue

        total_team_games = max(team_game_counts)

        if total_team_games > 0:
            availability_by_season[(bs_id, season)] = (
                active_game_count / total_team_games * 100
            )

    # Vollständige Spieler-Saison-Datensätze zusammenführen
    history_players = {}

    all_player_seasons = (
        set(fantasy_points_by_season)
        | set(snap_share_by_season)
        | set(availability_by_season)
        | set(weekly_stats_by_season)
    )

    # Sicherheitsprüfung: Nur gültige BS_IDs aus der SpielerDB
    # dürfen in die historische Datenbank gelangen.
    for bs_id, season in sorted(all_player_seasons):
        if (
            not isinstance(bs_id, str)
            or len(bs_id) != 7
            or not bs_id.startswith("BS_")
            or any(char not in "0123456789ABCDEF" for char in bs_id[3:])
            or bs_id not in players
        ):
            raise RuntimeError(
                f"HistoryDB: Ungültige oder unbekannte BS_ID "
                f"{bs_id!r} in Saison {season}. "
                "Archivierung abgebrochen."
            )

    for bs_id, season in sorted(all_player_seasons):
        player_info = player_info_by_bs_id.get(bs_id, {})

        # Geburtsdatum und Alter am 1. Januar berechnen
        birth_date = None
        birth_date_raw = player_info.get("birth_date")

        if birth_date_raw:
            try:
                birth_date = datetime.strptime(
                    birth_date_raw[:10], "%Y-%m-%d"
                ).date()
            except (ValueError, TypeError):
                pass

        age = None

        if birth_date:
            age = season - birth_date.year

            if (birth_date.month, birth_date.day) > (1, 1):
                age -= 1

        # Karrierejahr ausschließlich anhand des Draftjahres
        # aus der zentralen SpielerDB berechnen.
        player_draft_year = players.get(
            bs_id, {}
        ).get("draft_year")

        career_year = None

        if player_draft_year is not None and season >= player_draft_year:
            career_year = season - player_draft_year + 1

        fantasy_data = fantasy_points_by_season.get(
            (bs_id, season), {}
        )

        weekly_data = weekly_stats_by_season.get(
            (bs_id, season), {}
            )

        history_record = {
            "bs_id": bs_id,
            "season": season,
            "age": age,
            "career_year": career_year,
            "total_points": fantasy_data.get("total_points"),
            "games_played": fantasy_data.get("games_played"),
            "ppg": fantasy_data.get("ppg"),
            "targets": weekly_data.get("targets"),
            "receptions": weekly_data.get("receptions"),
            "carries": weekly_data.get("carries"),
            "receiving_yards": weekly_data.get("receiving_yards"),
            "rushing_yards": weekly_data.get("rushing_yards"),
            "receiving_tds": weekly_data.get("receiving_tds"),
            "rushing_tds": weekly_data.get("rushing_tds"),
            "snap_share": snap_share_by_season.get(
                (bs_id, season)
            ),
            "availability": availability_by_season.get(
                (bs_id, season)
            )
        }

        history_player = history_players.setdefault(
            bs_id, {"seasons": {}}
        )

        history_player["birth_date"] = player_info.get("birth_date")
        history_player["height_inches"] = player_info.get("height_inches")
        history_player["weight_lbs"] = player_info.get("weight_lbs")
        player_data = players.get(bs_id, {})
        history_player["draft_year"] = player_data.get("draft_year")
        history_player["draft_pick"] = player_data.get("draft_pick")
        history_player["position"] = player_info.get("position")
        history_player["seasons"][str(season)] = history_record

    # App-Ausgabe aus dem bestehenden Archiv aufbauen.
    app_history_db = json.loads(
        json.dumps(existing_history_db)
    )
    app_history_players = app_history_db["players"]

    # Neue Spielerdaten auf Archiv und App-Ausgabe verteilen.
    for bs_id, player_data in history_players.items():

        archive_player = existing_history_players.setdefault(
            bs_id, {"seasons": {}}
        )

        app_player = app_history_players.setdefault(
            bs_id, {"seasons": {}}
        )

        for target_player in (archive_player, app_player):
            for field in (
                "position",
                "birth_date",
                "height_inches",
                "weight_lbs",
                "draft_year",
                "draft_pick"
            ):
                if field in player_data:
                    target_player[field] = player_data[field]

        archive_seasons = archive_player.setdefault(
            "seasons", {}
        )
        app_seasons = app_player.setdefault(
            "seasons", {}
        )

        for season, record in player_data["seasons"].items():
            app_seasons[season] = record

            if int(season) <= LAST_COMPLETED_SEASON:
                archive_seasons[season] = record

    # Erfolgreich verarbeitete abgeschlossene Saisons markieren.
    archived_seasons = set(
        int(season)
        for season in existing_history_db["meta"].get(
            "archived_seasons", []
        )
    )
    archived_seasons.discard(2012)

    archived_seasons.update(
        season
        for season in SEASONS_TO_PROCESS
        if season <= LAST_COMPLETED_SEASON
    )

    existing_history_db["meta"]["archived_seasons"] = sorted(
        archived_seasons
    )

    app_history_db["meta"]["archived_seasons"] = sorted(
        archived_seasons
    )
    existing_history_db["players"] = existing_history_players

    # Dauerhaftes Archiv atomar speichern.
    archive_temp_path = archive_path.with_suffix(".tmp")
    archive_temp_path.write_text(
        json.dumps(
            existing_history_db,
            ensure_ascii=False,
            indent=2
        ) + "\n",
        encoding="utf-8"
    )
    archive_temp_path.replace(archive_path)

    # Vollständige HistoryDB für die App speichern.
    app_history_db["players"] = app_history_players

    output_path.write_text(
        json.dumps(
            app_history_db,
            ensure_ascii=False,
            indent=2
        ) + "\n",
        encoding="utf-8"
    )

    for season in seasons_to_archive:
        print(
            f"HistoryDB: Saison {season} erfolgreich archiviert."
        )

    print(
        f"HistoryDB gespeichert: "
        f"{len(app_history_players)} Spieler"
    )
    print(
        f"Archivierte Saisons: "
        f"{sorted(archived_seasons)}"
    )

def build_qb_availability_database():
    player_db_path = ROOT / "_site" / "player_database.json"
    output_path = ROOT / "_site" / "qb_availability_database.json"
    unmatched_path = ROOT / "_site" / "unmatched_qb_availability_records.json"

    player_db = json.loads(
        player_db_path.read_text(encoding="utf-8")
    )

    players = player_db.get("players", {})
    resolve_external_id = build_external_id_resolver(players)

    roster_path = DATA / f"roster_weekly_{CURRENT_YEAR}.csv"
    injury_path = DATA / f"injuries_{CURRENT_YEAR}.csv"

    if not roster_path.exists():
        raise RuntimeError("Aktuelle Roster-Datei fehlt.")

    if not injury_path.exists():
        raise RuntimeError("Aktueller Injury Report fehlt.")

    qb_records = {}
    unmatched_records = []

    def get_record(gsis_id, team, week):
        resolution = resolve_external_id("gsis_id", gsis_id)

        if resolution["status"] != "matched":
            unmatched_records.append({
                "gsis_id": gsis_id,
                "team": team,
                "week": week,
                "reason": resolution["status"]
            })
            return None

        bs_id = resolution["bs_id"]
        key = f"{bs_id}|{team}|{week}"

        return qb_records.setdefault(
            key,
            {
                "bs_id": bs_id,
                "name": players[bs_id].get("name"),
                "team": team,
                "week": week,
                "roster": [],
                "injury_reports": []
            }
        )

    with roster_path.open(
        "r", encoding="utf-8-sig", newline=""
    ) as file:
        reader = csv.DictReader(file)

        required = {
            "gsis_id", "team", "week", "position",
            "status", "status_description_abbr"
        }

        if not reader.fieldnames or not required.issubset(reader.fieldnames):
            raise RuntimeError("Roster-Datei: Benötigte Spalten fehlen.")

        for row in reader:
            if clean(row.get("position")) != "QB":
                continue

            record = get_record(
                clean(row.get("gsis_id")),
                clean(row.get("team")),
                clean(row.get("week"))
            )

            if record:
                record["roster"].append({
                    "status": clean(row.get("status")),
                    "status_description_abbr": clean(
                        row.get("status_description_abbr")
                    )
                })

    with injury_path.open(
        "r", encoding="utf-8-sig", newline=""
    ) as file:
        reader = csv.DictReader(file)

        required = {
            "gsis_id", "team", "week", "position",
            "report_status", "practice_status"
        }

        if not reader.fieldnames or not required.issubset(reader.fieldnames):
            raise RuntimeError(
                f"Injury-Datei: Spalten fehlen. Vorhanden: {reader.fieldnames}"
            )
            
        for row in reader:
            if clean(row.get("position")) != "QB":
                continue

            record = get_record(
                clean(row.get("gsis_id")),
                clean(row.get("team")),
                clean(row.get("week"))
            )

            if record:
                record["injury_reports"].append({
                    "report_status": clean(row.get("report_status")),
                    "practice_status": clean(row.get("practice_status")),
                    "date_modified": clean(row.get("date_modified"))
                })

    result = {
        "version": 1,
        "season": CURRENT_YEAR,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": "nflverse rosters and injury reports",
        "player_count": len({
            record["bs_id"] for record in qb_records.values()
        }),
        "record_count": len(qb_records),
        "players": list(qb_records.values())
    }

    unmatched_result = {
        "version": 1,
        "record_count": len(unmatched_records),
        "records": unmatched_records
    }

    for path, data in (
        (output_path, result),
        (unmatched_path, unmatched_result)
    ):
        temporary_path = path.with_suffix(".tmp")
        temporary_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8"
        )
        temporary_path.replace(path)

    print(
        f"QB-Verfügbarkeitsdatenbank erstellt: "
        f"{result['player_count']} Spieler, "
        f"{result['record_count']} Spieler-Wochen"
    )

def build_nfl_week_lookup():
    games_path = DATA / "games.csv"

    if not games_path.exists():
        raise RuntimeError("games.csv fehlt.")

    week_end_dates = defaultdict(dict)

    with games_path.open(
        "r", encoding="utf-8-sig", newline=""
    ) as file:
        reader = csv.DictReader(file)

        required = {"season", "game_type", "week", "gameday"}

        if not reader.fieldnames or not required.issubset(reader.fieldnames):
            raise RuntimeError("games.csv: Benötigte Spalten fehlen.")

        for row in reader:
            if clean(row.get("game_type")) != "REG":
                continue

            season = clean(row.get("season"))
            week = clean(row.get("week"))
            gameday = clean(row.get("gameday"))

            if not season or not week or not gameday:
                continue

            game_date = datetime.strptime(
                gameday[:10], "%Y-%m-%d"
            ).date()

            season = int(season)
            week = int(week)

            current = week_end_dates[season].get(week)

            if current is None or game_date > current:
                week_end_dates[season][week] = game_date

    lookup = {}

    for season, weeks in week_end_dates.items():
        lookup[season] = sorted(
            weeks.items(),
            key=lambda item: item[0]
        )

    if not lookup:
        raise RuntimeError("Keine NFL-Regular-Season-Wochen gefunden.")

    return lookup


def get_nfl_week_for_date(week_lookup, season, date_value):
    if not date_value:
        return None

    try:
        snapshot_date = datetime.strptime(
            str(date_value)[:10], "%Y-%m-%d"
        ).date()
    except ValueError:
        return None

    weeks = week_lookup.get(int(season), [])

    for week, week_end_date in weeks:
        if snapshot_date <= week_end_date:
            return week

    return None

def build_depth_chart_database():
    import pyarrow.parquet as pq

    player_db_path = ROOT / "_site" / "player_database.json"
    output_path = ROOT / "_site" / "depth_chart_database.json"
    unmatched_path = ROOT / "_site" / "unmatched_depth_chart_records.json"

    player_db = json.loads(
        player_db_path.read_text(encoding="utf-8")
    )

    players = player_db.get("players", {})

    if not players:
        raise RuntimeError("SpielerDB enthält keine Spieler.")

    # Ausschließlich den zentralen BS-ID-Resolver verwenden.
    resolve_external_id = build_external_id_resolver(players)
    
    # NFL-Wochen für die zeitliche Zuordnung der Daily Depth Charts.
    week_lookup = build_nfl_week_lookup()

    required_fields = {
        "dt", "team", "player_name", "gsis_id",
        "pos_grp_id", "pos_grp", "pos_id",
        "pos_name", "pos_abb", "pos_slot", "pos_rank"
    }

    depth_position_map = {
        "QB": "QB",
        "RB": "RB",
        "FB": "RB",
        "WR": "WR",
        "TE": "TE",
        "K": "K",
        "PK": "K",

        "LDE": "DL",
        "RDE": "DL",
        "LDT": "DL",
        "RDT": "DL",
        "NT": "DL",

        "LILB": "LB",
        "RILB": "LB",
        "MLB": "LB",
        "SLB": "LB",
        "WLB": "LB",

        "LCB": "DB",
        "RCB": "DB",
        "FS": "DB",
        "SS": "DB",
        "NB": "DB",
    }

    depth_players = {}
    unmatched_summary = defaultdict(int)
    unmatched_examples = []
    source_record_count = 0
    matched_record_count = 0

    for year in range(2025, CURRENT_YEAR + 1):
        source_path = DATA / f"depth_charts_{year}.parquet"

        if not source_path.exists():
            raise RuntimeError(
                f"Depth Chart Quelldatei fehlt: {source_path.name}"
            )

        table = pq.read_table(source_path)

        missing_fields = required_fields - set(table.column_names)

        if missing_fields:
            raise RuntimeError(
                f"{source_path.name}: Spalten fehlen: "
                f"{sorted(missing_fields)}"
            )

        rows = table.to_pylist()

        if not rows:
            raise RuntimeError(
                f"Depth Chart Quelldatei ist leer: {source_path.name}"
            )

        for row in rows:
            source_record_count += 1

            gsis_id = normalize_external_id(row.get("gsis_id"))

            resolution = (
                resolve_external_id("gsis_id", gsis_id)
                if gsis_id
                else {"status": "missing", "bs_id": None}
            )

            if resolution["status"] != "matched":
                status = resolution["status"]
                unmatched_summary[status] += 1

                if len(unmatched_examples) < 100:
                    unmatched_examples.append({
                        "season": year,
                        "gsis_id": gsis_id,
                        "player_name": clean(row.get("player_name")),
                        "team": clean(row.get("team")),
                        "reason": status
                    })

                continue

            bs_id = resolution["bs_id"]

            
            fantasy_position = depth_position_map.get(
                clean(row.get("pos_abb"))
            )

            if not fantasy_position:
                continue
            player = depth_players.setdefault(
                bs_id,
                {
                    "bs_id": bs_id,
                    "name": players[bs_id].get("name"),
                    "gsis_id": gsis_id,
                    "snapshots": []
                }
            )

            player["snapshots"].append({
                "season": year,
                "week": get_nfl_week_for_date(
                    week_lookup, year, row.get("dt")
                ),
                "dt": clean(row.get("dt")),
                "team": clean(row.get("team")),
                "pos_grp_id": clean(row.get("pos_grp_id")),
                "pos_grp": clean(row.get("pos_grp")),
                "pos_id": clean(row.get("pos_id")),
                "pos_name": clean(row.get("pos_name")),
                "pos_abb": clean(row.get("pos_abb")),
                "pos_slot": row.get("pos_slot"),
                "pos_rank": row.get("pos_rank"),
                "fantasy_position": fantasy_position,
            })

            matched_record_count += 1

    if not depth_players:
        raise RuntimeError(
            "Depth Chart Datenbank: Kein einziger Spieler "
            "konnte eindeutig einer BS-ID zugeordnet werden."
        )

    generated_at = datetime.now(timezone.utc).isoformat()

    result = {
        "version": 1,
        "generated_at": generated_at,
        "source": "nflverse daily depth charts",
        "id_format": "BS_0001-BS_FFFF",
        "source_years": list(range(2025, CURRENT_YEAR + 1)),
        "source_record_count": source_record_count,
        "matched_record_count": matched_record_count,
        "unmatched_record_count": (
            source_record_count - matched_record_count
        ),
        "player_count": len(depth_players),
        "players": depth_players
    }

    unmatched_result = {
        "version": 1,
        "generated_at": generated_at,
        "record_count": source_record_count - matched_record_count,
        "summary": dict(unmatched_summary),
        "examples": unmatched_examples
    }

    # Beide Dateien zunächst vollständig temporär schreiben.
    for path, data in (
        (output_path, result),
        (unmatched_path, unmatched_result)
    ):
        temporary_path = path.with_suffix(".tmp")

        temporary_path.write_text(
            json.dumps(
                data,
                ensure_ascii=False,
                separators=(",", ":")
            ) + "\n",
            encoding="utf-8"
        )

    # Erst nach erfolgreicher Erstellung die bisherigen Dateien ersetzen.
    output_path.with_suffix(".tmp").replace(output_path)
    unmatched_path.with_suffix(".tmp").replace(unmatched_path)

    print(
        f"Depth Chart Datenbank erstellt: "
        f"{len(depth_players)} Spieler, "
        f"{matched_record_count} zugeordnete Einträge"
    )

    print(
        f"Nicht zugeordnete Depth Chart Einträge: "
        f"{source_record_count - matched_record_count}"
    )

def build_performance_database():
    player_db_path = ROOT / "_site" / "player_database.json"
    player_db = json.loads(player_db_path.read_text(encoding="utf-8"))
    
    
    # Zentralen externen ID-Resolver verwenden.
    resolve_external_id = build_external_id_resolver(
        player_db["players"]
    )

    # Quellenspezifische Resolver für Performance-Datensätze.
    gsis_to_bs = lambda external_id: resolve_external_id(
        "gsis_id", external_id
    )

    pfr_to_bs = lambda external_id: resolve_external_id(
        "pfr_id", external_id
    )
    performance_players = {}

    unmatched_records = []
    
    def add_rows(path, source_name, id_field, id_index, year):
        if not path.exists():
            print(f"Performance source missing: {path.name}")
            return 0

        count = 0

        if path.suffix == ".gz":
            source_file = gzip.open(
                path, "rt", encoding="utf-8-sig", newline=""
            )
        else:
            source_file = path.open(
                "r", encoding="utf-8-sig", newline=""
            )

        with source_file as file:
            for row in csv.DictReader(file):
                external_id = clean(row.get(id_field))
                resolution = (
                    id_index(external_id)
                    if external_id
                    else {"status": "missing", "bs_id": None}
                )
                bs_id = (
                    resolution["bs_id"]
                    if resolution["status"] == "matched"
                    else None
                )
                
                if not bs_id:
                    unmatched_records.append({
                        "source": source_name,
                        "season": str(year),
                        "id_field": id_field,
                        "external_id": external_id,
                        "reason": (
                            "Missing external ID"
                            if resolution["status"] == "missing"
                            else (
                                "Ambiguous external ID mapping"
                                if resolution["status"] == "ambiguous"
                                else "No BS-ID mapping found"
                            )
                        ),
                        "candidate_bs_ids": resolution.get("candidates", []),
                        "raw_record": dict(row)
                    })
                    continue


                player = performance_players.setdefault(
                    bs_id,
                    {
                        "bs_id": bs_id,
                        "gsis_id": player_db["players"][bs_id].get("gsis_id"),
                        "pfr_id": player_db["players"][bs_id].get("pfr_id"),
                        "seasons": {}
                    }
                )

                season = str(year)
                season_data = player["seasons"].setdefault(
                    season,
                    {
                        "regular_season": [],
                        "weekly": [],
                        "snap_counts": []
                    }
                )

                raw_record = dict(row)
                raw_record["bs_id"] = bs_id
                season_data[source_name].append(raw_record)
                count += 1

        return count

    def add_team_weekly_rows(path, year):
        if not path.exists():
            print(f"Team weekly source missing: {path.name}")
            return []

        team_rows = []

        with path.open("r", encoding="utf-8-sig", newline="") as file:
            for row in csv.DictReader(file):
                team_rows.append({
                    "season": row.get("season"),
                    "week": row.get("week"),
                    "season_type": row.get("season_type"),
                    "game_id": row.get("game_id"),
                    "team": row.get("team"),
                    "attempts": row.get("attempts"),
                    "sacks_suffered": row.get("sacks_suffered"),
                    "carries": row.get("carries")
                })

        print(
            f"Team weekly records loaded for {year}: "
            f"{len(team_rows)}"
        )

        return team_rows

    source_counts = defaultdict(int)
    
    team_weekly_rows = []

    for year in SEASONS_TO_PROCESS:
        source_counts["regular_season"] += add_rows(
            DATA / f"stats_player_reg_{year}.csv",
            "regular_season",
            "player_id",
            gsis_to_bs,
            year
        )

        source_counts["weekly"] += add_rows(
            DATA / f"stats_player_week_{year}.csv.gz",
            "weekly",
            "player_id",
            gsis_to_bs,
            year
        )
        team_weekly_rows.extend(
            add_team_weekly_rows(
                DATA / f"stats_team_week_{year}.csv",
                year
            )
        )

        source_counts["snap_counts"] += add_rows(
            DATA / f"snap_counts_{year}.csv",
            "snap_counts",
            "pfr_player_id",
            pfr_to_bs,
            year
        )

    unmatched_summary = defaultdict(int)
    unmatched_by_season = defaultdict(int)

    for record in unmatched_records:
        key = f"{record['source']}:{record['reason']}"
        unmatched_summary[key] += 1

        season_key = (
            f"{record['season']}:{record['source']}"
        )
        unmatched_by_season[season_key] += 1

    unmatched_result = {
        "version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "record_count": len(unmatched_records),
        "summary": dict(unmatched_summary),
        "summary_by_season": dict(unmatched_by_season),
        "records": unmatched_records
    }

    unmatched_path = ROOT / "_site" / "unmatched_performance_records.json"
    unmatched_path.write_text(
        json.dumps(
            unmatched_result,
            ensure_ascii=False,
            separators=(",", ":")
        ) + "\n",
        encoding="utf-8"
    )

    print(
        f"Nicht zugeordnete Performance-Datensätze: "
        f"{len(unmatched_records)}"
    )

    for key, count in sorted(unmatched_by_season.items()):
        print(
            f"Nicht zugeordnet – {key}: {count}"
        )

    result = {
        "version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": "nflverse",
        "id_format": "BS_0001-BS_FFFF",
        "player_count": len(performance_players),
        "source_record_counts": dict(source_counts),
        "team_weekly_record_count": len(team_weekly_rows),
        "team_weekly": team_weekly_rows,
        "players": performance_players
    }

    output_path = ROOT / "_site" / "performance_database.json"
    output_path.write_text(
        json.dumps(result, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8"
    )

    print(
        f"Performance database created: "
        f"{len(performance_players)} players"
    )
    print(f"Performance source records: {dict(source_counts)}")


# Download source data first.
download(
    f"{BASE}/players/players.csv",
    DATA / "players.csv"
)

download(
    f"{BASE}/draft_picks/draft_picks.csv",
    DATA / "draft_picks.csv"
)

download_contracts()

download(
    f"{BASE}/schedules/games.csv",
    DATA / "games.csv"
)

for year in SEASONS_TO_PROCESS:
    if year < 2019:
        continue

    download(
        f"{BASE}/weekly_rosters/roster_weekly_{year}.csv",
        DATA / f"roster_weekly_{year}.csv",
        optional=True
    )

download(
    f"{BASE}/injuries/injuries_{CURRENT_YEAR}.csv",
    DATA / f"injuries_{CURRENT_YEAR}.csv",
    optional=True
)

for year in range(2025, CURRENT_YEAR + 1):
    download_depth_chart(year)

for year in SEASONS_TO_PROCESS:
    download(
        f"{BASE}/stats_player/stats_player_reg_{year}.csv",
        DATA / f"stats_player_reg_{year}.csv",
        optional=True
    )

    download(
        f"{BASE}/snap_counts/snap_counts_{year}.csv",
        DATA / f"snap_counts_{year}.csv",
        optional=True
    )
        
    download(
        f"{BASE}/stats_player/stats_player_week_{year}.csv.gz",
        DATA / f"stats_player_week_{year}.csv.gz",
        optional=True
    )

    download(
        f"{BASE}/stats_team/stats_team_week_{year}.csv",
        DATA / f"stats_team_week_{year}.csv",
        optional=True
    )

# Separate Prüfliste erstellen und danach ohne weitere
# Datenbankverarbeitung beenden.
if REVIEW_HISTORICAL_PLAYER_DB:
    current_gsis_ids = load_current_gsis_ids_for_review()

    create_historical_player_review(
        load_nflverse_players(),
        load_nflverse_draft_picks(),
        current_gsis_ids
    )

    sys.exit(0)
    
# Build the central player database after players.csv is available.
build_player_id_map()

# Build the QB availability database using permanent BS-IDs.
build_qb_availability_database()

# Build the raw NFL depth chart database using permanent BS-IDs.
build_depth_chart_database()

# Build the raw NFL contract database using permanent BS-IDs.
build_contract_database()

# Build the raw NFL performance database using permanent BS-IDs.
build_performance_database()

# Build draft data directly into the central player database.
build_player_draft_data()

# Build the historical player database using permanent BS-IDs.
build_history_database()

