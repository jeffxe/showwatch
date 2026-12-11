"""Command-line interface: `showwatch run | dry-run | test-notify | stop | login | status`."""
from __future__ import annotations

from pathlib import Path

import typer

from . import paths
from .config import Config

app = typer.Typer(add_completion=False, help="ShowWatch - BookMyShow watcher with human-approved booking.")

ConfigOpt = typer.Option(Path("config.yaml"), "--config", "-c", help="Path to config.yaml")


def _bootstrap(config: Path, verbose: bool = False) -> Config:
    from dotenv import load_dotenv

    from .config import load_config
    from .logging_setup import setup_logging

    load_dotenv()
    setup_logging(verbose)
    paths.ensure_dirs()
    return load_config(config)


@app.command()
def run(config: Path = ConfigOpt, reset: bool = typer.Option(False, help="Clear the post-booking halt and pay lock."),
        verbose: bool = typer.Option(False, "-v")) -> None:
    """Watch, alert, assist and (if enabled) proceed to payment approval."""
    cfg = _bootstrap(config, verbose)
    from .store import Store

    store = Store(paths.DB_PATH)
    if reset:
        current_state = store.get_booking_state().get("state")
        if current_state == "PAYMENT_REQUESTED" or store.pay_lock_held():
            typer.echo("🔍 Checking BookMyShow 'My Bookings' before allowing reset...")
            try:
                import asyncio

                from .browser import BrowserSession
                from .selectors import load_selectors
                from .session import check_my_bookings

                async def _verify_my_orders() -> tuple[bool, str | None]:
                    sel = load_selectors()
                    async with BrowserSession(sel) as bs:
                        assert bs.page is not None
                        return await check_my_bookings(bs.page, cfg.movie.name)

                has_booking, booking_id = asyncio.run(_verify_my_orders())
                if has_booking:
                    typer.secho(
                        f"🚨 ACTIVE BOOKING FOUND for '{cfg.movie.name}' (Booking ID: {booking_id}) on BookMyShow!\n"
                        f"Reset aborted to protect you from duplicate bookings. State marked as CONFIRMED.",
                        fg=typer.colors.RED,
                        bold=True,
                    )
                    store.set_booking_state("CONFIRMED", booking_id=booking_id)
                    raise typer.Exit(1)
                else:
                    typer.secho("✅ Checked 'My Bookings': No booking found for this show. Safe to reset.", fg=typer.colors.GREEN)
            except typer.Exit:
                raise
            except Exception as e:
                typer.echo(f"Warning checking BookMyShow orders ({e}). Proceeding with explicit reset.")

        store.reset_after_booking()
        paths.STOP_FILE.unlink(missing_ok=True)
        typer.echo("Halt and pay lock cleared.")
    if (reason := store.halted()):
        typer.echo(f"ShowWatch is halted ({reason}). Use `showwatch run --reset` to start again.")
        raise typer.Exit(2)
    if store.pay_lock_held():
        typer.echo(
            "ShowWatch payment lock is held from a previous payment attempt. "
            "Check BookMyShow 'My Bookings' or run `showwatch run --reset`."
        )
        raise typer.Exit(2)
    paths.STOP_FILE.unlink(missing_ok=True)
    from .app import run_watch

    run_watch(cfg, store, dry_run=False)


@app.command("dry-run")
def dry_run(config: Path = ConfigOpt, once: bool = typer.Option(True, help="Single poll then exit."),
            html: Path = typer.Option(None, help="Parse a saved HTML file instead of loading the site."),
            on_date: str = typer.Option(None, "--date", help="Date (YYYY-MM-DD) for --html parsing."),
            list_movies: bool = typer.Option(False, "--list-movies", help="List movies + event codes in the city."),
            verbose: bool = typer.Option(False, "-v")) -> None:
    """Parse only: load showtimes, print matches. No clicks, no notifications."""
    from datetime import date as _date

    cfg = _bootstrap(config, verbose)
    from .app import run_dry

    run_dry(cfg, once=once, html_file=html, on_date=_date.fromisoformat(on_date) if on_date else None,
            list_movies=list_movies)


@app.command("test-notify")
def test_notify(config: Path = ConfigOpt) -> None:
    """Send a test message via Telegram and desktop notification."""
    cfg = _bootstrap(config)
    try:
        from .notify.base import build_notifier
    except ImportError:
        typer.echo("Notifications not implemented yet (phase 3).")
        raise typer.Exit(1)
    results = build_notifier(cfg).send_sync("ShowWatch test", "If you can read this, notifications work.")
    for channel, ok in results.items():
        typer.echo(f"{channel}: {'OK' if ok else 'FAILED'}")


@app.command()
def preflight(config: Path = ConfigOpt) -> None:
    """Run a preflight readiness check and print a GO / NO-GO checklist."""
    import os

    from rich.console import Console
    from rich.table import Table

    console = Console()
    console.print("\n[bold cyan]🔍 ShowWatch Preflight Checklist[/bold cyan]\n")

    checks: list[tuple[str, str, str]] = []
    has_fatal = False

    # 1. Config Check
    try:
        cfg = _bootstrap(config)
        checks.append(("Config", f"config.yaml loaded ({cfg.movie.name}, {cfg.city})", "[bold green]PASS[/bold green]"))
    except Exception as e:
        checks.append(("Config", f"Failed to load config: {e}", "[bold red]FAIL[/bold red]"))
        has_fatal = True
        cfg = None

    if cfg:
        # 2. Kill switch & UPI ID
        auto_pay = cfg.payment.auto_select_payment
        bms_upi = os.environ.get("BMS_UPI_ID", "").strip()
        if auto_pay:
            if bms_upi:
                masked_upi = bms_upi[:2] + "***@" + bms_upi.split("@")[-1] if "@" in bms_upi else "***"
                checks.append(("Payment", f"Auto-payment enabled with BMS_UPI_ID ({masked_upi})", "[bold green]PASS[/bold green]"))
            else:
                checks.append(("Payment", "Auto-payment enabled but BMS_UPI_ID not set in .env!", "[bold yellow]WARN[/bold yellow]"))
        else:
            checks.append(("Payment", "Safety kill switch ACTIVE (halts at order summary)", "[bold blue]INFO[/bold blue]"))

        # 3. Notification credentials
        tg_token = os.environ.get("TELEGRAM_BOT_TOKEN")
        tg_chat = os.environ.get("TELEGRAM_CHAT_ID")
        if cfg.notify.telegram:
            if tg_token and tg_chat:
                checks.append(("Notifications", "Telegram credentials present in .env", "[bold green]PASS[/bold green]"))
            else:
                checks.append(("Notifications", "Telegram enabled but tokens missing in .env", "[bold yellow]WARN[/bold yellow]"))
        if cfg.notify.desktop:
            checks.append(("Notifications", "Desktop notifications enabled", "[bold green]PASS[/bold green]"))
        if getattr(cfg.notify, "ntfy", True):
            ntfy_topic = os.environ.get("NTFY_TOPIC", "").strip()
            if ntfy_topic:
                checks.append(("Notifications", "ntfy.sh push + QR image alerts configured", "[bold green]PASS[/bold green]"))
            else:
                checks.append(("Notifications", "ntfy.sh enabled: set NTFY_TOPIC in .env for phone QR alerts", "[bold yellow]WARN[/bold yellow]"))
        if getattr(cfg.notify, "whatsapp", False):
            wa_phone = os.environ.get("WHATSAPP_PHONE")
            wa_key = os.environ.get("WHATSAPP_APIKEY")
            if wa_phone and wa_key:
                masked_phone = wa_phone[:3] + "*****" + wa_phone[-2:]
                checks.append(("Notifications", f"WhatsApp alerts configured ({masked_phone})", "[bold green]PASS[/bold green]"))
            else:
                checks.append(("Notifications", "WhatsApp enabled: set WHATSAPP_PHONE & WHATSAPP_APIKEY in .env", "[bold yellow]WARN[/bold yellow]"))

        # 4. Selectors & URLs
        try:
            from .selectors import load_selectors
            sel = load_selectors()
            city_code = sel.raw("city_codes").get(cfg.city, cfg.city[:4].upper())
            target_date = cfg.dates[0]
            show_urls = sel.get("urls.showtimes", city=cfg.city, slug=cfg.movie.slug or "movie",
                                event_code=cfg.movie.event_code or "ET00000000",
                                city_code=city_code, yyyymmdd=target_date.strftime("%Y%m%d"))
            checks.append(("Selectors", f"Selectors loaded ({len(show_urls)} showtime URL patterns)", "[bold green]PASS[/bold green]"))
        except Exception as e:
            checks.append(("Selectors", f"Selector load error: {e}", "[bold red]FAIL[/bold red]"))
            has_fatal = True

        # 5. Profile & Browser Session
        profile_path = paths.PROFILE_DIR
        if (profile_path / "Default").exists():
            checks.append(("Browser Profile", f"Profile directory ready ({profile_path.name})", "[bold green]PASS[/bold green]"))
        else:
            checks.append(("Browser Profile", "Profile not initialized. Run 'showwatch login' to sign in once.", "[bold yellow]WARN[/bold yellow]"))

        # 6. Database and Pay Lock
        from .store import Store
        store = Store(paths.DB_PATH)
        if store.pay_lock_held():
            checks.append(("Database", "Pay lock is HELD from previous booking. Run 'showwatch run --reset'.", "[bold red]FAIL[/bold red]"))
            has_fatal = True
        elif store.halted():
            checks.append(("Database", f"ShowWatch halted ({store.halted()}). Run 'showwatch run --reset'.", "[bold yellow]WARN[/bold yellow]"))
        else:
            checks.append(("Database", "SQLite store clean (ready for booking)", "[bold green]PASS[/bold green]"))

    table = Table(title="Preflight Assessment", show_header=True, header_style="bold magenta")
    table.add_column("Category", style="cyan", width=18)
    table.add_column("Check / Details", style="white")
    table.add_column("Result", justify="center", width=10)

    for cat, item, res in checks:
        table.add_row(cat, item, res)

    console.print(table)
    console.print()

    if has_fatal:
        console.print("[bold red]❌ VERDICT: NO-GO[/bold red] - Please fix the issues above before running ShowWatch.\n")
        raise typer.Exit(1)
    else:
        console.print("[bold green]✅ VERDICT: GO[/bold green] - ShowWatch is configured and ready to run!\n")


@app.command()
def login() -> None:
    """Open the persistent browser profile so you can log in to BookMyShow manually."""
    from .logging_setup import setup_logging

    setup_logging()
    paths.ensure_dirs()
    from .browser import interactive_login

    logged_in = interactive_login()

    if logged_in:
        typer.secho("✅ BookMyShow login verified and saved in data/profile.", fg=typer.colors.GREEN, bold=True)
    else:
        typer.secho("⚠️ Browser closed before BookMyShow login was detected.", fg=typer.colors.YELLOW, bold=True)

    # Record actual login verification status in database
    try:
        import json
        from datetime import datetime

        from .store import Store
        store = Store(paths.DB_PATH)
        now_iso = datetime.now().isoformat(timespec="seconds")
        store.set("last_login_check", json.dumps({"ts": now_iso, "logged_in": bool(logged_in)}))
        store.set("last_heartbeat", now_iso)
    except Exception:
        pass


@app.command()
def stop() -> None:
    """Ask a running ShowWatch to stop at the next safe point."""
    paths.ensure_dirs()
    paths.STOP_FILE.write_text("stop requested\n", encoding="utf-8")
    typer.echo(f"Stop requested ({paths.STOP_FILE}). The running instance exits before its next action.")


@app.command()
def dashboard(port: int = typer.Option(8080, "--port", "-p", help="Port to run web dashboard")) -> None:
    """Launch the ShowWatch Universal Web Dashboard."""
    from dotenv import load_dotenv

    from .web.server import run_server

    load_dotenv(paths.ROOT / ".env")
    run_server(port)


@app.command()
def status(
    config: Path = ConfigOpt,
    stale_minutes: int = typer.Option(
        None,
        "--stale-minutes",
        help="Minutes without a heartbeat in WATCHING state before flagging STALE.",
    ),
) -> None:
    """Show current state, structured failure code, heartbeat staleness, and recent events."""
    from .config import load_config
    from .models import is_heartbeat_stale
    from .store import Store

    threshold_min = 15
    if stale_minutes is not None:
        threshold_min = max(1, stale_minutes)
    elif config.exists():
        try:
            threshold_min = load_config(config).notify.stale_heartbeat_minutes
        except Exception:
            pass

    store = Store(paths.DB_PATH)
    try:
        st_info = store.get_booking_state()
        cur_state = st_info.get("state", "IDLE")
        f_code = store.failure_code()
        last_hb = store.get("last_heartbeat")
        stale, age_s = is_heartbeat_stale(cur_state, last_hb, threshold_min)

        typer.echo(
            f"state: {cur_state} | failure code: {f_code or 'none'} | "
            f"halted: {store.halted() or 'no'} | pay lock held: {store.pay_lock_held()} | "
            f"stop file: {paths.STOP_FILE.exists()}"
        )
        hb_display = last_hb or "none"
        if stale:
            age_txt = f"{age_s // 60}m {age_s % 60}s ago" if age_s is not None else "never recorded"
            typer.secho(
                f"WARNING: STALE heartbeat — state is WATCHING with no heartbeat within {threshold_min}m "
                f"(last heartbeat: {hb_display}, {age_txt})",
                fg=typer.colors.RED,
                bold=True,
            )
        else:
            typer.echo(f"heartbeat: {hb_display} (threshold: {threshold_min}m)")

        for e in store.events()[-10:]:
            typer.echo(f"{e['ts']}  {e['kind']:<22} {e['payload']}")
    finally:
        store.conn.close()


@app.command("canary")
def canary(
    config: Path = ConfigOpt,
    html: Path = typer.Option(None, "--html", help="Read-only saved HTML fixture instead of live fetch."),
    on_date: str = typer.Option(None, "--date", help="Target date (YYYY-MM-DD) for parsing."),
    selectors: Path = typer.Option(None, "--selectors", help="Optional path to selectors.yaml."),
    verbose: bool = typer.Option(False, "-v"),
) -> None:
    """Read-only movie page canary: alerts when zero shows are found or required selectors fail."""
    from datetime import date as _date

    from .canary import run_canary

    cfg = _bootstrap(config, verbose)
    parsed_date = _date.fromisoformat(on_date) if on_date else None
    result = run_canary(cfg, html_file=html, on_date=parsed_date, selectors_path=selectors)
    if result.ok:
        typer.secho(
            f"CANARY OK: {result.shows_count} show(s) parsed (source={result.source}).",
            fg=typer.colors.GREEN,
            bold=True,
        )
        return

    code_str = result.failure_code.value if result.failure_code else "unexpected_error"
    typer.secho(
        f"CANARY FAILED [{code_str}]: shows={result.shows_count}, source={result.source}, "
        f"missing_selectors={result.missing_selectors}, notes={result.notes}",
        fg=typer.colors.RED,
        bold=True,
    )
    raise typer.Exit(1)


@app.command("rehearse")
def rehearse(
    config: Path = ConfigOpt,
    verbose: bool = typer.Option(False, "-v"),
) -> None:
    """Run full flow on a chosen show up to UPI request, then wait for you to decline in your UPI app.

    Marks the run as rehearsal so no booking is expected.
    """
    cfg = _bootstrap(config, verbose)
    from .app import run_watch
    from .store import Store

    # Force auto_select_payment = True for rehearsal
    cfg.payment.auto_select_payment = True

    store = Store(paths.DB_PATH)
    paths.STOP_FILE.unlink(missing_ok=True)
    typer.secho("\n🧪 STARTING REHEARSAL RUN", fg=typer.colors.CYAN, bold=True)
    typer.echo("ShowWatch will find a show, select seats, verify the summary, and send a UPI collect request.")
    typer.secho("👉 IMPORTANT: When the collect request arrives in Google Pay / your UPI app, DECLINE IT.", fg=typer.colors.YELLOW, bold=True)
    typer.echo("ShowWatch will observe the decline and safely complete the rehearsal.\n")

    run_watch(cfg, store, rehearsal=True)


if __name__ == "__main__":
    app()
