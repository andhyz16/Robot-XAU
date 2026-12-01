# Gold AI Multi-Robot Trading System (XAUUSD)

Sistem analisa dan eksekusi trading Emas (**XAUUSD**) bergaya **Intraday (M15 / H1 / H4)** yang menggabungkan **6 Robot Spesialis + PyTorch Deep Neural Network**, notifikasi **Telegram Bot**, dan integrasi langsung ke **Expert Advisor MetaTrader 5 (`.mq5`)**.

## Fitur Utama

1. **6 Robot Analisa Modular**
   - **Robot Teknikal (MTF)**: Analisa konfluensi M15, H1, dan H4 (EMA 9/21/50/200, RSI, MACD, ADX/+DI/-DI, Bollinger Bands, Stochastic, Market Structure HH/HL vs LH/LL, dan pola Candlestick).
   - **Robot Neural Network (AI — PyTorch `HybridGoldNet`)**: Arsitektur *Dual-Branch* (**1D-CNN + 2-Layer GRU + Temporal Attention** + **Residual MLP**) yang dilatih dengan *Triple-Barrier ATR Labeling* dan *Monte Carlo Dropout* untuk mengukur ketidakpastian prediksi.
   - **Robot Fundamental & Kalender Ekonomi**: Memantau rilis data berdampak tinggi USD (CPI, NFP, FOMC, Suku Bunga, GDP, PCE) + **High-Impact News Blackout Filter** otomatis agar EA tidak terjebak spike berita.
   - **Robot Intermarket (Korelasi Makro)**: Mengukur momentum DXY (US Dollar Index), US 10Y Treasury Yield, Silver (XAG), dan VIX.
   - **Robot Sentimen Berita Lokal**: Mengambil berita emas/Fed via RSS gratis dan menilai sentimen memakai kamus NLP khusus pasar emas (tanpa biaya API).
   - **Robot Volatilitas & Sesi Pasar**: Mendeteksi sesi likuiditas (Asian, London, NY, London-NY Overlap, Rollover), *Bollinger Squeeze*, dan lonjakan ATR ekstrem.
2. **Master Consensus & Keyakinan (%)**
   - Menghasilkan keputusan `BUY` / `SELL` / `WAIT` beserta probabilitas **BUY % | SELL % | WAIT %** dan **Keyakinan Akhir (%)**.
3. **Dynamic Risk Engine (Entry, SL, TP1, TP2, TP3)**
   - Menghitung level Entry, Stop Loss berbasis ATR + struktur Swing High/Low, dan 3 target Take Profit (`TP1`, `TP2`, `TP3`) lengkap dengan rasio Risk:Reward.
4. **Cozy Trading Agent Office Web Dashboard (`http://127.0.0.1:8787/`) + Telegram Bot + MT5 EA Bridge**
   - Antarmuka ruang kerja agen interaktif di `localhost:8787` dengan karakter animasi per robot, grafik XAUUSD live di dinding & monitor meja, meja konsensus bundar, tombol **Scan Pasar**, **Train AI**, **Kirim Telegram**, dan **Atur Robot** (aktif/nonaktif & ubah bobot secara dinamis).
   - Mengirim sinyal terformat rapi ke Telegram (dilengkapi anti-spam cooldown).
   - Sinkronisasi ganda ke EA MT5 (`mt5_ea/GoldAI_MasterBridge_EA.mq5`) via **HTTP Local Bridge (`127.0.0.1:8787`)** dan **MT5 Common File (`gold_ai_signal.json`)**.

## Menghubungkan ke GitHub

Repositori Git lokal sudah disiapkan dengan `.gitignore` (file `.env`, `.venv`, database lokal, dan bobot model `.pt` otomatis diabaikan demi keamanan). Untuk menghubungkan ke repository GitHub Anda:

```powershell
git remote add origin https://github.com/USERNAME_ANDA/gold-ai-trading-robots.git
git push -u origin main
```

## Setup Cepat (Windows)

1. Salin `.env.example` menjadi `.env`, lalu sesuaikan:
   - Untuk Telegram: isi `TELEGRAM_ENABLED=true`, `TELEGRAM_BOT_TOKEN`, dan `TELEGRAM_CHAT_ID`.
   - Untuk MT5 lokal: buka aplikasi MT5 di PC ini dan login ke akun Demo/Real.
2. Latih model Neural Network dengan data XAUUSD terbaru:
   ```powershell
   .venv\Scripts\python.exe main.py train
   ```
3. Jalankan analisa sekali jalan (scan cepat):
   ```powershell
   .venv\Scripts\python.exe main.py scan
   ```
4. Jalankan sistem penuh (Scanner Berkala + Telegram + MT5 Bridge):
   ```powershell
   .venv\Scripts\python.exe main.py run
   ```
5. Pasang EA MT5 mengikuti panduan di [`mt5_ea/INSTALL_MT5_GUIDE.md`](mt5_ea/INSTALL_MT5_GUIDE.md).

## Mode Uji Offline
Jika sedang tidak terhubung ke MT5 atau internet, tambahkan flag `--offline`:
```powershell
.venv\Scripts\python.exe main.py train --offline --bars 1200 --epochs 15
.venv\Scripts\python.exe main.py scan --offline
```

> **Disclaimer:** Perdagangan komoditas/forex (XAUUSD) memiliki risiko tinggi. Selalu lakukan *backtest* dan jalankan sistem ini di **Akun Demo MetaTrader 5** terlebih dahulu sebelum mempertimbangkan akun real.
