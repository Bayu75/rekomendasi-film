#!/bin/sh
set -e

# 1) Impor CSV ke database jika tabel movies masih kosong, dan bangun model jika belum ada.
python docker/init_data.py

# 2) Jalankan aplikasi. Satu worker agar model (~400 MB saat dimuat) tidak dimuat berkali-kali.
exec gunicorn --bind 0.0.0.0:5000 --workers 1 --threads 4 --timeout 120 run:app
