# FloodNow — Urban Flood Nowcasting System

An offline-capable, SQLite-backed **Urban Flood Nowcasting System** built with **Django 5**, **Django REST Framework**, and **Python** that couples short-term Lagrangian rainfall nowcasting (0–120 minutes) with a 1-D urban drainage network model to predict street-level flooding and visualize risk in real time.

---

## Architecture Overview

```
+-------------------------------------------------------------------------+
|                        DATA INGESTION / SYNTHETIC                       |
|   RainGauge & GaugeReading  <---  POST /api/readings/ or simulate_storm |
+-----------------------------------+-------------------------------------+
                                    |
                                    v
+-------------------------------------------------------------------------+
|                    CORE NUMERICAL LAYER (core/ - pure Python)           |
|                                                                         |
|  1. core/nowcast.py                                                     |
|     IDW Gauge-to-Grid -> FFT Phase Correlation Motion ->                |
|     Semi-Lagrangian Advection + Exp Decay (or Persistence / Ensemble)   |
|                                                                         |
|  2. core/runoff.py                                                      |
|     SCS Curve Number (AMC I/II/III + Ia) + Imperviousness ->            |
|     Kirpich tc -> Triangular Unit Hydrograph (Rational fallback)        |
|                                                                         |
|  3. core/hydraulics.py                                                  |
|     NetworkX DAG -> Manning Capacity (with blockage) ->                 |
|     Muskingum / Kinematic-Wave Routing -> Node Depth & Surcharge ->     |
|     Two-Way Street Ponding / Return Flow + Mass Balance Verification    |
+-----------------------------------+-------------------------------------+
                                    |
                                    v
+-------------------------------------------------------------------------+
|                 DJANGO COUPLING & PERSISTENCE (SQLite)                  |
|  apps/coupling/service.py  -> SimulationRun, NodeResult, ConduitResult, |
|                               RiskZone (low / moderate / high / severe) |
+-------------------+-----------------------------------+-----------------+
                    |                                   |
                    v                                   v
      +---------------------------+       +-------------------------------+
      |   REST API + OpenAPI 3    |       |  Leaflet Dashboard (/)        |
      | /api/gauges/, /api/run/   |       |  - Rainfall grid overlay      |
      | /api/flood/latest/?lead=X |       |  - Conduits by capacity ratio |
      | /api/schema/, /api/docs/  |       |  - Pulsing red flooded nodes  |
      +---------------------------+       |  - 0-120m slider & Top-10 ETA |
                                          +-------------------------------+
```

---

## Governing Equations

### 1. Rainfall Nowcasting (`core/nowcast.py`)
- **IDW Interpolation**:
  $$Z(x) = \frac{\sum_{i=1}^{N} w_i(x) z_i}{\sum_{i=1}^{N} w_i(x)}, \quad w_i(x) = \frac{1}{d(x, x_i)^p}$$
- **Motion Estimation (Regularized Phase Correlation)**:
  $$R(u, v) = \mathcal{F}^{-1}\left(\frac{F_1 \cdot F_0^*}{|F_1 \cdot F_0^*| + \epsilon}\right)$$
- **Semi-Lagrangian Advection & Exponential Decay**:
  $$I(x, t + \Delta t) = I(x - \mathbf{v}\Delta t, t) \cdot \exp(-\lambda \Delta t)$$

### 2. Urban Runoff (`core/runoff.py`)
- **SCS Curve Number (CN)**:
  $$S = \frac{25400}{CN} - 254, \quad I_a = 0.2 S, \quad Q = \frac{(P - I_a)^2}{P - I_a + S} \quad (P > I_a)$$
- **AMC Moisture Adjustments**:
  $$CN_I = \frac{CN_{II}}{2.281 - 0.01281\,CN_{II}}, \quad CN_{III} = \frac{CN_{II}}{0.427 + 0.00573\,CN_{II}}$$
- **Kirpich Time of Concentration**:
  $$t_c = 0.01947\,L^{0.77}\,S^{-0.385} \quad (\text{minutes})$$
- **Rational Method Fallback**:
  $$Q = \frac{C \cdot i \cdot A}{360} \quad (\text{m}^3/\text{s})$$

### 3. Drainage Hydraulics (`core/hydraulics.py`)
- **Manning Full-Pipe Capacity (with blockage $b \in [0, 1]$)**:
  $$d_{\text{eff}} = d(1 - b), \quad Q_{\text{full}} = \frac{1}{n} A_{\text{eff}} R_{\text{eff}}^{2/3} S^{1/2}$$
- **Muskingum Channel Routing**:
  $$O_2 = C_0 I_2 + C_1 I_1 + C_2 O_1, \quad C_0 + C_1 + C_2 = 1$$
- **Surcharge & Two-Way Coupling**:
  When node depth $h > h_{\max}$, excess volume enters surface street ponding $V_{\text{surf}}$ at rate $Q_{\text{flood}}$. When downstream capacity frees up ($Q_{\text{in}} < Q_{\text{full}}$), stored surface water returns into the drainage node.

---

## Quick Start (5 Commands)

```bash
make install
make migrate
python manage.py seed_demo
python manage.py simulate_storm
python manage.py run_nowcast; make run
```

Or on Windows PowerShell (without `make` or `&&`):

```powershell
pip install -r requirements.txt
python manage.py makemigrations; python manage.py migrate
python manage.py seed_demo
python manage.py simulate_storm
python manage.py run_nowcast; python manage.py runserver 0.0.0.0:8000
```

Then open:
- **Dashboard**: `http://127.0.0.1:8000/`
- **OpenAPI Schema**: `http://127.0.0.1:8000/api/schema/`
- **Swagger UI**: `http://127.0.0.1:8000/api/docs/`
- **Admin**: `http://127.0.0.1:8000/admin/`

Run the test suite:
```bash
make test
```

---

## Key Modeling Assumptions

1. **Flat-basin / synthetic elevations**: No external DEM is required; invert and ground elevations are assigned analytically during seeding.
2. **Simplified 1-D hydraulics**: Uses Muskingum / kinematic-wave routing rather than full dynamic Saint-Venant equations or 2-D overland shallow-water flow.
3. **Tree / DAG network**: Drainage topology must be a directed acyclic graph draining toward outfalls (no looped pressurized backwater).
4. **Event-based SCS-CN**: Antecedent moisture is parameterized via AMC I/II/III and recent 60-minute rainfall rather than continuous multi-day soil-moisture accounting.
5. **Uniform intensity within each timestep**: Each 10-minute nowcast frame represents constant rainfall intensity over that 10-minute interval.
6. **No evaporation or deep percolation during routing**: Losses occur only via SCS initial abstraction and infiltration before runoff enters the pipes.
7. **Synthetic calibration**: Seeding creates a 4×4 km synthetic city with representative bottlenecks and blockage factors for offline demonstration.
8. **SQLite storage**: Grids and GeoJSON geometries are stored as JSON text in SQLite for zero-dependency portability instead of PostGIS.
9. **Purely translational advection**: Storm evolution models 2-D translation plus exponential damping; rotation or convective cell splitting is not modeled.
10. **Local Cartesian grid approximation**: Over small urban domains (~4×4 km), lat/lon degrees are converted to meters using local cosine-latitude scaling without map projection distortion.
11. **Illustrative risk thresholds**: `FLOOD_RISK_THRESHOLDS` (`low < 50 m³`, `moderate ≥ 50 m³`, `high ≥ 200 m³`, `severe ≥ 500 m³`) are configurable in `floodnow/settings.py` and should be calibrated to local street geometry in production.

---

## Plugging in Real Data

- **CSV / IoT Rain Gauge Feeds**: Parse incoming gauge CSV rows and `POST` batches to `/api/readings/` (supports either `gauge` ID or `gauge_name`), or schedule `nowcast_loop --interval 300`.
- **Weather Radar GeoTIFF**: Read radar reflectivity/rain-rate rasters (e.g., via `rasterio` or `rioxarray`), resample to the domain `GridSpec`, and save directly with `RainfallGrid.from_numpy(...)` instead of calling `idw_interpolate`.
- **EPA SWMM `.inp` Import**: Parse `[JUNCTIONS]`, `[OUTFALLS]`, `[CONDUITS]`, `[SUBCATCHMENTS]`, and `[COORDINATES]` sections into `Node`, `Conduit`, and `Subcatchment` rows via a management command.

---

## Known Limitations

- Backwater effects from downstream surcharged pipes pushing water upstream are not represented in 1-D Muskingum routing.
- Street ponding volumes remain localized at the surcharging node rather than flowing downhill across 2-D street elevation rasters.
- Sparse gauge networks (< 5 gauges) limit phase-correlation motion accuracy compared to gridded radar inputs.
