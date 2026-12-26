"""Spatial audio is a filter on the library Audible already returns."""

import csv
import json
from contextlib import nullcontext

import httpx
import pytest
from click.testing import CliRunner
from helpers import library_item

from audible_cli.cli import cli
from audible_cli.config import Session


def spatial_item(asin, **fields):
    return library_item(
        asin, asset_details=[{"is_spatial": False}, {"is_spatial": True}], **fields
    )


@pytest.fixture
def library(monkeypatch):
    """Serve ordinary library pages, including child pages for podcasts."""
    items = {None: []}
    requests = []

    class Client:
        session = nullcontext()

        async def get(self, path, response_callback, **params):
            assert path == "library"
            parent = params.get("parent_asin")
            page, size = params["page"], params["num_results"]
            requests.append((parent, page))
            entries = items[parent]
            return response_callback(
                httpx.Response(
                    200,
                    request=httpx.Request("GET", "https://example.invalid/library"),
                    headers={"total-count": str(len(entries))},
                    json={"items": entries[(page - 1) * size : page * size]},
                )
            )

    monkeypatch.setattr(Session, "get_client", lambda self, **kw: Client())
    return items, requests


def run_library(*args):
    result = CliRunner().invoke(cli, ["library", *args])
    assert result.exit_code == 0, result.output
    return result


def test_spatial_uses_every_page_without_looking_up_individual_titles(library):
    items, requests = library
    items[None] = [
        spatial_item("Z"),
        *(library_item(f"BOOK{i}") for i in range(9)),
        spatial_item("A"),
    ]
    result = run_library("list", "--spatial", "--page-size", "10")

    assert requests == [(None, 1), (None, 2)]
    assert result.stdout.splitlines() == ["A: Title A", "Z: Title Z"]
    assert "2 of 11" in result.stderr
    assert len(run_library("list").stdout.splitlines()) == 11


def test_missing_or_ambiguous_labels_leave_an_empty_list(library):
    items, _ = library
    items[None] = [
        library_item("MISSING"),
        library_item("NULL", asset_details=None),
        library_item("OBJECT", asset_details={"is_spatial": True}),
        library_item("NAME", asset_details=[{"name": "Dolby"}]),
        library_item("FALSE", asset_details=[{"is_spatial": False}]),
        library_item("MALFORMED", asset_details=[None, {"is_spatial": "false"}]),
    ]
    result = run_library("list", "--spatial")

    assert result.stdout == ""
    assert "0 of 6" in result.stderr


def test_spatial_runs_after_podcast_resolution_and_date_filtering(library):
    items, requests = library
    items[None] = [
        library_item(
            "SHOW",
            has_children=True,
            content_type="Podcast",
            content_delivery_type="PodcastParent",
            purchase_date="2025-02-01T00:00:00Z",
        )
    ]
    items["SHOW"] = [
        spatial_item("EARLY", purchase_date="2025-01-01T00:00:00Z"),
        spatial_item("LATE", purchase_date="2025-02-01T00:00:00Z"),
        library_item("REGULAR", purchase_date="2025-01-01T00:00:00Z"),
    ]
    result = run_library(
        "list", "--spatial", "--resolve-podcasts", "--end-date", "2025-01-31"
    )

    assert requests == [(None, 1), ("SHOW", 1)]
    assert result.stdout == "EARLY: Title EARLY\n"


@pytest.mark.parametrize("fmt", ["json", "csv", "tsv"])
@pytest.mark.parametrize("matches", [True, False])
def test_spatial_export(library, tmp_path, fmt, matches):
    items, _ = library
    items[None] = [library_item("REGULAR")]
    if matches:
        items[None].append(spatial_item("SPATIAL"))
    target = tmp_path / f"library.{fmt}"
    result = run_library("export", "--spatial", "--format", fmt, "-o", str(target))

    assert result.stdout == ""
    with target.open(newline="") as output:
        if fmt == "json":
            rows = json.load(output)
        else:
            reader = csv.DictReader(output, delimiter="," if fmt == "csv" else "\t")
            assert "asin" in reader.fieldnames
            rows = list(reader)
    assert [row["asin"] for row in rows] == (["SPATIAL"] if matches else [])


def test_spatial_is_no_longer_a_builtin_command():
    assert "spatial" not in cli.commands
