"""Build the compact outlines for the FIOS India map.

Inputs (downloaded once, not committed):
  ne_50m_admin_0_countries.geojson  Natural Earth (public domain)
  india-composite.geojson           datameet/maps (India's official boundary)
Output: src/app/components/map/geo.json, SVG paths in the map's own Mercator
coordinates (the same projection IndiaMap.tsx uses for points).
"""
import json
import math
import sys

from shapely.geometry import box, shape
from shapely.ops import unary_union

LON0, LON1, LAT_TOP, LAT_BOT, W = 30.0, 110.0, 44.0, -12.0, 1000.0
K = W / (LON1 - LON0)


def my(lat):
    return math.degrees(math.log(math.tan(math.pi / 4 + math.radians(lat) / 2)))


H = (my(LAT_TOP) - my(LAT_BOT)) * K


def xy(lon, lat):
    return (lon - LON0) * K, (my(LAT_TOP) - my(lat)) * K


def path(geom, tol):
    geom = geom.simplify(tol, preserve_topology=True)
    polys = getattr(geom, "geoms", [geom])
    out = []
    for p in polys:
        if p.is_empty or p.area < tol * tol * 4:
            continue
        for ring in [p.exterior, *p.interiors]:
            pts = [xy(x, y) for x, y in ring.coords]
            out.append("M" + "L".join(f"{x:.1f},{y:.1f}" for x, y in pts) + "Z")
    return "".join(out)


def main(ne_path, india_path, out_path):
    clip = box(LON0 - 1, LAT_BOT - 1, LON1 + 1, LAT_TOP + 1)
    india = unary_union([shape(f["geometry"]) for f in json.load(open(india_path))["features"]]).buffer(0)
    land = []
    for f in json.load(open(ne_path))["features"]:
        name = f["properties"].get("NAME") or f["properties"].get("ADMIN")
        g = shape(f["geometry"]).buffer(0).intersection(clip)
        if g.is_empty or name == "India":
            continue
        g = g.difference(india)  # India's official outline wins where claims overlap
        d = path(g, 0.06)
        if d:
            c = g.representative_point()
            land.append({"name": name, "d": d, "x": round(xy(c.x, c.y)[0], 1), "y": round(xy(c.x, c.y)[1], 1),
                         "area": round(g.area, 1)})
    out = {"w": W, "h": round(H, 1), "lon0": LON0, "lon1": LON1, "latTop": LAT_TOP, "latBot": LAT_BOT,
           "india": path(india, 0.03), "land": land}
    json.dump(out, open(out_path, "w"), separators=(",", ":"))
    print(out_path, len(json.dumps(out)) // 1024, "KB,", len(land), "neighbours, h", out["h"])


if __name__ == "__main__":
    main(*sys.argv[1:4])
