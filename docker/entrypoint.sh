#!/bin/sh
set -e

# 1) Unduh CSV bila perlu, impor ke database bila tabel movies masih kosong, dan bangun model bila belum ada.
python docker/init_data.py

# 2) Jalankan aplikasi. PORT diberikan oleh Railway; bawaannya 5000.
# Satu worker agar model (~400 MB saat dimuat) tidak dimuat berkali-kali.
exec gunicorn --bind 0.0.0.0:${PORT:-5000} --workers 1 --threads 4 --timeout 120 run:app
