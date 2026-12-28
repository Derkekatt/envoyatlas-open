"""Foreground worker: run in a second terminal, independently of browsers."""
import logging

from django.core.management.base import BaseCommand, CommandError
from django.conf import settings
from django.db import close_old_connections
from django.utils import timezone

from home.gameplay import process_due_parties
from home.party_service import tick_auto_starts
from home.chat_service import purge_due_chats

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Starter ventende partier og behandler utløpte faser med GoDip. Stopp med Ctrl+C."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Utfør én kontroll og avslutt.")
        parser.add_argument("--interval", type=float, default=10, help="Sekunder mellom kontroller (minst 1).")

    def handle(self, *args, **options):
        interval = options["interval"]
        if interval < 1:
            raise CommandError("Intervallet må være minst ett sekund.")
        self.stdout.write("Bakgrunnsjobb startet. Nettsiden trenger ikke være åpen; denne prosessen må kjøre.")
        from home import discord_jobs
        try:
            # The Discord bot's slash commands follow the site's version.
            from home.discord_commands import ensure_commands
            ensure_commands()
        except Exception:
            logger.exception("Discord-kommandoene kunne ikke registreres; prøver ved neste start.")
        try:
            while True:
                close_old_connections()
                now = timezone.now()
                starts = tick_auto_starts(now=now)
                try:
                    # The computer's orders in ordinary games that asked for it.
                    from home.computer_seats import prepare
                    prepare()
                except Exception:
                    logger.exception("Datamaskinens ordre kunne ikke lages nå; de lages når fasen behandles.")
                phases = process_due_parties(now=now)
                try:
                    purged = purge_due_chats(now=now)
                except Exception:
                    # Cleanup retries next tick. A busy chat table or cleanup
                    # failure must never stop ordinary game deadlines.
                    logger.exception("Chat-opprydding feilet; prøver igjen ved neste kontroll.")
                    purged = "utsatt"
                try:
                    from home.practice import purge_idle
                    purge_idle(now=now)
                except Exception:
                    logger.exception("Opprydding i øvingspartier feilet; prøver igjen ved neste kontroll.")
                # Notices after the phases, so they describe the new phase.
                from home.notifications import tick as notify
                notify(now)
                # Discord: channels, phase posts and map pictures for games there.
                discord_jobs.tick(now)
                if options["once"] or starts["started"] or starts["errors"] or phases["processed"] or phases["errors"] or purged:
                    self.stdout.write(f"{timezone.localtime(now):%d.%m.%Y %H:%M:%S}: startet {starts['started']}, faser {phases['processed']}, feil {len(starts['errors']) + phases['errors']}; chat-opprydding {purged}")
                from home.worker_health import write_heartbeat
                write_heartbeat(settings.GAME_WORKER_HEARTBEAT_PATH)
                if options["once"]:
                    discord_jobs.run_due()
                    break
                # Between rounds, Discord's quick jobs (map pictures, new
                # channels) are done every second so answers come fast.
                discord_jobs.wait(interval)
        except KeyboardInterrupt:
            self.stdout.write("Bakgrunnsjobben er stoppet.")
