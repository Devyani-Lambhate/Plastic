#!/usr/bin/env python3
"""
Collect Google Street View imagery for a region in Bangalore using the
official Street View Static API.

Design:
  1. Build a grid of sample points across a bounding box.
  2. For each point, call the FREE metadata endpoint to check whether a
     panorama exists, and to get its true capture date + panorama location.
  3. Only for points that have imagery, call the BILLED image endpoint.
  4. Save every image and write a CSV of locations, dates, and pano IDs.

This uses only Google's sanctioned API. It does not scrape, bypass rate
limits, or bulk-harvest. Keep your sampling modest and respect the API's
usage terms and quotas.

Setup:
  pip install requests
  Get an API key:  https://console.cloud.google.com/
    - Enable "Street View Static API"
    - Billing must be enabled (a recurring free credit applies; check
      current Google Maps Platform pricing before a large run).
  Then either set the env var GOOGLE_MAPS_API_KEY or pass --api-key.

Example:
  export GOOGLE_MAPS_API_KEY="your_key_here"
  python streetview_collect.py --rows 6 --cols 6 --delay 0.2
"""

import argparse
import csv
import os
import sys
import time
from pathlib import Path

import requests

META_URL = "https://maps.googleapis.com/maps/api/streetview/metadata"
IMG_URL = "https://maps.googleapis.com/maps/api/streetview"

# Default bounding box: a small region of central Bangalore (Cubbon Park /
# MG Road area). Replace with the coordinates of the region you care about.
# (south, west) is the bottom-left corner; (north, east) the top-right.
DEFAULT_BBOX = {
    "south": 12.9680,
    "west": 77.5900,
    "north": 12.9820,
    "east": 77.6080,
}


def build_grid(bbox, rows, cols):
    """Return a list of (lat, lng) sample points evenly spanning the bbox."""
    points = []
    lat_span = bbox["north"] - bbox["south"]
    lng_span = bbox["east"] - bbox["west"]
    # Guard against a 1-row/1-col grid dividing by zero.
    lat_step = lat_span / (rows - 1) if rows > 1 else 0
    lng_step = lng_span / (cols - 1) if cols > 1 else 0
    for r in range(rows):
        for c in range(cols):
            lat = bbox["south"] + r * lat_step
            lng = bbox["west"] + c * lng_step
            points.append((round(lat, 6), round(lng, 6)))
    return points


def check_metadata(lat, lng, api_key, radius=50):
    """Query the free metadata endpoint.

    Returns a dict with keys: status, date, pano_lat, pano_lng, pano_id.
    'status' is 'OK' when a panorama exists within `radius` metres.
    """
    params = {
        "location": f"{lat},{lng}",
        "radius": radius,          # metres to search around the point
        "source": "outdoor",       # prefer street-level over indoor panoramas
        "key": api_key,
    }
    resp = requests.get(META_URL, params=params, timeout=20)
    resp.raise_for_status()
    data = resp.json()
    status = data.get("status", "UNKNOWN")
    if status == "OK":
        loc = data.get("location", {})
        return {
            "status": status,
            "date": data.get("date", ""),          # e.g. "2022-07" capture month
            "pano_lat": loc.get("lat", ""),
            "pano_lng": loc.get("lng", ""),
            "pano_id": data.get("pano_id", ""),
        }
    return {"status": status, "date": "", "pano_lat": "",
            "pano_lng": "", "pano_id": ""}


def fetch_image(pano_id, api_key, out_path, size="640x640", fov=90,
                heading=0, pitch=0):
    """Fetch one Street View image by pano_id (BILLED request). Save to disk."""
    params = {
        "pano": pano_id,           # pano_id is exact; avoids re-resolving location
        "size": size,              # max 640x640 on the standard tier
        "fov": fov,                # field of view, 10-120 (lower = more zoom)
        "heading": heading,        # compass direction the camera faces, 0-360
        "pitch": pitch,            # up/down angle, -90 to 90
        "key": api_key,
    }
    resp = requests.get(IMG_URL, params=params, timeout=30)
    resp.raise_for_status()
    # The API returns a "no imagery" placeholder PNG instead of an HTTP error,
    # but since we only call this for status==OK panos that is not expected.
    with open(out_path, "wb") as fh:
        fh.write(resp.content)


def main():
    ap = argparse.ArgumentParser(description="Collect Street View imagery for a Bangalore region.")
    ap.add_argument("--api-key", default=os.environ.get("GOOGLE_MAPS_API_KEY"),
                    help="Google Maps API key (or set GOOGLE_MAPS_API_KEY).")
    ap.add_argument("--rows", type=int, default=6, help="Grid rows (north-south).")
    ap.add_argument("--cols", type=int, default=6, help="Grid columns (east-west).")
    ap.add_argument("--radius", type=int, default=50,
                    help="Search radius in metres around each grid point.")
    ap.add_argument("--delay", type=float, default=0.2,
                    help="Seconds to pause between API calls (be polite).")
    ap.add_argument("--headings", default="0",
                    help="Comma-separated camera headings, e.g. '0,90,180,270'.")
    ap.add_argument("--outdir", default="streetview_bangalore",
                    help="Output directory for images and the CSV.")
    ap.add_argument("--south", type=float, default=DEFAULT_BBOX["south"])
    ap.add_argument("--west", type=float, default=DEFAULT_BBOX["west"])
    ap.add_argument("--north", type=float, default=DEFAULT_BBOX["north"])
    ap.add_argument("--east", type=float, default=DEFAULT_BBOX["east"])
    args = ap.parse_args()

    if not args.api_key:
        sys.exit("No API key. Pass --api-key or set GOOGLE_MAPS_API_KEY.")

    bbox = {"south": args.south, "west": args.west,
            "north": args.north, "east": args.east}
    headings = [int(h) for h in args.headings.split(",") if h.strip()]

    outdir = Path(args.outdir)
    img_dir = outdir / "images"
    img_dir.mkdir(parents=True, exist_ok=True)

    grid = build_grid(bbox, args.rows, args.cols)
    print(f"Grid: {len(grid)} sample points across the region.")
    print(f"Headings per panorama: {headings}")

    rows_out = []
    found = 0

    for i, (lat, lng) in enumerate(grid, start=1):
        try:
            meta = check_metadata(lat, lng, args.api_key, radius=args.radius)
        except requests.RequestException as e:
            print(f"  [{i}/{len(grid)}] metadata error at {lat},{lng}: {e}")
            continue
        time.sleep(args.delay)

        if meta["status"] != "OK":
            print(f"  [{i}/{len(grid)}] {lat},{lng}: no imagery ({meta['status']})")
            continue

        found += 1
        pano_id = meta["pano_id"]
        # De-duplicate: the same panorama can be the nearest one to several
        # grid points. Skip if we already saved this pano_id.
        already = any(r["pano_id"] == pano_id for r in rows_out)
        if already:
            print(f"  [{i}/{len(grid)}] {lat},{lng}: pano already collected, skipping")
            continue

        for h in headings:
            fname = f"pano_{pano_id[:16]}_h{h}.jpg"
            img_path = img_dir / fname
            try:
                fetch_image(pano_id, args.api_key, img_path, heading=h)
            except requests.RequestException as e:
                print(f"      image error (heading {h}): {e}")
                continue
            time.sleep(args.delay)
            rows_out.append({
                "grid_lat": lat,
                "grid_lng": lng,
                "pano_id": pano_id,
                "pano_lat": meta["pano_lat"],
                "pano_lng": meta["pano_lng"],
                "capture_date": meta["date"],
                "heading": h,
                "image_file": str(Path("images") / fname),
            })
            print(f"  [{i}/{len(grid)}] {lat},{lng}: saved {fname} "
                  f"(captured {meta['date'] or 'unknown'})")

    # Write the CSV of geolocations + capture dates.
    csv_path = outdir / "streetview_index.csv"
    fields = ["grid_lat", "grid_lng", "pano_id", "pano_lat", "pano_lng",
              "capture_date", "heading", "image_file"]
    with open(csv_path, "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows_out)

    print(f"\nDone. {found} grid points had imagery; "
          f"{len(rows_out)} images saved.")
    print(f"Images:  {img_dir}")
    print(f"Index:   {csv_path}")


if __name__ == "__main__":
    main()