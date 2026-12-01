# Panduan Instalasi EA `GoldAI_MasterBridge_EA.mq5` di MetaTrader 5

## 1. Salin & Compile File EA
1. Buka **MetaTrader 5** di PC Windows Anda.
2. Klik menu **File -> Open Data Folder**.
3. Masuk ke folder `MQL5\Experts\`.
4. Salin file `mt5_ea\GoldAI_MasterBridge_EA.mq5` ke dalam `MQL5\Experts\`.
5. Kembali ke MT5, tekan **F4** untuk membuka **MetaEditor**, buka `GoldAI_MasterBridge_EA.mq5`, lalu tekan **F7 (Compile)** hingga muncul `0 errors, 0 warnings`.

## 2. Aktifkan Izin Algo Trading & WebRequest
1. Di MetaTrader 5, buka menu **Tools -> Options -> Expert Advisors**.
2. Centang **Allow algorithmic trading**.
3. Centang **Allow WebRequest for listed URL**, lalu tambahkan:
   ```text
   http://127.0.0.1:8787
   ```
   *(Catatan: Jika Anda tidak ingin mengaktifkan WebRequest, EA tetap bisa bekerja 100% otomatis lewat **Common File Bridge** (`%APPDATA%\MetaQuotes\Terminal\Common\Files\gold_ai_signal.json`) yang ditulis langsung oleh sistem Python!)*

## 3. Pasang EA di Chart XAUUSD
1. Buka chart **XAUUSD** (atau `XAUUSDm` / `GOLD` sesuai nama broker Anda) pada timeframe **M15**.
2. Dari panel **Navigator -> Expert Advisors**, tarik `GoldAI_MasterBridge_EA` ke chart.
3. Atur parameter penting:
   - `InpExecutionMode`: Pilih `MODE_SIGNAL_ONLY` dulu saat pengujian awal, atau `MODE_AUTO_TRADE` di **Akun Demo**.
   - `InpMinConfidence`: Default `72.0%` (hanya entry jika gabungan 6 robot + Neural Network yakin ≥ 72%).
   - `InpRiskPercent`: Default `1.0%` per trade (lot otomatis menyesuaikan jarak SL).
   - `InpMaxDailyLossPct`: Default `3.0%` (EA otomatis berhenti entry jika rugi harian mencapai 3%).
   - `InpApiKey`: Pastikan sama dengan `BRIDGE_API_KEY` di file `.env`.
4. Klik **OK** dan pastikan tombol **Algo Trading** di toolbar atas MT5 menyala hijau.

## 4. Jalankan Mesin Python Multi-Robot
Jalankan `scripts\run_live_system.bat` atau via terminal:
```powershell
.venv\Scripts\python.exe main.py run
```
Dashboard HUD di pojok kiri atas chart MT5 akan langsung menampilkan keputusan (`BUY`/`SELL`/`WAIT`), persentase keyakinan, Entry/SL/TP1-3, dan skor seluruh 6 robot secara *real-time*.
