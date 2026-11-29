"""Persiapan data saat container pertama kali jalan (aman dijalankan berulang)."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

CSV = ROOT / "data" / "processed" / "movies_clean_final.csv"
MODEL = Path(os.environ.get("MOVIEMATCH_MODEL") or ROOT / "models" / "recommender.joblib")
MODEL.parent.mkdir(parents=True, exist_ok=True)


def main():
    from app import create_app
    from app.models import Movie, db

    if not CSV.exists():
        print(f"[init] PERINGATAN: {CSV} tidak ada. Letakkan CSV di folder data/processed/ lalu "
              "jalankan ulang: docker compose restart web", flush=True)
        return

    app = create_app()
    with app.app_context():
        kosong = db.session.query(Movie).count() == 0
    if kosong:
        print("[init] Tabel movies kosong, mengimpor CSV...", flush=True)
        subprocess.run([sys.executable, "scripts/import_csv.py", "--csv", str(CSV)], check=True, cwd=ROOT)
    else:
        print("[init] Tabel movies sudah terisi, impor dilewati.", flush=True)

    if not MODEL.exists():
        print("[init] Model belum ada, membangun model...", flush=True)
        subprocess.run([sys.executable, "-m", "src.build_model", "--csv", str(CSV), "--out", str(MODEL)], check=True, cwd=ROOT)
    else:
        print("[init] Model sudah ada, build dilewati.", flush=True)


if __name__ == "__main__":
    main()
