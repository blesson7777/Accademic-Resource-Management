from __future__ import annotations

import time

from django.core.management.base import BaseCommand
from django.utils import timezone

from core.admin_views import _process_time_based_updates


class Command(BaseCommand):
    help = (
        "Run booking automation tick (check-in reminders, ending-soon alerts, "
        "no-show marking, auto check-out, and waitlist promotion)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--loop',
            action='store_true',
            help='Run continuously using --interval seconds between ticks.',
        )
        parser.add_argument(
            '--interval',
            type=int,
            default=60,
            help='Seconds between ticks when --loop is set. Default: 60.',
        )
        parser.add_argument(
            '--quiet',
            action='store_true',
            help='Only print errors.',
        )

    def _run_tick(self, *, quiet=False):
        started_at = timezone.localtime(timezone.now()).strftime('%Y-%m-%d %H:%M:%S')
        updates = _process_time_based_updates(actor=None, request=None)
        summary = {
            'checkin_reminders': len(updates.get('checkin_reminders', [])),
            'ending_soon': len(updates.get('ending_soon_alerts', [])),
            'no_shows': len(updates.get('no_shows', [])),
            'auto_checked_out': len(updates.get('auto_checked_out', [])),
            'promoted': int(updates.get('promoted_count', 0)),
        }
        if not quiet:
            self.stdout.write(
                (
                    f"[{started_at}] booking automation tick -> "
                    f"checkin_reminders={summary['checkin_reminders']}, "
                    f"ending_soon={summary['ending_soon']}, "
                    f"no_shows={summary['no_shows']}, "
                    f"auto_checked_out={summary['auto_checked_out']}, "
                    f"promoted={summary['promoted']}"
                )
            )
        return summary

    def handle(self, *args, **options):
        loop = bool(options.get('loop'))
        interval = max(int(options.get('interval') or 60), 5)
        quiet = bool(options.get('quiet'))

        if not loop:
            self._run_tick(quiet=quiet)
            return

        if not quiet:
            self.stdout.write(
                self.style.WARNING(
                    f"Starting booking automation loop (interval: {interval}s). Press Ctrl+C to stop."
                )
            )

        try:
            while True:
                self._run_tick(quiet=quiet)
                time.sleep(interval)
        except KeyboardInterrupt:
            if not quiet:
                self.stdout.write(self.style.WARNING("Booking automation loop stopped."))
