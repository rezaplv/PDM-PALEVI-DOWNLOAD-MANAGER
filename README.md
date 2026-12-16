# Palevi Download Manager (PDM)

Download manager bergaya IDM: mengunduh satu berkas lewat banyak koneksi
paralel sekaligus, bisa dijeda dan dilanjutkan, punya antrean, batas kecepatan,
merapikan hasil unduhan ke folder kategori, mendukung unduhan video/audio lewat
`yt-dlp`, integrasi browser (ekstensi Manifest V3 + Native Messaging), serta
menu klik-kanan Windows.

## Kenapa lebih cepat

Server HTTP biasanya membatasi kecepatan **per koneksi**. PDM membuka
beberapa koneksi (default 8) ke berkas yang sama memakai HTTP `Range`, lalu
menyatukan potongan-potongan itu ke satu berkas. Saat satu koneksi selesai
lebih dulu, ia tidak menganggur melainkan merebut separuh pekerjaan koneksi
yang paling lambat (*dynamic segmentation*), persis cara IDM memaksimalkan
bandwidth.

## Fitur

- Unduhan tersegmentasi (jumlah koneksi bisa diatur, default 8)
- Jeda / lanjut, termasuk **lanjut setelah aplikasi ditutup** (berkas `.tdl`)
- Lanjut otomatis setelah koneksi putus, dengan percobaan ulang dan backoff
- Antrean dengan batas jumlah unduhan serentak
- Batas kecepatan global (token bucket)
- Rapikan otomatis ke folder kategori (Video, Musik, Dokumen, Arsip, dll.)
- Dukungan Referer dan verifikasi berkas lewat ETag/Last-Modified saat resume
- **Dukungan video/audio (`yt-dlp` + `ffmpeg` bawaan)** untuk YouTube, Vimeo, TikTok, HLS/DASH, dll. lengkap dengan pemilih resolusi/ukuran (`.mp4` 1080p/720p/480p/360p) dan konversi otomatis `.mp3`
- **System Tray + Jalan di Latar Belakang + Auto-Start Windows** (klik `[X]` tetap menjaga unduhan & tangkap browser aktif, disertai notifikasi Windows saat selesai)
- **Perbarui Alamat URL (*Refresh Expired Link*)** untuk melanjutkan berkas `.part` berukuran besar saat token link unduhan lama kadaluarsa
- **Sidebar Filter Kategori, Pencarian Cepat, & Drag-and-Drop Link** langsung ke jendela utama
- **Aksi Otomatis Setelah Selesai** (*Sleep PC*, *Shutdown PC*, atau *Keluar PDM* otomatis dengan hitung mundur aman 60 detik)
- **Shortcut Resmi Desktop & Start Menu Berikon PDM (`assets/pdm.ico`)** tanpa jendela terminal hitam
- **Cek Ruang Disk Otomatis & Grafik Kecepatan Real-Time (*Live Speed Sparkline*)** di popup unduhan
- **Pemilih Playlist YouTube/Media & Ekspansi Pola Batch URL** (`https://.../part[01-10].rar`)
- **Penjadwal Unduhan Otomatis (*Scheduler* Jam Mulai & Berhenti Harian)**
- **Verifikasi Checksum Berkas (`MD5` & `SHA-256`)** sekali klik dari menu klik-kanan tabel
- **Pembungkus Paket `.EXE` Mandiri (`build_exe.py` / `Build EXE.bat`)** untuk dibagikan ke PC Windows tanpa Python
- **IPC lokal single-instance** (`127.0.0.1` + token rahasia) agar URL dari luar langsung masuk ke jendela PDM yang sedang berjalan
- **Integrasi Browser (Chrome / Edge / Brave / Firefox)** lewat ekstensi Manifest V3 + Native Messaging Host
- **Menu Klik-Kanan Windows** (HKCU, tanpa perlu Administrator) untuk clipboard, berkas `.url`, dan daftar URL `.txt`
- GUI (PySide6) dan CLI

## Pemasangan

```powershell
pip install -r requirements.txt
```

> `ffmpeg` sudah ikut terpasang otomatis lewat paket `imageio-ffmpeg` (tidak perlu atur `PATH`). Dengan ini PDM bisa menampilkan semua resolusi YouTube (1080p, 720p, 480p, 360p, 240p) lalu menggabungkannya jadi `.mp4` bersuara, dan mengonversi "Audio saja" ke `.mp3`. Kalau `ffmpeg` sistem ada di `PATH`, itu yang dipakai lebih dulu.

## Menjalankan GUI

```powershell
python -m turbodl
```

Atau klik dua kali `Palevi Download Manager.bat` di Windows.

Mode baris perintah untuk GUI (terhubung ke instance yang berjalan via IPC):

```powershell
python -m turbodl --add "https://contoh.com/berkas.zip"
python -m turbodl --add "https://youtu.be/VIDEO_ID" --media
python -m turbodl --add "https://youtu.be/VIDEO_ID" --audio
python -m turbodl --from-file "daftar_url.txt"
python -m turbodl --from-clipboard
python -m turbodl --tray
```

## Menjalankan dari CLI

```powershell
# unduh berkas biasa dengan 8 koneksi
python -m turbodl.cli "https://contoh.com/berkas.zip" -n 8

# unduh video YouTube / HLS (otomatis terdeteksi, atau paksa dengan --media / --audio)
python -m turbodl.cli "https://youtu.be/VIDEO_ID"
python -m turbodl.cli "https://youtu.be/VIDEO_ID" --audio

# tentukan folder dan batasi kecepatan ke 2 MB/s
python -m turbodl.cli "URL" -o "D:\Unduhan" --limit 2MB
```

Opsi CLI:

| Opsi | Arti |
|------|------|
| `-o, --output` | folder tujuan |
| `-f, --filename` | nama berkas |
| `-n, --connections` | jumlah koneksi paralel (default 8) |
| `--limit` | batas kecepatan, mis. `500k`, `2MB` (`0` = bebas) |
| `--referer` | header Referer opsional |
| `--media` | paksa pakai `yt-dlp` untuk video/stream |
| `--audio` | unduh audio saja lewat `yt-dlp` |
| `--no-media` | paksa unduh langsung (tanpa `yt-dlp`) |
| `--no-category` | jangan pisahkan ke folder kategori |
| `--insecure` | abaikan verifikasi sertifikat TLS |

## Integrasi Browser & Menu Klik-Kanan Windows

Buka GUI PDM lalu klik tombol **Integrasi** di toolbar, atau gunakan CLI:

### 1. Menu Klik-Kanan Windows (tanpa Admin)

```powershell
python -m turbodl.integrations install-context-menu
# untuk menghapus:
python -m turbodl.integrations uninstall-context-menu
```

Menambahkan:
- Klik-kanan di area kosong Explorer/Desktop -> **Unduh URL dari Clipboard (PDM)**
- Klik-kanan berkas `.url` -> **Unduh dengan PDM**
- Klik-kanan berkas `.txt` -> **Unduh daftar URL dengan PDM**

### 2. Ekstensi Browser + Native Messaging (Zero-Config)

1. Jalankan **Palevi Download Manager.bat** sekali — Native Messaging Host otomatis terdaftar ke Chrome, Edge, Brave, dan Firefox tanpa perlu menyalin ID manual.
2. Buka `chrome://extensions` atau `edge://extensions`, aktifkan **Developer mode**, klik **Load unpacked**, lalu pilih folder `browser-extension/` di proyek ini.
3. Selesai! Klik tombol Download di situs mana saja dan popup **PDM** akan langsung muncul di tengah browser.

Periksa status pemasangan kapan saja:

```powershell
python -m turbodl.integrations status
python -m turbodl.integrations install-shortcuts
python -m turbodl.integrations enable-autostart
```

## Struktur proyek

```
turbodl/
  core/              mesin unduh (tanpa dependensi GUI)
    probe.py         periksa ukuran berkas & dukungan Range
    segments.py      pembagian potongan + pembagian ulang dinamis
    downloader.py    satu unduhan multi-koneksi, jeda/lanjut
    media.py         unduhan video/audio lewat yt-dlp
    ipc.py           server/klien IPC lokal (127.0.0.1 + token)
    manager.py       antrean, batas serentak, batas laju global
    store.py         simpan kemajuan (.tdl) untuk resume
    throttle.py      token bucket + pengukur kecepatan
    utils.py         kategori, sanitasi nama, format ukuran/waktu
  integrations/      Native Messaging Host & registry Windows (HKCU)
    native_host.py   host stdio 4-byte framing untuk browser
    windows.py       pemasang/penghapus Native Host & menu klik-kanan
    launch.py        peluncur independen untuk Windows Shell & PyInstaller
  gui/               antarmuka PySide6 (Dark Luxury, Popups, Tray, Scheduler)
  cli.py             antarmuka baris perintah
assets/              ikon resmi multi-resolusi (pdm.ico)
browser-extension/   ekstensi Chrome/Edge/Brave/Firefox (Manifest V3)
build_exe.py         skrip pembangun paket .EXE mandiri (PyInstaller)
tests/               pengujian otomatis
```
