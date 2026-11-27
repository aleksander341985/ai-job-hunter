"""Simulación sin tocar Gmail: procesa un JSON exportado (id, sender, subject, snippet, date…)
y muestra qué etiqueta recibiría cada correo. Útil para calibrar reglas antes de activar el etiquetado.

  DATABASE_URL=sqlite:///data/demo.db python scripts/dry_run_export.py export.json
"""
import datetime as dt
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import init_db  # noqa: E402
from app.gmail_client import GmailMessage  # noqa: E402
from app.pipeline import Pipeline  # noqa: E402


class ExportGmail:
    def __init__(self, own: str):
        self.own = own

    def profile(self):
        return {"emailAddress": self.own}


def main(path: str, own: str = "") -> None:
    init_db()
    rows = json.loads(Path(path).read_text())
    pipe = Pipeline(ExportGmail(own), analyzer=None, dry_run=True)
    out = []
    for r in sorted(rows, key=lambda x: x["date"]):
        msg = GmailMessage(
            id=r["id"], thread_id=r.get("thread_id", r["id"]), sender=r["sender"].lower(),
            sender_name=r.get("display", ""), subject=r["subject"],
            date=dt.datetime.fromisoformat(r["date"].replace("Z", "+00:00")).replace(tzinfo=None),
            label_ids=r.get("labels", []), text=r.get("snippet", ""),
        )
        res = pipe.process_message(msg)
        out.append((r["date"][:10], res.label or "—", res.best_score, r["sender"], r["subject"]))
    print(f"{'Fecha':10} | {'Etiqueta':18} | {'Pje':>3} | Asunto")
    for d, lab, sc, snd, sub in out:
        print(f"{d} | {lab:18} | {sc if sc is not None else '':>3} | {sub[:95]}")
    print("\nTotales:", dict(Counter(x[1] for x in out)))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "")
