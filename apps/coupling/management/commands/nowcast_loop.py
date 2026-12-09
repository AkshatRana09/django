"""Management command to run continuous nowcasting + coupling loop."""
from __future__ import annotations

import signal
import time

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.coupling.service import run_pipeline
from apps.rainfall.service import generate_nowcast_run
from core.nowcast import list_methods


class Command(BaseCommand):
    help = "Continuously run nowcast + hydraulic flood simulation on a fixed interval."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--interval",
            type=int,
            default=300,
            help="Loop interval in seconds (default: 300).",
        )
        parser.add_argument(
            "--method",
            type=str,
            default=getattr(settings, "NOWCAST_DEFAULT_METHOD", "advection"),
            choices=list_methods(),
            help="Nowcasting method (default: advection).",
        )
        parser.add_argument(
            "--max-iterations",
            type=int,
            default=0,
            help="Optional max iterations before exiting (0 = infinite).",
        )

    def handle(self, *args, **options) -> None:
        interval = max(1, int(options["interval"]))
        method = options["method"]
        max_iter = int(options["max_iterations"])

        running = True

        def _stop(signum, frame):
            nonlocal running
            running = False

        signal.signal(signal.SIGINT, _stop)
        signal.signal(signal.SIGTERM, _stop)

        iteration = 0
        self.stdout.write(f"Starting nowcast_loop (interval={interval}s, method={method})...")
        while running:
            iteration += 1
            try:
                nr = generate_nowcast_run(method=method)
                sim = run_pipeline(nr)
                self.stdout.write(
                    self.style.SUCCESS(
                        f"[Iter {iteration}] NowcastRun #{nr.pk} -> SimRun #{sim.pk} complete."
                    )
                )
            except Exception as exc:
                self.stderr.write(self.style.ERROR(f"[Iter {iteration}] Error: {exc}"))

            if max_iter > 0 and iteration >= max_iter:
                break

            slept = 0
            while running and slept < interval:
                time.sleep(min(1, interval - slept))
                slept += 1

        self.stdout.write("nowcast_loop stopped.")
