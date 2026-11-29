"""Persiapan data saat container pertama kali jalan (aman dijalankan berulang).

Urutan:
  1. Jika CSV belum ada dan CSV_URL terisi, unduh CSV dari CSV_URL.
  2. Tunggu database siap, lalu impor CSV jika tabel movies masih kosong.
  3. Bangun model jika belum ada.
"""
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

CSV = ROOT / "data" / "processed" / "movies_clean_final.csv"
MODEL = Path(os.environ.get("MOVIEMATCH_MODEL") or ROOT / "models" / "recommender.joblib")
MODEL.parent.mkdir(parents=True, exist_ok=True)


def unduh_csv():
    url = os.environ.get("CSV_URL", "").strip()
    if CSV.exists() or not url:
        return
    print(f"[init] CSV belum ada, mengunduh dari CSV_URL...", flush=True)
    CSV.parent.mkdir(parents=True, exist_ok=True)
    tmp = CSV.with_suffix(".tmp")
    urllib.request.urlretrieve(url, tmp)
    # Pastikan yang terunduh benar-benar CSV (bukan halaman HTML dari tautan pratinjau).
    with open(tmp, "rb") as f:
        kepala = f.read(300).decode("utf-8", errors="ignore").lower()
    if "<html" in kepala or "<!doctype" in kepala or not kepala.startswith("id,"):
        tmp.unlink(missing_ok=True)
        sys.exit("[init] ERROR: CSV_URL bukan tautan unduh langsung ke CSV (isinya bukan CSV berkepala 'id,...').")
    tmp.replace(CSV)
    print(f"[init] CSV terunduh ({CSV.stat().st_size / 1e6:.1f} MB).", flush=True)


def jumlah_film_dengan_retry(percobaan=30, jeda=2):
    from app import create_app
    from app.models import Movie, db

    terakhir = None
    for i in range(1, percobaan + 1):
        try:
            app = create_app()
            with app.app_context():
                return db.session.query(Movie).count()
        except Exception as e:  # database belum siap
            terakhir = e
            print(f"[init] Database belum siap ({i}/{percobaan}), mencoba lagi...", flush=True)
            time.sleep(jeda)
    sys.exit(f"[init] ERROR: tidak bisa terhubung ke database: {terakhir}")


def main():
    unduh_csv()
    if not CSV.exists():
        print(f"[init] PERINGATAN: {CSV} tidak ada dan CSV_URL kosong. Letakkan CSV di data/processed/ "
              "atau isi CSV_URL, lalu jalankan ulang.", flush=True)
        return

    if jumlah_film_dengan_retry() == 0:
        print("[init] Tabel movies kosong, mengimpor CSV...", flush=True)
        subprocess.run([sys.executable, "scripts/import_csv.py", "--csv", str(CSV)], check=True, cwd=ROOT)
    else:
        print("[init] Tabel movies sudah terisi, impor dilewati.", flush=True)

    if not MODEL.exists():
        print("[init] Model belum ada, membangun model...", flush=True)
        subprocess.run([sys.executable, "-m", "src.build_model", "--csv", str(CSV), "--out", str(MODEL)],
                       check=True, cwd=ROOT)
    else:
        print("[init] Model sudah ada, build dilewati.", flush=True)


if __name__ == "__main__":
    main()
