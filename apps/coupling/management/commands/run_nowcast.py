"""Management command to execute a rainfall nowcast and coupled flood simulation."""
from __future__ import annotations

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.coupling.service import run_pipeline
from apps.rainfall.service import generate_nowcast_run
from core.nowcast import list_methods


class Command(BaseCommand):
    help = "Run rainfall nowcasting and coupled drainage flood simulation."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--method",
            type=str,
            default=getattr(settings, "NOWCAST_DEFAULT_METHOD", "advection"),
            choices=list_methods(),
            help="Nowcasting method to execute (default: advection).",
        )
        parser.add_argument(
            "--horizon",
            type=int,
            default=getattr(settings, "NOWCAST_HORIZON_MIN", 120),
            help="Forecast horizon in minutes (default: 120).",
        )
        parser.add_argument(
            "--step",
            type=int,
            default=getattr(settings, "NOWCAST_STEP_MIN", 10),
            help="Forecast timestep in minutes (default: 10).",
        )

    def handle(self, *args, **options) -> None:
        method = options["method"]
        horizon = options["horizon"]
        step = options["step"]

        self.stdout.write(f"Running nowcast (method={method}, horizon={horizon}m, step={step}m)...")
        nowcast_run = generate_nowcast_run(method=method, horizon_min=horizon, step_min=step)

        self.stdout.write(f"Running coupled runoff & hydraulic simulation for NowcastRun #{nowcast_run.pk}...")
        sim_run = run_pipeline(nowcast_run)

        flooded_nodes = sim_run.node_results.filter(is_flooded=True).values("node_id").distinct().count()
        self.stdout.write(
            self.style.SUCCESS(
                f"Completed NowcastRun #{nowcast_run.pk} & SimulationRun #{sim_run.pk}: "
                f"inflow={sim_run.total_inflow_m3:.1f} m³, outfall={sim_run.total_outfall_m3:.1f} m³, "
                f"mass_bal_err={sim_run.mass_balance_rel_error:.4%}, flooded_nodes={flooded_nodes}"
            )
        )
