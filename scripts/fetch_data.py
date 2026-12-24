"""Fetch public, pinned synthetic banking sources and official ReBIT schemas."""

import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import xmlschema
import yaml

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
SCHEMAS = ROOT / "schemas"
REBIT = "https://specifications.rebit.org.in"
DEPOSIT = f"{REBIT}/api_schema/account_aggregator/FISchema/deposit_v2.0.0.xsd"
AA_VIEWER = "https://api.rebit.org.in/viewSpec/AA_2_1_0.yaml"
AA_YAML = f"{REBIT}/api_specifications/account_aggregator/AA_2_1_0.yaml"
DEPOSIT_SHA = "e9307c5dafa81a241e6f1a3293ce2bebc36dfbd86e97d263a303082e2da9345d"
AA_SHA = "e6fd56713b5775196491389064deb51e8cafd62a681c881e6eeb6aab37ae0395"
HF = "https://huggingface.co"
TARIZVI = "TARizvi/indian-bank-txn-parsing"
AGAMI = "AgamiAI/Indian-Bank-Statements"
REVISIONS = {
    TARIZVI: "f3ef8f1fec07bfeefb4494b9bff77a90d4b61a21",
    AGAMI: "e921370fcd61cdeeb25a55fa34e476dfabf18be8",
}
FOLDERS = {TARIZVI: "tarizvi_indian_bank_txn", AGAMI: "agami_indian_bank_statements"}
RETAIL_COUNTS = {"train.jsonl": 5000, "val.jsonl": 300, "test_id.jsonl": 500, "test_ood.jsonl": 500}
MAX_DOWNLOAD = 12 * 1024 * 1024
DIGITAL = re.compile(r"train/India_Bank_Statement_Digital_Type1/[0-9]{5}\.json")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def download(
    client: httpx.Client, *urls: str, expected_hash: str | None = None
) -> tuple[bytes, str]:
    failures = []
    for url in urls:
        try:
            with client.stream("GET", url) as response:
                if response.status_code != 200:
                    raise ValueError(f"HTTP {response.status_code}")
                content = bytearray()
                for chunk in response.iter_bytes():
                    content.extend(chunk)
                    if len(content) > MAX_DOWNLOAD:
                        raise ValueError("response exceeded the download limit")
                data = bytes(content)
                if (
                    not data
                    or data.lstrip().lower().startswith((b"<!doctype html", b"<html"))
                    or data.startswith(b"version https://git-lfs.github.com/spec")
                ):
                    raise ValueError("HTTP 200 returned HTML, an LFS pointer or an empty body")
                if expected_hash and sha256(data) != expected_hash:
                    raise ValueError("HTTP 200 returned bytes with an unexpected SHA-256")
                return data, url
        except (ValueError, httpx.HTTPError) as error:
            message = f"{url}: {error}"
            print(message, flush=True)
            failures.append(message)
    raise ValueError("All source URLs failed\n" + "\n".join(failures))


def write_verified(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_suffix(path.suffix + ".fetching")
    staging.write_bytes(raw)
    staging.replace(path)


def record(path: Path, data: bytes, url: str) -> dict[str, Any]:
    write_verified(path, data)
    return {
        "file": path.relative_to(ROOT).as_posix(),
        "url": url,
        "bytes": len(data),
        "sha256": sha256(data),
    }


def download_sources() -> None:
    with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(45), trust_env=False) as client:
        xsd, xsd_url = download(client, DEPOSIT, expected_hash=DEPOSIT_SHA)
        schema = xmlschema.XMLSchema11(xsd, allow="none", defuse="always")
        if "Account" not in schema.elements:
            raise ValueError("ReBIT deposit definitions are missing")
        api, api_url = download(client, AA_VIEWER, AA_YAML, expected_hash=AA_SHA)
        openapi = yaml.safe_load(api)
        if openapi["info"]["version"] != "2.1.0" or "/Consent/Notification" not in openapi["paths"]:
            raise ValueError("ReBIT AA 2.1.0 OpenAPI definitions are missing")

        schema_records = [
            record(SCHEMAS / "deposit_v2.0.0.xsd", xsd, xsd_url),
            record(SCHEMAS / "AA_2_1_0.yaml", api, api_url),
        ]
        datasets = {}
        for repo, revision in REVISIONS.items():
            api_url = f"{HF}/api/datasets/{repo}/revision/{revision}"
            response, _ = download(client, api_url)
            meta = json.loads(response)
            if meta["sha"] != revision or meta["cardData"]["license"] != "apache-2.0":
                raise ValueError(f"Unexpected revision or license for {repo}")
            available = {item["rfilename"] for item in meta["siblings"]}
            if repo == TARIZVI:
                names = ["README.md", "dataset_summary.json", *RETAIL_COUNTS]
            else:
                names = [
                    "README.md",
                    *sorted(name for name in available if DIGITAL.fullmatch(name))[:25],
                ]
                if len(names) != 26:
                    raise ValueError("Agami digital statement files are missing")

            def get_file(
                name: str,
                *,
                repo: str = repo,
                revision: str = revision,
                available: set[str] = available,
            ) -> dict[str, Any]:
                if name not in available:
                    raise ValueError(f"Pinned revision does not contain {name}")
                tail = f"{revision}/{quote(name)}"
                data, url = download(
                    client,
                    f"{HF}/datasets/{repo}/resolve/{tail}",
                    f"{HF}/datasets/{repo}/raw/{tail}",
                )
                if name in RETAIL_COUNTS:
                    rows = [json.loads(line) for line in data.splitlines()]
                    if len(rows) != RETAIL_COUNTS[name]:
                        raise ValueError(f"{name} has an unexpected row count")
                elif name.endswith(".json"):
                    json.loads(data)
                elif not data.decode().strip():
                    raise ValueError(f"{name} is empty")
                return record(RAW / FOLDERS[repo] / name, data, url)

            with ThreadPoolExecutor(max_workers=6) as pool:
                records = list(pool.map(get_file, names))
            datasets[repo] = {
                "revision": revision,
                "license": "Apache-2.0",
                "metadata_url": api_url,
                "files": records,
            }
        manifest = {
            "downloaded_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "schemas": schema_records,
            "datasets": datasets,
        }
        write_verified(RAW / "sources.json", (json.dumps(manifest, indent=2) + "\n").encode())
        print(
            f"Verified {sum(len(data['files']) for data in datasets.values())} source files and two official schemas."
        )


if __name__ == "__main__":
    try:
        download_sources()
    except (ValueError, KeyError, OSError) as error:
        raise SystemExit(str(error)) from error
