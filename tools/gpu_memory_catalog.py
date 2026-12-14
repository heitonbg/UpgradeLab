"""Build and validate a source-carrying GPU-memory catalogue snapshot.

Default: regenerate audit exports and the versioned JSON from the bundled seed.
Database preview/apply is opt-in and limited to SQLite files under .artifacts.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import shutil
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEED_PATH = ROOT / "backend/seed_data.json"
CATALOG_PATH = ROOT / "backend/app/data/gpu_memory_catalog_v1.json"
OUTPUT_PATH = ROOT / ".artifacts/gpu-memory-audit"

import sys
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))
from app.services.gpu_memory_facts import (  # noqa: E402
    AMBIGUOUS_VARIANTS_GB, CHECKED_AT, GPU_MEMORY_FACTS, INTEGRATED_NAME_PREFIXES,
    SOURCES, VIRTUAL_ADAPTER_MARKERS, GPU_MEMORY_FACTS_BY_NORMALIZED_NAME,
)
from app.services.gpu_specs import GPU_VRAM_CORRECTIONS  # noqa: E402
from tools.audit_hardware_specs import VERIFIED_GPU_VRAM, gpu_record  # noqa: E402


def _stable_key(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")
    return f"gpu-{slug[:72]}-{hashlib.sha256(name.encode('utf-8')).hexdigest()[:10]}"


def _device_type(name: str) -> tuple[str, str]:
    folded = name.casefold()
    if (any(marker.casefold() in folded for marker in VIRTUAL_ADAPTER_MARKERS)
            or folded.startswith("grid ") or "mxgpu" in folded
            or re.search(r"-\d+(?:q|a|b)$", folded)):
        return "virtual_adapter", "not_a_physical_gpu"
    if (name.startswith(INTEGRATED_NAME_PREFIXES)
            or (folded.startswith(("radeon ", "radeont ")) and any(x in folded for x in (" ryzen", " athlon", " a-series", " a8-", " a10-", " a12-", " r5 pro")))
            or re.match(r"^radeon hd \d{4}d\b", folded)
            or folded.startswith(("qualcomm adreno", "snapdragon ", "rtx spark n1x", "custom gpu 0932"))
            or folded in {"intel g45/g43 express chipset", "intel g33/g31 express", "via c9-hd igp", "intel iris p555",
                          "radeon rx vega 11", "radeon hd 4200", "radeon hd 4250", "radeon hd 4290",
                          "radeon 3015ce", "geforce 7100 / nforce 630i", "radeon tm"}):
        return "integrated", "integrated_gpu"
    if any(token in folded for token in ("laptop", "mobile", "m gpu", "5700m")) or folded == "radeon rx 540":
        return "laptop", "discrete_gpu"
    if (any(token in folded for token in ("tesla", "a100", "instinct", "data center", "server edition", "moore threads mtt s3000"))
            or re.match(r"^(?:nvidia )?(?:a\d{1,2}|l\d{1,2}[a-z]*)(?:-|$)", folded)):
        return "server", "discrete_gpu"
    if any(token in folded for token in ("radeon pro", "radeonpro", "firepro", "quadro", "rtx pro", "rtx a", "embedded gpu", "eizo med-xn")):
        return "workstation", "discrete_gpu"
    if name.startswith("Intel Arc") and name.endswith("E"):
        return "embedded", "discrete_gpu"
    if any(token in folded for token in ("radeon", "geforce", "intel arc", "rtx", "gtx", "titan", "a100", "p102-100", "barco mxrv", "moore threads mtt", "glenfly arise")):
        return "desktop", "discrete_gpu"
    return "unknown", "unknown"


def _manufacturer(name: str) -> tuple[str | None, str]:
    folded = name.casefold()
    if folded.startswith(("geforce", "rtx", "gtx", "nvidia", "a100", "tesla", "quadro")):
        return "NVIDIA", "catalog_name_prefix"
    if folded.startswith(("radeon", "amd")):
        return "AMD", "catalog_name_prefix"
    if folded.startswith(("intel", "arc")):
        return "Intel", "catalog_name_prefix"
    if folded.startswith(("qualcomm", "snapdragon")):
        return "Qualcomm", "catalog_name_prefix"
    if folded.startswith(("glenfly", "xiao", "moore threads", "beijing fantasy", "zx ")):
        return "Other", "catalog_name_prefix"
    return None, "unknown"


def _field(value, status="unknown", source=None, note=None):
    result = {"value": value, "status": status}
    if source:
        result["source"] = source
    if note:
        result["note"] = note
    return result


def build_record(row: dict) -> dict:
    name = row["name"]
    seed_vram = row.get("vram")
    base = gpu_record(row)
    device_type, memory_class = _device_type(name)
    manufacturer, manufacturer_basis = _manufacturer(name)
    facts = GPU_MEMORY_FACTS.get(name, GPU_MEMORY_FACTS_BY_NORMALIZED_NAME.get(name.casefold(), {}))
    fact_status = facts.get("vram_status", "official")
    source_key = facts.get("source")
    source = SOURCES.get(source_key) or base.get("source")
    derived_rate = None
    if facts.get("rate_gbps") is None and facts.get("bandwidth_gb_s") and facts.get("bus_width_bits"):
        derived_rate = round(facts["bandwidth_gb_s"] * 8 / facts["bus_width_bits"], 6)

    # Exact official VRAM evidence from the prior audit is the default. Variant
    # names that span distinct board SKUs are intentionally demoted to unknown.
    dedicated_vram = base["vram_gb"] if base["status"] == "official" else None
    vram_status = "official" if dedicated_vram is not None else base["status"]
    if facts.get("vram_gb") is not None:
        dedicated_vram, vram_status = facts["vram_gb"], facts.get("vram_status", "official")
    variants = AMBIGUOUS_VARIANTS_GB.get(name)
    if variants is None:
        for family_name, family_variants in AMBIGUOUS_VARIANTS_GB.items():
            suffix = name[len(family_name):] if name.startswith(family_name + " ") else None
            if suffix and re.match(r"\s*\d+(?:\.\d+)?\s*GB(?:\s|$)", suffix, re.IGNORECASE):
                variants = family_variants
                break
    # A model row that names its exact capacity must not inherit the parent
    # family ambiguity (for example 1060 3GB versus the 3/5/6GB family).
    if facts.get("vram_gb") is not None and not facts.get("capacity_ambiguous"):
        variants = None
    if variants:
        dedicated_vram = None
        vram_status = "ambiguous"
    if facts.get("capacity_ambiguous"):
        variants = facts.get("variants", variants)
        dedicated_vram = None
        vram_status = "ambiguous"
    if name == "RTX PRO 5000 72GB Blackwell":
        dedicated_vram, vram_status = 72, "official"
        source = SOURCES["nvidia_pro_desktop"]
    if name == "GeForce GT 1030":
        dedicated_vram, vram_status = 2, "official"
        source = SOURCES["nvidia_gt1030"]

    # iGPU memory is shared system RAM, not a fixed dedicated VRAM capacity.
    if device_type == "integrated":
        dedicated_vram = None
        vram_status = "shared_system_memory"
        source = SOURCES["amd_uma"] if manufacturer == "AMD" else SOURCES["intel_integrated_memory"]
        variants = None
    elif device_type == "virtual_adapter":
        dedicated_vram = None
        vram_status = "not_a_physical_gpu"
        source = None
        variants = None

    virtual_profile = re.search(r"-(\d+)(?:Q|A|B)$", name, re.IGNORECASE) if device_type == "virtual_adapter" else None
    virtual_framebuffer = facts.get("virtual_framebuffer_gb")
    virtual_source = source
    if virtual_profile:
        virtual_framebuffer = int(virtual_profile.group(1))
        virtual_source = SOURCES["nvidia_vgpu_profiles"]

    # Preserve the old catalog figure for audit/change review only. It never
    # flows into the machine-usable dedicated VRAM field unless verified above.
    memory = {
        "dedicated_vram_gb": _field(dedicated_vram, vram_status, source,
                                     "seed value not promoted" if dedicated_vram is None and seed_vram is not None else None),
        "possible_vram_variants_gb": _field(variants, "ambiguous" if variants else "unknown", source),
        "memory_type": _field(facts.get("memory_type"), fact_status if facts.get("memory_type") and facts.get("variant_status") != "ambiguous" else ("ambiguous" if facts.get("memory_type") else "unknown"), source),
        "memory_bus_width_bits": _field(facts.get("bus_width_bits"), fact_status if facts.get("bus_width_bits") is not None else "unknown", source),
        "effective_data_rate_gbps": _field(facts.get("rate_gbps") if facts.get("rate_gbps") is not None else derived_rate,
                                             fact_status if facts.get("rate_gbps") is not None else ("calculated" if derived_rate is not None else "unknown"),
                                             source, "physical GB/s × 8 / bus bits" if derived_rate is not None else None),
        "physical_bandwidth_gb_s": _field(facts.get("bandwidth_gb_s"), fact_status if facts.get("bandwidth_gb_s") is not None else ("ambiguous" if facts.get("variant_status") == "ambiguous" else "unknown"), source),
        "shared_system_memory": _field(True if device_type == "integrated" else (None if device_type == "virtual_adapter" else None),
                                        "official" if device_type == "integrated" else ("not_applicable" if device_type == "virtual_adapter" else "unknown"),
                                        SOURCES["amd_uma"] if manufacturer == "AMD" and device_type == "integrated" else (SOURCES["intel_integrated_memory"] if device_type == "integrated" else None)),
        "shared_memory_max_gb": _field(None, "unknown", None,
                                        "dynamic/OS- and platform-dependent; not a fixed VRAM amount" if device_type == "integrated" else None),
        "virtual_framebuffer_gb": _field(virtual_framebuffer,
                                         "official" if virtual_framebuffer is not None else ("not_applicable" if device_type != "virtual_adapter" else "unknown"),
                                         virtual_source if virtual_framebuffer is not None else None,
                                         "vGPU profile allocation; not physical card capacity" if virtual_framebuffer is not None else None),
        "physical_gpu_count": _field(facts.get("physical_gpu_count"), fact_status if facts.get("physical_gpu_count") else "unknown", source),
        "per_gpu_vram_gb": _field(dedicated_vram if facts.get("physical_gpu_count") else None,
                                   fact_status if facts.get("physical_gpu_count") and dedicated_vram is not None else "unknown", source),
        "aggregate_vram_gb": _field(facts.get("aggregate_vram_gb"), fact_status if facts.get("aggregate_vram_gb") else "unknown", source),
    }
    if facts.get("memory_variants"):
        memory["memory_type_variants"] = _field(facts["memory_variants"], "ambiguous", source)
    if memory["physical_gpu_count"]["value"] and memory["aggregate_vram_gb"]["value"] is not None:
        memory["aggregate_vram_gb"]["note"] = "physical total across GPU devices; not automatically one addressable pool"

    if memory["dedicated_vram_gb"]["value"] is not None:
        memory["possible_vram_variants_gb"] = _field([dedicated_vram], vram_status, source)

    provenance = {}
    for field_name, descriptor in memory.items():
        if descriptor.get("source"):
            provenance[field_name] = {
                "url": descriptor["source"], "status": descriptor["status"],
                "checked_at": CHECKED_AT,
            }
    return {
        "catalog_key": _stable_key(name),
        "database_hardware_id": None,
        "source_catalog": "backend/seed_data.json",
        "source_name": name,
        "normalized_name": " ".join(name.casefold().split()),
        "manufacturer": _field(manufacturer, "inferred_from_name" if manufacturer else "unknown", note=manufacturer_basis),
        "device_type": _field(device_type, "inferred_from_name" if device_type != "unknown" else "unknown"),
        "memory_class": memory_class,
        "memory": memory,
        "legacy_seed_vram_gb": seed_vram,
        "verification_date": CHECKED_AT,
        "record_status": vram_status,
        "provenance": provenance,
    }


def build_catalog() -> dict:
    data = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    rows = [build_record(row) for row in data["gpus"]]
    return {
        "schema_version": "1.0.0",
        "catalog_revision": "2026-12-09",
        "source_seed_sha256": hashlib.sha256(SEED_PATH.read_bytes()).hexdigest(),
        "source_count": len(rows),
        "records": rows,
    }


def _write_csv(path: Path, rows: list[dict], columns: list[str]):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def write_exports(catalog: dict, output: Path = OUTPUT_PATH):
    output.mkdir(parents=True, exist_ok=True)
    records = catalog["records"]
    verified, unresolved, source_rows, changes = [], [], [], []
    for record in records:
        mem = record["memory"]
        flat = {
            "catalog_key": record["catalog_key"], "hardware_id": "",
            "source_name": record["source_name"], "normalized_name": record["normalized_name"],
            "manufacturer": record["manufacturer"]["value"], "device_type": record["device_type"]["value"],
            "dedicated_vram_gb": mem["dedicated_vram_gb"]["value"],
            "possible_vram_variants_gb": json.dumps(mem["possible_vram_variants_gb"]["value"] or [], ensure_ascii=False),
            "memory_type": mem["memory_type"]["value"], "bus_width_bits": mem["memory_bus_width_bits"]["value"],
            "effective_data_rate_gbps": mem["effective_data_rate_gbps"]["value"],
            "physical_bandwidth_gb_s": mem["physical_bandwidth_gb_s"]["value"],
            "shared_system_memory": mem["shared_system_memory"]["value"],
            "memory_status": record["record_status"], "legacy_seed_vram_gb": record["legacy_seed_vram_gb"],
        }
        if mem["dedicated_vram_gb"]["value"] is not None:
            v = dict(flat)
            v["vram_source"] = mem["dedicated_vram_gb"].get("source", "")
            verified.append(v)
        if (mem["dedicated_vram_gb"]["value"] is None or
                any(mem[key]["value"] is None for key in ("memory_type", "memory_bus_width_bits", "physical_bandwidth_gb_s"))):
            unresolved.append({**flat,
                               "vram_status": mem["dedicated_vram_gb"]["status"],
                               "unresolved_fields": ";".join(key for key in mem if mem[key]["value"] is None)})
        for field_name, evidence in record["provenance"].items():
            source_rows.append({"catalog_key": record["catalog_key"], "source_name": record["source_name"],
                                "attribute": field_name, "status": evidence["status"],
                                "source_url": evidence["url"], "checked_at": evidence["checked_at"]})
        old, new = record["legacy_seed_vram_gb"], mem["dedicated_vram_gb"]["value"]
        if old != new or record["record_status"] != "official":
            changes.append({"catalog_key": record["catalog_key"], "source_name": record["source_name"],
                            "old_vram_gb": old, "new_vram_gb": new,
                            "status": record["record_status"],
                            "reason": "verified exact SKU" if new is not None else record["record_status"]})
    columns = list(verified[0].keys()) if verified else []
    _write_csv(output / "gpu_memory_verified.csv", verified, columns)
    _write_csv(output / "gpu_memory_unresolved.csv", unresolved, list(unresolved[0].keys()))
    _write_csv(output / "gpu_memory_sources.csv", source_rows, ["catalog_key", "source_name", "attribute", "status", "source_url", "checked_at"])
    _write_csv(output / "gpu_memory_changes.csv", changes, ["catalog_key", "source_name", "old_vram_gb", "new_vram_gb", "status", "reason"])
    (output / "gpu_memory_verified.json").write_text(json.dumps({
        "schema_version": catalog["schema_version"], "catalog_revision": catalog["catalog_revision"],
        "source_seed_sha256": catalog["source_seed_sha256"],
        "records": [r for r in records if r["memory"]["dedicated_vram_gb"]["value"] is not None],
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (output / "gpu_memory_unresolved.json").write_text(json.dumps({
        "schema_version": catalog["schema_version"], "catalog_revision": catalog["catalog_revision"],
        "records": [r for r in records if r["memory"]["dedicated_vram_gb"]["value"] is None],
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"total": len(records), "verified_vram": len(verified), "unresolved": len(unresolved),
            "sources": len(source_rows), "changes": len(changes)}


def validate_catalog(catalog: dict):
    records = catalog["records"]
    if len(records) != catalog["source_count"] or len({r["source_name"] for r in records}) != len(records):
        raise ValueError("record count/name uniqueness invariant failed")
    for record in records:
        mem = record["memory"]
        vram = mem["dedicated_vram_gb"]
        if vram["value"] is not None and (vram["value"] <= 0 or vram["status"] not in {"official", "secondary", "calculated"}):
            raise ValueError(f"unverified dedicated VRAM was promoted: {record['source_name']}")
        bus, rate, bw = (mem[k]["value"] for k in ("memory_bus_width_bits", "effective_data_rate_gbps", "physical_bandwidth_gb_s"))
        if bus is not None and (bus <= 0 or bus % 8):
            raise ValueError(f"invalid bus width: {record['source_name']}")
        if rate is not None and rate <= 0 or bw is not None and bw <= 0:
            raise ValueError(f"invalid rate/bandwidth: {record['source_name']}")
        if bus is not None and rate is not None and bw is not None:
            calculated = rate * bus / 8
            if abs(calculated - bw) > max(1.0, bw * 0.01):
                raise ValueError(f"memory speed/bus/bandwidth disagree: {record['source_name']}")
        if record["device_type"]["value"] == "integrated" and vram["value"] is not None:
            raise ValueError(f"iGPU received dedicated VRAM: {record['source_name']}")
        if vram["value"] is not None and not mem["dedicated_vram_gb"].get("source"):
            raise ValueError(f"VRAM has no source: {record['source_name']}")
    return True


def _safe_artifact_database(path: Path) -> Path:
    resolved = path.resolve()
    artifact_root = (ROOT / ".artifacts").resolve()
    if artifact_root not in resolved.parents:
        raise ValueError("database operations are restricted to isolated files under .artifacts")
    if resolved.suffix.lower() not in {".sqlite", ".sqlite3", ".db"}:
        raise ValueError("target must be a SQLite database file")
    return resolved


def preview_database(path: Path, catalog: dict) -> dict:
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session
    from app.db.models import Hardware

    target = _safe_artifact_database(path)
    if not target.is_file():
        raise FileNotFoundError(target)
    engine = create_engine(f"sqlite:///{target.as_posix()}")
    try:
        with Session(engine) as session:
            existing = {row.name: row for row in session.scalars(select(Hardware).where(Hardware.type == "GPU"))}
            updates = []
            for record in catalog["records"]:
                row = existing.get(record["source_name"])
                if row is None:
                    continue
                expected = record["memory"]["dedicated_vram_gb"]["value"]
                if row.vram != expected:
                    updates.append({"name": row.name, "old_vram_gb": row.vram, "new_vram_gb": expected})
            return {"matched": sum(r["source_name"] in existing for r in catalog["records"]),
                    "database_gpu_rows": len(existing), "vram_updates": updates,
                    "unmatched_catalog_rows": sum(r["source_name"] not in existing for r in catalog["records"])}
    finally:
        engine.dispose()


def apply_database(path: Path, catalog: dict, backup_dir: Path):
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session
    from app.db.models import Hardware, HardwareSpecification

    target = _safe_artifact_database(path)
    if not target.is_file():
        raise FileNotFoundError(target)
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = backup_dir / f"{target.stem}.gpu-memory-{stamp}.bak{target.suffix}"
    shutil.copy2(target, backup)
    engine = create_engine(f"sqlite:///{target.as_posix()}")
    try:
        with Session(engine) as session, session.begin():
            existing = {row.name: row for row in session.scalars(select(Hardware).where(Hardware.type == "GPU"))}
            for record in catalog["records"]:
                row = existing.get(record["source_name"])
                if row is None:
                    continue
                memory = record["memory"]
                row.vram = memory["dedicated_vram_gb"]["value"]
                hardware = row
                spec = session.get(HardwareSpecification, hardware.id)
                specs = json.loads(spec.specs_json or "{}") if spec else {}
                provenance = json.loads(spec.provenance_json or "{}") if spec else {}
                specs["gpu_memory"] = {
                    key: descriptor["value"] for key, descriptor in memory.items()
                    if descriptor["value"] is not None
                }
                for key, descriptor in memory.items():
                    if descriptor.get("source"):
                        provenance[f"gpu_memory.{key}"] = {
                            "url": descriptor["source"],
                            "status": descriptor["status"],
                            "checked_at": CHECKED_AT,
                        }
                if spec is None:
                    spec = HardwareSpecification(
                        hardware_id=hardware.id,
                        normalized_name=record["normalized_name"],
                        specs_json=json.dumps(specs, ensure_ascii=False, sort_keys=True),
                        provenance_json=json.dumps(provenance, ensure_ascii=False, sort_keys=True),
                        conflicts_json="[]",
                        verified_at=datetime.strptime(CHECKED_AT, "%Y-%m-%d"),
                    )
                    session.add(spec)
                else:
                    spec.normalized_name = record["normalized_name"]
                    spec.specs_json = json.dumps(specs, ensure_ascii=False, sort_keys=True)
                    spec.provenance_json = json.dumps(provenance, ensure_ascii=False, sort_keys=True)
                    spec.verified_at = datetime.strptime(CHECKED_AT, "%Y-%m-%d")
        return backup
    except Exception:
        shutil.copy2(backup, target)
        raise
    finally:
        engine.dispose()


def restore_database_backup(path: Path, backup_path: Path):
    target = _safe_artifact_database(path)
    backup = backup_path.resolve()
    if not backup.is_file() or (ROOT / ".artifacts").resolve() not in backup.parents:
        raise ValueError("rollback backup must be an existing file under .artifacts")
    shutil.copy2(backup, target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUTPUT_PATH)
    parser.add_argument("--write-catalog", action="store_true", help="write the versioned canonical JSON asset")
    parser.add_argument("--database", type=Path, help="isolated SQLite database under .artifacts")
    parser.add_argument("--apply", action="store_true", help="apply after printing the preview; only under .artifacts")
    parser.add_argument("--rollback-backup", type=Path, help="restore a backup created by --apply")
    args = parser.parse_args()
    catalog = build_catalog()
    validate_catalog(catalog)
    summary = write_exports(catalog, args.output)
    if args.write_catalog:
        CATALOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CATALOG_PATH.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.rollback_backup:
        if not args.database:
            parser.error("--rollback-backup requires --database")
        restore_database_backup(args.database, args.rollback_backup)
        print(f"restored {args.database.name} from {args.rollback_backup.name}")
    elif args.database:
        preview = preview_database(args.database, catalog)
        print(json.dumps({"summary": summary, "preview": preview}, ensure_ascii=False, indent=2))
        if args.apply:
            backup = apply_database(args.database, catalog, args.output / "backups")
            print(f"applied; backup={backup}")
    else:
        print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
