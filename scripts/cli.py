"""Línea de comandos de AI Job Hunter.

  python scripts/cli.py backfill --days 60   # analiza el histórico y etiqueta
  python scripts/cli.py sync --days 1        # revisa los correos recientes
  python scripts/cli.py digest [--preview]   # envía (o muestra) el resumen diario
  python scripts/cli.py watch                # activa/renueva las notificaciones en tiempo real
  python scripts/cli.py listen               # escucha Pub/Sub en modo "pull" (para correr en tu PC)
  python scripts/cli.py rescore              # recalcula puntajes tras cambiar pesos en profile.yaml
"""
import argparse
import json
import logging
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings, load_profile  # noqa: E402
from app.db import init_db, kv_set, profile_overrides, session_scope  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("cli")


def make_pipeline(dry_run: bool | None = None):
    from app.ai_analyzer import AIAnalyzer
    from app.gmail_client import GmailClient
    from app.pipeline import Pipeline
    with session_scope() as s:
        profile = load_profile(profile_overrides(s))
    analyzer = AIAnalyzer(profile) if get_settings().ai_enabled else None
    if analyzer is None:
        log.warning("IA desactivada (falta ANTHROPIC_API_KEY): se usará el motor de reglas.")
    return Pipeline(GmailClient(), analyzer, dry_run=dry_run)


def summarize(results) -> None:
    c = Counter(r.status for r in results)
    labels = Counter(r.label for r in results if r.label)
    print(f"\nCorreos: {dict(c)}")
    for k, v in labels.most_common():
        print(f"  {k}: {v}")


def main() -> None:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backfill"); b.add_argument("--days", type=int, default=60); b.add_argument("--dry-run", action="store_true")
    sy = sub.add_parser("sync"); sy.add_argument("--days", type=int, default=1)
    d = sub.add_parser("digest"); d.add_argument("--preview", action="store_true")
    sub.add_parser("watch"); sub.add_parser("listen"); sub.add_parser("rescore")
    a = p.parse_args()
    init_db()

    if a.cmd == "backfill":
        summarize(make_pipeline(dry_run=True if a.dry_run else None).backfill(a.days))
    elif a.cmd == "sync":
        summarize(make_pipeline().sync_recent(a.days))
    elif a.cmd == "digest":
        from app.digest import daily_digest
        from app.gmail_client import GmailClient
        res = daily_digest(None if a.preview else GmailClient(), send=not a.preview)
        if a.preview:
            out = Path("data/resumen_preview.html"); out.parent.mkdir(exist_ok=True); out.write_text(res["html"])
            print(f"Vista previa: {out}")
        print(res["stats"])
    elif a.cmd == "watch":
        import datetime as dt
        from app.gmail_client import GmailClient
        topic = get_settings().pubsub_topic or sys.exit("Define PUBSUB_TOPIC=projects/<id>/topics/<nombre>")
        resp = GmailClient().watch(topic)
        exp = dt.datetime.fromtimestamp(int(resp["expiration"]) / 1000).isoformat()
        with session_scope() as s:
            kv_set(s, "history_id", str(resp["historyId"])); kv_set(s, "watch_expiration", exp)
        print(f"✓ Watch activo hasta {exp} (renuévalo a diario)")
    elif a.cmd == "listen":
        listen()
    elif a.cmd == "rescore":
        from app.pipeline import rescore_all
        with session_scope() as s:
            print(f"{rescore_all(s, load_profile(profile_overrides(s)))} ofertas recalculadas")


def listen() -> None:
    """Modo PC: recibe las notificaciones de Gmail vía Pub/Sub (pull), sin servidor público."""
    import threading
    import time
    from google.cloud import pubsub_v1
    from app.gmail_client import GmailClient
    s = get_settings()
    if not s.pubsub_subscription:
        sys.exit("Define PUBSUB_SUBSCRIPTION=projects/<id>/subscriptions/<nombre>")
    pipe = make_pipeline()
    lock = threading.Lock()

    def renew():
        while True:
            try:
                GmailClient().watch(s.pubsub_topic); log.info("Watch renovado")
            except Exception:  # noqa: BLE001
                log.exception("No se pudo renovar el watch")
            time.sleep(24 * 3600)
    if s.pubsub_topic:
        threading.Thread(target=renew, daemon=True).start()

    def callback(message):
        data = json.loads(message.data.decode() or "{}")
        try:
            with lock:
                res = pipe.handle_history(str(data.get("historyId")) if data.get("historyId") else None)
            log.info("Procesados %d correos nuevos", sum(1 for r in res if r.status == "procesado"))
            message.ack()
        except Exception:  # noqa: BLE001
            log.exception("Error; Pub/Sub reintentará"); message.nack()

    sub = pubsub_v1.SubscriberClient()
    future = sub.subscribe(s.pubsub_subscription, callback=callback,
                           flow_control=pubsub_v1.types.FlowControl(max_messages=1))
    log.info("Escuchando %s … (Ctrl+C para salir)", s.pubsub_subscription)
    try:
        future.result()
    except KeyboardInterrupt:
        future.cancel()


if __name__ == "__main__":
    main()
