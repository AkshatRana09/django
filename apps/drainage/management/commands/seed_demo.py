"""Management command to seed a synthetic 4x4 km urban drainage city & rain gauge network."""
from __future__ import annotations

import json
import math

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction

from apps.drainage.models import Conduit, Node, Subcatchment
from apps.rainfall.models import RainGauge


def _haversine_approx_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    dy = (lat2 - lat1) * 111_320.0
    dx = (lon2 - lon1) * 111_320.0 * math.cos(math.radians(0.5 * (lat1 + lat2)))
    return max(50.0, math.hypot(dy, dx))


class Command(BaseCommand):
    help = "Seed a synthetic 4x4 km city with 20 subcatchments, ~62 nodes, ~68 conduits, and 7 rain gauges."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--clear",
            action="store_true",
            default=True,
            help="Clear existing drainage and gauge data before seeding (default: True).",
        )

    @transaction.atomic
    def handle(self, *args, **options) -> None:
        if options["clear"]:
            Conduit.objects.all().delete()
            Subcatchment.objects.all().delete()
            Node.objects.all().delete()
            RainGauge.objects.all().delete()

        # 4x4 km city domain: lat 12.950 -> 12.986 (~4.0 km), lon 77.580 -> 77.617 (~4.0 km)
        min_lat, max_lat = 12.9500, 12.9860
        min_lon, max_lon = 77.5800, 77.6170
        lat_span = max_lat - min_lat
        lon_span = max_lon - min_lon

        # ------------------------------------------------------------------
        # 1. Create 62 Nodes (6 rows x 10 cols = 60 grid nodes + 2 outfalls)
        #    Grid rows r=5 (north/high) down to r=0 (south/low)
        #    Two main basins: West (cols 0..4 -> OUT-WEST), East (cols 5..9 -> OUT-EAST)
        # ------------------------------------------------------------------
        n_rows, n_cols = 6, 10
        grid_nodes: list[list[Node]] = []

        for r in range(n_rows):
            row_list: list[Node] = []
            lat = min_lat + (r + 0.5) * (lat_span / n_rows)
            for c in range(n_cols):
                lon = min_lon + (c + 0.5) * (lon_span / n_cols)
                # Terrain slopes gently south (higher r -> higher elevation) and slightly outward from trunks
                trunk_col = 2 if c < 5 else 7
                ground_elev = 100.0 + r * 2.2 + abs(c - trunk_col) * 0.4
                max_depth = 2.0 if (1 <= r <= 3 and c in (2, 3, 6, 7)) else 2.6
                invert_elev = ground_elev - max_depth

                # Make two downstream nodes storage detention basins
                is_storage = (r == 1 and c in (2, 7))
                node_type = Node.NodeType.STORAGE if is_storage else Node.NodeType.JUNCTION
                shaft_area = 25.0 if is_storage else 4.0

                node = Node.objects.create(
                    name=f"J-{r}-{c}",
                    node_type=node_type,
                    invert_elev=round(invert_elev, 2),
                    ground_elev=round(ground_elev, 2),
                    max_depth=max_depth,
                    shaft_area_m2=shaft_area,
                    ponding_area_m2=60.0,
                    lat=round(lat, 6),
                    lon=round(lon, 6),
                )
                row_list.append(node)
            grid_nodes.append(row_list)

        out_west = Node.objects.create(
            name="OUT-WEST",
            node_type=Node.NodeType.OUTFALL,
            invert_elev=95.0,
            ground_elev=98.0,
            max_depth=3.0,
            shaft_area_m2=10.0,
            lat=round(min_lat - 0.001, 6),
            lon=round(min_lon + 2.5 * (lon_span / n_cols), 6),
        )
        out_east = Node.objects.create(
            name="OUT-EAST",
            node_type=Node.NodeType.OUTFALL,
            invert_elev=95.0,
            ground_elev=98.0,
            max_depth=3.0,
            shaft_area_m2=10.0,
            lat=round(min_lat - 0.001, 6),
            lon=round(min_lon + 7.5 * (lon_span / n_cols), 6),
        )

        # ------------------------------------------------------------------
        # 2. Create 68 Conduits (tree backbone of 60 + 8 relief diversions)
        #    All edges strictly go downstream (lower r or toward trunk -> outfalls)
        # ------------------------------------------------------------------
        conduits_to_create: list[Conduit] = []
        cid = 1

        def add_conduit(u: Node, v: Node, diam: float, blockage: float = 0.0) -> None:
            nonlocal cid
            length = _haversine_approx_m(u.lat, u.lon, v.lat, v.lon)
            dz = max(0.3, u.invert_elev - v.invert_elev)
            slope = max(0.002, min(0.03, dz / length))
            conduits_to_create.append(
                Conduit(
                    name=f"C-{cid:03d}",
                    from_node=u,
                    to_node=v,
                    length_m=round(length, 1),
                    diameter_m=diam,
                    manning_n=0.013,
                    slope=round(slope, 5),
                    blockage=blockage,
                )
            )
            cid += 1

        # Primary tree connections (60 conduits: 1 from each grid node)
        for r in range(n_rows):
            for c in range(n_cols):
                u = grid_nodes[r][c]
                trunk_col = 2 if c < 5 else 7

                if r == 0 and c == trunk_col:
                    # Trunk outlet to Outfall
                    v = out_west if c < 5 else out_east
                    add_conduit(u, v, diam=2.4, blockage=0.05)
                elif r == 0:
                    # Lateral along southern collector toward trunk_col
                    next_c = c + 1 if c < trunk_col else c - 1
                    v = grid_nodes[0][next_c]
                    add_conduit(u, v, diam=1.2, blockage=0.10 if c in (3, 6) else 0.0)
                elif c == trunk_col:
                    # Main trunk flowing south
                    v = grid_nodes[r - 1][c]
                    # Intentional mid-town bottlenecks at r=2,3 so heavy storms surcharge & flood!
                    if r in (2, 3):
                        add_conduit(u, v, diam=0.85, blockage=0.25)
                    else:
                        add_conduit(u, v, diam=1.6, blockage=0.0)
                else:
                    # Tributaries flow either toward trunk_col or south if adjacent
                    if abs(c - trunk_col) == 1:
                        v = grid_nodes[r - 1][trunk_col]
                        diam = 0.70 if (r in (2, 3, 4)) else 0.95
                        blk = 0.20 if (r == 3 and c in (3, 6)) else 0.0
                        add_conduit(u, v, diam=diam, blockage=blk)
                    else:
                        # Outer column flows inward toward neighbor at same row or south-inward
                        next_c = c + 1 if c < trunk_col else c - 1
                        v = grid_nodes[r][next_c]
                        add_conduit(u, v, diam=0.85, blockage=0.0)

        # Add 8 relief / overflow conduits (strictly from higher row r -> lower row r-1)
        relief_pairs = [
            ((4, 1), (3, 1)),
            ((3, 1), (2, 1)),
            ((2, 1), (1, 1)),
            ((4, 4), (3, 4)),
            ((3, 4), (2, 4)),
            ((4, 5), (3, 5)),
            ((3, 8), (2, 8)),
            ((2, 8), (1, 8)),
        ]
        for (r1, c1), (r2, c2) in relief_pairs:
            add_conduit(grid_nodes[r1][c1], grid_nodes[r2][c2], diam=0.75, blockage=0.10)

        Conduit.objects.bulk_create(conduits_to_create)

        # ------------------------------------------------------------------
        # 3. Create 20 Subcatchments (4 rows x 5 cols covering the 4x4 km city)
        # ------------------------------------------------------------------
        sub_rows, sub_cols = 4, 5
        dlat = lat_span / sub_rows
        dlon = lon_span / sub_cols
        sub_list: list[Subcatchment] = []

        zone_names = [
            "Southgate Industrial", "Riverbend West", "Harbor Trunk", "Eastvale Park", "Bayview South",
            "Old Town West", "Midtown Market", "Civic Center", "Tech Corridor", "Eastgate",
            "Westwood", "Central Plaza", "University Dist", "Station Hub", "Highland East",
            "Northridge West", "Maple Heights", "Oakwood", "Summit North", "Hillcrest",
        ]

        idx = 0
        for sr in range(sub_rows):
            for sc in range(sub_cols):
                s_lat0 = min_lat + sr * dlat
                s_lat1 = s_lat0 + dlat
                s_lon0 = min_lon + sc * dlon
                s_lon1 = s_lon0 + dlon
                c_lat = 0.5 * (s_lat0 + s_lat1)
                c_lon = 0.5 * (s_lon0 + s_lon1)

                # Nearest junction node to subcatchment centroid
                all_junctions = [n for row in grid_nodes for n in row]
                outlet = min(
                    all_junctions,
                    key=lambda n: (n.lat - c_lat) ** 2 + (n.lon - c_lon) ** 2,
                )

                # Higher imperviousness & CN in central/downtown zones
                is_urban_core = (1 <= sr <= 2) and (1 <= sc <= 3)
                imp = 0.80 if is_urban_core else (0.50 + 0.05 * ((sr + sc) % 4))
                cn = 90.0 if is_urban_core else (78.0 + 2.0 * ((sr + sc) % 4))
                slope = 0.006 if sr < 2 else 0.012
                area_ha = 80.0  # 20 * 80 ha = 1600 ha = 16 km² = 4x4 km

                polygon = {
                    "type": "Polygon",
                    "coordinates": [[
                        [round(s_lon0, 6), round(s_lat0, 6)],
                        [round(s_lon1, 6), round(s_lat0, 6)],
                        [round(s_lon1, 6), round(s_lat1, 6)],
                        [round(s_lon0, 6), round(s_lat1, 6)],
                        [round(s_lon0, 6), round(s_lat0, 6)],
                    ]],
                }

                sub_list.append(
                    Subcatchment(
                        name=f"S-{idx + 1:02d} {zone_names[idx]}",
                        area_ha=area_ha,
                        imperviousness=round(imp, 2),
                        curve_number=round(cn, 1),
                        slope=slope,
                        centroid_lat=round(c_lat, 6),
                        centroid_lon=round(c_lon, 6),
                        outlet_node=outlet,
                        geojson=json.dumps(polygon),
                    )
                )
                idx += 1

        Subcatchment.objects.bulk_create(sub_list)

        # ------------------------------------------------------------------
        # 4. Create 7 Rain Gauges distributed across the 4x4 km domain
        # ------------------------------------------------------------------
        gauge_specs = [
            ("RG-SW", min_lat + 0.20 * lat_span, min_lon + 0.20 * lon_span, 99.0),
            ("RG-SE", min_lat + 0.20 * lat_span, min_lon + 0.80 * lon_span, 99.5),
            ("RG-CENT", min_lat + 0.50 * lat_span, min_lon + 0.50 * lon_span, 104.0),
            ("RG-NW", min_lat + 0.80 * lat_span, min_lon + 0.20 * lon_span, 109.0),
            ("RG-NE", min_lat + 0.80 * lat_span, min_lon + 0.80 * lon_span, 110.0),
            ("RG-MID-W", min_lat + 0.50 * lat_span, min_lon + 0.15 * lon_span, 103.5),
            ("RG-MID-E", min_lat + 0.50 * lat_span, min_lon + 0.85 * lon_span, 104.5),
        ]
        for name, glat, glon, elev in gauge_specs:
            RainGauge.objects.create(
                name=name,
                lat=round(glat, 6),
                lon=round(glon, 6),
                elevation_m=elev,
                is_active=True,
            )

        user_model = get_user_model()
        demo_user, created = user_model.objects.get_or_create(username="operator")
        if created:
            demo_user.set_password("floodnow123")
            demo_user.save()

        self.stdout.write(
            self.style.SUCCESS(
                f"Seeded demo 4x4 km city: {Subcatchment.objects.count()} subcatchments, "
                f"{Node.objects.count()} nodes, {Conduit.objects.count()} conduits, "
                f"{RainGauge.objects.count()} rain gauges."
            )
        )
