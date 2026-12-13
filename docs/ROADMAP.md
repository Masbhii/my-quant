# Sauh Roadmap: Dari Riset Sampai Mainnet

Dokumen ini mencatat langkah-langkah tersisa menuju **Mainnet (Tiny Live)** secara berurutan,
mengikuti gerbang keamanan Sauh (`D9`, `D10`, `D13`, `D14`, `D32`, dan checklist Phase 6).

---

## Status Saat Ini (`v1.0.0`, 2026-12-13)

- Infrastruktur lengkap teruji (`171` unit/property/drill test, `ruff`, `mypy`, `sauh doctor` hijau).
- Data mainnet `1h` (208 hari), `4h` (833 hari BTC/ETH/SOL, 738 hari HYPE), `1d` (2.308 hari), serta `78.909` baris funding (100% cakupan `4h`, 0 celah) terverifikasi.
- **Verdict riset saat ini:** `0 / 8` pada `1h` ([RESULTS.md](RESULTS.md)) dan `0 / 16` pada `4h` Baseline + `H1` ([RESULTS_4H.md](RESULTS_4H.md)) — **`edge supported = 0`**. Sesuai pra-registrasi ([PREREG_4H.md](PREREG_4H.md)), **`mode = "live"` tetap MATI**.

---

## Tahap 2 — Riset Strategi Sampai Ada Edge Terbukti (Prasyarat Sebelum Uang Asli)

Pilih salah satu jalur sebelum melanjutkan ke Mainnet:

- [ ] **Jalur A (Disarankan — cari edge nyata dulu):**
  1. Mulai milestone terpisah untuk hipotesis baru yang secara struktural berbeda (misal **cross-sectional relative strength** multi-aset di `4h`/`1d`: long koin terkuat, short koin terlemah; atau sinyal berbasis Open Interest setelah endpoint & data diaudit).
  2. Tulis pra-registrasi (`docs/PREREG_*.md`) *sebelum* menjalankan backtest.
  3. Uji dengan walk-forward OOS + koreksi Bonferroni kumulatif (`D32`, tanpa reset) + 5 bps slippage + coin-flip p95.
  4. Lanjut ke Mainnet **hanya jika** minimal 1 strategi lolos **`edge supported`**.
- [ ] **Jalur B (Khusus belajar eksekusi nyata — *research-only live*):**
  - Tetap wajib menyelesaikan Tahap 3 & 4 terlebih dahulu, dan menetapkan **batas rugi USD keras** yang diikhlaskan 100% (misal $20–$50) khusus untuk menguji eksekusi, slippage, dan operasional.

---

## Tahap 3 — Deploy Host 24/7 & Paper Soak (Minimal 7 Hari)

- [ ] **Siapkan host 24/7** (VPS Linux kecil ~$4–$6/bln seperti Hetzner/Vultr/DigitalOcean, atau mini-PC rumah; RAM 512 MB & 1 vCPU cukup; **jangan laptop yang bisa sleep**). Catat spesifikasi host, OS, biaya aktual, dan tanggal di [QA.md](QA.md).
- [ ] **Verifikasi deployment:** jalankan `deploy/sauh.service` (systemd, utama) dan/atau `deploy/Dockerfile` + `deploy/docker-compose.yml`.
- [ ] **Siapkan operasional & monitoring:**
  - Buat `/etc/sauh/env` (`chmod 600`, milik `root`, **di luar repo**).
  - Aktifkan Telegram opsional (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`) dan uji notifikasi masuk.
  - Pasang cron backup SQLite malam hari (`python -m sauh.cli backup --out ...`) dan uji restore 1× di host.
  - Pasang pengecekan heartbeat (`sauh doctor --heartbeat`) via systemd/cron.
- [ ] **Jalankan `mode = "paper"` nonstop minimal 7 hari:**
  - Catat waktu mulai, selesai, jumlah siklus, RSS setelah 24 jam, idle CPU, dan pertumbuhan ukuran DB per minggu di [QA.md](QA.md).
  - Lakukan **2 drill langsung di host:** (1) *forced restart* (`systemctl restart sauh`) di tengah bar, pastikan 0 duplikasi posisi; (2) *network outage* 10 menit (blokir koneksi keluar sementara), pastikan daemon tidak crash dan pulih otomatis.

---

## Tahap 4 — Testnet Soak & Verifikasi Wallet (Minimal 14 Hari)

- [ ] **Buat API (agent) wallet khusus Hyperliquid Testnet** (1 API wallet per proses, `D10`; **jangan pernah** menaruh private key wallet utama di server).
- [ ] **Verifikasi fakta terbuka `F8` ([DECISIONS.md](DECISIONS.md)):** uji dengan saldo nol di testnet bahwa API wallet benar-benar ditolak saat mencoba `withdraw3`, lalu catat tanggal & buktinya di `docs/DECISIONS.md`.
- [ ] **Jalankan `mode = "testnet"` minimal 14 hari:**
  - Kumpulkan log order, fill, verifikasi stop resting di `open_orders()`, dan exit (target ≥ 20 round-trip atau seluruh sinyal yang muncul).
  - **Ukur distribusi *slippage* aktual** (harga fill vs referensi sinyal) dan bandingkan dengan asumsi backtest (2 bps).
  - Jalankan drill langsung di testnet: `sauh flatten --confirm`, daily loss limit, kill switch sticky lintas restart, dan `sauh drift`.
  - Catat seluruh hasil testnet di [QA.md](QA.md).

---

## Tahap 5 — Live Gate Checklist & Minggu Pertama Mainnet (Tiny Live)

`mode = "live"` **hanya boleh diaktifkan** jika seluruh checklist berikut tercentang:

- [ ] Minimal 1 strategi lolos `edge supported` (Jalur A) **atau** persetujuan sadar *research-only run* dengan batas rugi USD keras (Jalur B).
- [ ] Paper soak 7 hari & Testnet soak 14 hari bersih tanpa bug akuntansi atau rekonsiliasi liar.
- [ ] Slippage aktual testnet ≤ asumsi backtest + 50%.
- [ ] Semua drill keamanan (kill switch, daily limit, reconcile, `flatten --confirm`) lulus di testnet.
- [ ] Buat **API wallet mainnet baru** (*fresh keypair*, tidak pernah dipakai/deregistered sebelumnya, `F6`); isi akun hanya dengan dana trading yang siap hilang 100% (rencana awal **$200**).
- [ ] Aktifkan **kedua kunci D9 secara sadar:** `mode = "live"`, `confirm_live = true` di config, dan `SAUH_LIVE=1` di `/etc/sauh/env`.

### Aturan Wajib Minggu 1 Mainnet (Phase 6 Task 7)
- [ ] Hanya **1 koin**, `risk_pct <= 0.5%` (~$1 risiko per transaksi pada modal $200), `max_open_positions = 1`.
- [ ] Pantau setiap hari: `sauh report --day`, `sauh drift`, dan `sauh doctor --heartbeat`.
- [ ] Jika `DRIFT_DETECTED`, `RECONCILE_MISMATCH`, atau `KILL_SWITCH` menyala → ikuti [RUNBOOK.md](RUNBOOK.md) (hentikan / flatten), **jangan pernah meng-override aturan secara emosional**.
