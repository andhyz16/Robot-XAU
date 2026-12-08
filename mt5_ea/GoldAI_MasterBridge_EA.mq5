//+------------------------------------------------------------------+
//|                                       GoldAI_MasterBridge_EA.mq5 |
//|                    Gold AI Multi-Robot Trading System (XAUUSD)   |
//|   Connects MetaTrader 5 to Python Multi-Robot + Neural Network   |
//+------------------------------------------------------------------+
#property copyright "Gold AI Multi-Robot System"
#property version   "1.00"
#property description "Auto-Trade & Signal Dashboard EA for XAUUSD powered by 6 AI/Analysis Robots"

#include <Trade\Trade.mqh>

//--- Enums
enum ENUM_EXECUTION_MODE
{
   MODE_AUTO_TRADE  = 0, // Auto-Trade (Eksekusi Otomatis dengan Filter Risiko)
   MODE_SIGNAL_ONLY = 1  // Signal & Dashboard Only (Tanpa Eksekusi Otomatis)
};

enum ENUM_BRIDGE_SOURCE
{
   BRIDGE_AUTO_HTTP_THEN_FILE = 0, // Otomatis: HTTP Bridge lalu fallback File Common
   BRIDGE_COMMON_FILE_ONLY    = 1, // File Common Saja (Tanpa perlu setting WebRequest)
   BRIDGE_HTTP_ONLY           = 2  // HTTP Local Bridge Saja
};

enum ENUM_TP_TARGET
{
   TP_TARGET_1 = 1, // Take Profit 1 (Konservatif)
   TP_TARGET_2 = 2, // Take Profit 2 (Seimbang - Rekomendasi)
   TP_TARGET_3 = 3  // Take Profit 3 (Agresif)
};

enum ENUM_SLTP_MODE
{
   SLTP_FIXED_PIPS     = 0, // Fixed Pips (Atur TP & SL Pips Lega langsung di EA)
   SLTP_PYTHON_DYNAMIC = 1  // Dinamis dari Python (Berbasis ATR + Swing)
};

enum ENUM_LOT_MODE
{
   LOT_DYNAMIC_RISK_PCT     = 0, // Dinamis: Sesuai Saldo & % Risiko SL (Otomatis Compound)
   LOT_DYNAMIC_BALANCE_STEP = 1, // Dinamis: Kelipatan Saldo (misal 0.01 per 1000 Saldo)
   LOT_FIXED                = 2  // Lot Tetap Manual
};

//--- Input Parameters
input group "=== 1. Mode & Koneksi Bridge ==="
input ENUM_EXECUTION_MODE InpExecutionMode    = MODE_AUTO_TRADE;
input ENUM_BRIDGE_SOURCE  InpBridgeSource     = BRIDGE_AUTO_HTTP_THEN_FILE;
input string              InpBridgeUrl        = "http://127.0.0.1:8787/api/v1/signal/latest";
input string              InpExecutionUrl     = "http://127.0.0.1:8787/api/v1/execution";
input string              InpApiKey           = "gold-ai-local-secret-change-me";
input string              InpCommonFileName   = "gold_ai_signal.json";
input int                 InpPollSeconds      = 5;       // Interval cek sinyal baru (detik)
input int                 InpMaxSignalAgeSec  = 900;     // Abaikan sinyal lebih tua dari 15 menit

input group "=== 2. Filter Keyakinan, Arah & Jam ==="
input double              InpMinConfidence    = 70.0;    // Keyakinan minimal (%) untuk Auto-Trade (Sniper >= 70%)
input bool                InpRespectPyGate    = true;    // Hormati filter news/sesi dari Python
input bool                InpOnlyBuy          = false;   // Hanya izinkan BUY
input bool                InpOnlySell         = false;   // Hanya izinkan SELL
input int                 InpMaxSpreadPoints  = 300;     // Maksimal spread XAUUSD (points)
input int                 InpMaxOpenPositions = 1;       // Maksimal posisi aktif bersamaan
input bool                InpCloseOnOpposite  = false;   // Tutup posisi jika muncul sinyal berlawanan kuat
input bool                InpUseSessionFilter = false;   // Aktifkan filter jam trading (waktu server broker)
input int                 InpStartHour        = 1;       // Jam mulai trading (0-23, waktu broker)
input int                 InpFinishHour       = 22;      // Jam selesai trading (0-23, waktu broker)

input group "=== 3. Take Profit & Stop Loss (1 Pip XAU = $0.10 = 10 pts) ==="
input ENUM_SLTP_MODE      InpSlTpMode         = SLTP_FIXED_PIPS;
input double              InpTakeProfitPips   = 160.0;   // TakeProfit, pip (160 pip = $16.00 | RR 1:1.45 realistis!)
input double              InpStopLossPips     = 110.0;   // StopLoss, pip (110 pip = $11.00 | Efisien untuk Sniper!)
input ENUM_TP_TARGET      InpTpTarget         = TP_TARGET_2; // Target TP jika mode Python Dinamis

input group "=== 4. Manajemen Risiko, Lot Dinamis & Circuit Breaker ==="
input ENUM_LOT_MODE       InpLotMode          = LOT_DYNAMIC_RISK_PCT;
input double              InpRiskPercent      = 2.5;     // Risiko per trade (% dari Balance) [Sniper: ~0.02 di 900 USC]
input double              InpBalancePerStep   = 500.0;   // Kelipatan saldo per step lot [Mode Balance Step]
input double              InpLotPerStep       = 0.01;    // Lot per step saldo [Mode Balance Step]
input double              InpFixedLot         = 0.02;    // Lot tetap [Mode Lot Tetap]
input double              InpMaxLot           = 1.00;    // Batas maksimal lot pengaman (compound sampai 1.00)
input double              InpMaxDailyLossPct  = 5.0;     // Stop Auto-Trade jika rugi harian >= % ini (maks ~2 SL/hari)
input int                 InpMaxConsecLosses  = 2;       // Circuit Breaker: istirahat setelah X kali loss beruntun
input int                 InpLossCooldownMin  = 120;     // Lama istirahat Circuit Breaker (menit)
input int                 InpCooldownAfterLossMin = 20;  // Jeda wajib setelah 1x SL (menit) - anti tangkap pisau jatuh
input int                 InpCooldownAfterWinMin  = 10;  // Jeda wajib setelah TP/Trailing (menit) - anti kejar pucuk

input group "=== 5. Breakeven, Trailing & TP Runner (Pips & Points) ==="
input bool                InpUseBreakeven     = true;    // Pindahkan SL ke Breakeven saat profit tercapai
input double              InpBeTriggerPips    = 105.0;   // Profit minimal (pip) aktivasi BE ($10.50 - anti kena noise!)
input double              InpBeLockPips       = 25.0;    // Kunci profit (pip) saat BE aktif (+$2.50)
input bool                InpUseTrailingStop  = true;    // Trailing On/Off
input double              InpTrailFromPips    = 135.0;   // Trailing From, pip (135 pip = $13.50 - beri ruang ke TP!)
input double              InpTrailDistPips    = 55.0;    // Trailing Distance, pip (kunci minimal +80 pip!)
input double              InpTrailStepPoints  = 5.0;     // Trailing Step, point (minimal geser SL)
input bool                InpUseTpExtension   = true;    // Aktifkan TP Runner (Geser TP maju saat dekat TP)
input double              InpTpExtTriggerPips = 25.0;    // Jarak sisa ke TP (pip) untuk memicu geser TP
input double              InpTpExtStepPips    = 110.0;   // Tambahan jarak TP maju (pip) tiap ekstensi (+$11)
input double              InpTpExtLockPips    = 60.0;    // Tarik SL mengunci profit di belakang harga (pip)
input int                 InpMaxTpExtensions  = 3;       // Maksimal kali geser TP per trade (0 = tanpa batas)

input group "=== 6. Identitas & Tampilan ==="
input ulong               InpMagicNumber      = 20260601;
input string              InpOrderComment     = "GoldAI_MultiRobot";
input bool                InpShowDashboard    = true;
input bool                InpPopupAlert       = true;

//--- Global State
CTrade g_trade;
string g_lastTradedSignalId = "";
string g_lastAlertSignalId  = "";
string g_lastChannelUsed    = "NONE";
string g_lastStatusMsg      = "Menunggu sinyal dari Python...";
ulong  g_lastExtTicket      = 0;
int    g_lastExtCount       = 0;

struct SignalData
{
   bool   valid;
   string signal_id;
   string timestamp_utc;
   long   epoch_utc;
   string symbol;
   string timeframe;
   string decision;
   double buy_confidence;
   double sell_confidence;
   double neutral_confidence;
   double final_confidence;
   int    auto_trade_allowed;
   string blocked_reason;
   string data_source;
   double price;
   double entry;
   double sl;
   double tp1;
   double tp2;
   double tp3;
   double atr;
   double rr_tp2;
   string tech_dir;
   double tech_score;
   string nn_dir;
   double nn_score;
   string fund_dir;
   double fund_score;
   string macro_dir;
   double macro_score;
   string sent_dir;
   double sent_score;
   string vol_dir;
   double vol_score;
   string smc_dir;
   double smc_score;
   string sr_dir;
   double sr_score;
   string audit_dir;
   string summary;
};

SignalData g_sig;

//+------------------------------------------------------------------+
//| Helper: Select best broker order filling mode                    |
//+------------------------------------------------------------------+
ENUM_ORDER_TYPE_FILLING DetectFillingMode()
{
   long filling = SymbolInfoInteger(_Symbol, SYMBOL_FILLING_MODE);
   if((filling & SYMBOL_FILLING_FOK) == SYMBOL_FILLING_FOK)
      return ORDER_FILLING_FOK;
   if((filling & SYMBOL_FILLING_IOC) == SYMBOL_FILLING_IOC)
      return ORDER_FILLING_IOC;
   return ORDER_FILLING_RETURN;
}

//+------------------------------------------------------------------+
//| Lightweight Flat JSON Parsers                                    |
//+------------------------------------------------------------------+
string JsonExtractRaw(const string &json, const string &key)
{
   string pattern = "\"" + key + "\"";
   int pos = StringFind(json, pattern);
   if(pos < 0) return "";
   int colon = StringFind(json, ":", pos + StringLen(pattern));
   if(colon < 0) return "";

   int i = colon + 1;
   int len = StringLen(json);
   while(i < len)
   {
      ushort ch = StringGetCharacter(json, i);
      if(ch != ' ' && ch != '\t' && ch != '\r' && ch != '\n')
         break;
      i++;
   }
   if(i >= len) return "";

   if(StringGetCharacter(json, i) == '\"')
   {
      i++;
      int start = i;
      while(i < len)
      {
         ushort ch = StringGetCharacter(json, i);
         if(ch == '\"' && StringGetCharacter(json, i - 1) != '\\')
            break;
         i++;
      }
      return StringSubstr(json, start, i - start);
   }
   else
   {
      int start = i;
      while(i < len)
      {
         ushort ch = StringGetCharacter(json, i);
         if(ch == ',' || ch == '}' || ch == '\r' || ch == '\n')
            break;
         i++;
      }
      string val = StringSubstr(json, start, i - start);
      StringTrimLeft(val);
      StringTrimRight(val);
      return val;
   }
}

string JsonGetString(const string &json, const string &key, const string defVal = "")
{
   string v = JsonExtractRaw(json, key);
   return (StringLen(v) > 0) ? v : defVal;
}

double JsonGetDouble(const string &json, const string &key, const double defVal = 0.0)
{
   string v = JsonExtractRaw(json, key);
   if(StringLen(v) == 0 || v == "null") return defVal;
   return StringToDouble(v);
}

long JsonGetLong(const string &json, const string &key, const long defVal = 0)
{
   string v = JsonExtractRaw(json, key);
   if(StringLen(v) == 0 || v == "null") return defVal;
   return StringToInteger(v);
}

bool ParseSignalJson(const string &json, SignalData &out)
{
   out.valid = false;
   if(StringLen(json) < 20) return false;

   out.signal_id = JsonGetString(json, "signal_id", "");
   if(StringLen(out.signal_id) == 0) return false;

   out.timestamp_utc      = JsonGetString(json, "timestamp_utc", "");
   out.epoch_utc          = JsonGetLong(json, "epoch_utc", 0);
   out.symbol             = JsonGetString(json, "symbol", _Symbol);
   out.timeframe          = JsonGetString(json, "timeframe", "M15");
   out.decision           = JsonGetString(json, "decision", "WAIT");
   out.buy_confidence     = JsonGetDouble(json, "buy_confidence", 0.0);
   out.sell_confidence    = JsonGetDouble(json, "sell_confidence", 0.0);
   out.neutral_confidence = JsonGetDouble(json, "neutral_confidence", 100.0);
   out.final_confidence   = JsonGetDouble(json, "final_confidence", 0.0);
   out.auto_trade_allowed = (int)JsonGetLong(json, "auto_trade_allowed", 0);
   out.blocked_reason     = JsonGetString(json, "blocked_reason", "");
   out.data_source        = JsonGetString(json, "data_source", "");
   out.price              = JsonGetDouble(json, "price", 0.0);
   out.entry              = JsonGetDouble(json, "entry", 0.0);
   out.sl                 = JsonGetDouble(json, "sl", 0.0);
   out.tp1                = JsonGetDouble(json, "tp1", 0.0);
   out.tp2                = JsonGetDouble(json, "tp2", 0.0);
   out.tp3                = JsonGetDouble(json, "tp3", 0.0);
   out.atr                = JsonGetDouble(json, "atr", 0.0);
   out.rr_tp2             = JsonGetDouble(json, "rr_tp2", 0.0);
   out.tech_dir           = JsonGetString(json, "tech_dir", "NA");
   out.tech_score         = JsonGetDouble(json, "tech_score", 0.0);
   out.nn_dir             = JsonGetString(json, "nn_dir", "NA");
   out.nn_score           = JsonGetDouble(json, "nn_score", 0.0);
   out.fund_dir           = JsonGetString(json, "fund_dir", "NA");
   out.fund_score         = JsonGetDouble(json, "fund_score", 0.0);
   out.macro_dir          = JsonGetString(json, "macro_dir", "NA");
   out.macro_score        = JsonGetDouble(json, "macro_score", 0.0);
   out.sent_dir           = JsonGetString(json, "sent_dir", "NA");
   out.sent_score         = JsonGetDouble(json, "sent_score", 0.0);
   out.vol_dir            = JsonGetString(json, "vol_dir", "NA");
   out.vol_score          = JsonGetDouble(json, "vol_score", 0.0);
   out.smc_dir            = JsonGetString(json, "smc_dir", "NA");
   out.smc_score          = JsonGetDouble(json, "smc_score", 0.0);
   out.sr_dir             = JsonGetString(json, "sr_dir", "NA");
   out.sr_score           = JsonGetDouble(json, "sr_score", 0.0);
   out.audit_dir          = JsonGetString(json, "audit_dir", "NA");
   out.summary            = JsonGetString(json, "summary", "");
   out.valid              = true;
   return true;
}

//+------------------------------------------------------------------+
//| Fetch Signal via HTTP Local Bridge                               |
//+------------------------------------------------------------------+
bool FetchFromHttp(string &jsonOut)
{
   string url = InpBridgeUrl;
   if(StringLen(InpApiKey) > 0)
   {
      string sep = (StringFind(url, "?") >= 0) ? "&" : "?";
      url = url + sep + "api_key=" + InpApiKey;
   }

   char postData[];
   char result[];
   string resultHeaders = "";
   string headers = "Accept: application/json\r\n";

   ResetLastError();
   int code = WebRequest("GET", url, headers, 3000, postData, result, resultHeaders);
   if(code == 200)
   {
      jsonOut = CharArrayToString(result, 0, WHOLE_ARRAY, CP_UTF8);
      return true;
   }
   return false;
}

//+------------------------------------------------------------------+
//| Fetch Signal via MT5 Common\Files JSON                           |
//+------------------------------------------------------------------+
bool FetchFromCommonFile(string &jsonOut)
{
   int handle = FileOpen(InpCommonFileName, FILE_READ | FILE_BIN | FILE_COMMON | FILE_SHARE_READ | FILE_SHARE_WRITE);
   if(handle == INVALID_HANDLE)
      return false;

   ulong size = FileSize(handle);
   if(size == 0 || size > 65536)
   {
      FileClose(handle);
      return false;
   }

   uchar buffer[];
   ArrayResize(buffer, (int)size);
   uint readBytes = FileReadArray(handle, buffer, 0, (int)size);
   FileClose(handle);
   if(readBytes == 0) return false;

   jsonOut = CharArrayToString(buffer, 0, WHOLE_ARRAY, CP_UTF8);
   return true;
}

//+------------------------------------------------------------------+
//| Send Execution Report Back to Python Bridge (Best Effort)        |
//+------------------------------------------------------------------+
void ReportExecutionToBridge(const string signalId, const string status, const ulong ticket,
                             const string action, const double vol, const double fillPrice,
                             const double sl, const double tp, const string msg)
{
   if(InpBridgeSource == BRIDGE_COMMON_FILE_ONLY) return;

   string url = InpExecutionUrl;
   if(StringLen(InpApiKey) > 0)
   {
      string sep = (StringFind(url, "?") >= 0) ? "&" : "?";
      url = url + sep + "api_key=" + InpApiKey;
   }

   string body = StringFormat(
      "{\"signal_id\":\"%s\",\"status\":\"%s\",\"ticket\":%I64u,\"action\":\"%s\",\"volume\":%.2f,\"fill_price\":%.2f,\"sl\":%.2f,\"tp\":%.2f,\"message\":\"%s\"}",
      signalId, status, ticket, action, vol, fillPrice, sl, tp, msg
   );

   char postData[];
   StringToCharArray(body, postData, 0, StringLen(body), CP_UTF8);
   char result[];
   string resHeaders = "";
   string headers = "Content-Type: application/json\r\n";

   WebRequest("POST", url, headers, 2000, postData, result, resHeaders);
}

//+------------------------------------------------------------------+
//| Risk & Portfolio Checks                                          |
//+------------------------------------------------------------------+
int CountOpenPositions(int &buyCount, int &sellCount)
{
   buyCount = 0;
   sellCount = 0;
   int total = PositionsTotal();
   for(int i = 0; i < total; i++)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
      if((ulong)PositionGetInteger(POSITION_MAGIC) != InpMagicNumber) continue;

      long ptype = PositionGetInteger(POSITION_TYPE);
      if(ptype == POSITION_TYPE_BUY) buyCount++;
      if(ptype == POSITION_TYPE_SELL) sellCount++;
   }
   return buyCount + sellCount;
}

double GetTodayProfitLoss()
{
   MqlDateTime dt;
   TimeToStruct(TimeCurrent(), dt);
   dt.hour = 0; dt.min = 0; dt.sec = 0;
   datetime dayStart = StructToTime(dt);

   double realized = 0.0;
   if(HistorySelect(dayStart, TimeCurrent()))
   {
      int deals = HistoryDealsTotal();
      for(int i = 0; i < deals; i++)
      {
         ulong dealTicket = HistoryDealGetTicket(i);
         if(dealTicket == 0) continue;
         if((ulong)HistoryDealGetInteger(dealTicket, DEAL_MAGIC) != InpMagicNumber) continue;
         realized += HistoryDealGetDouble(dealTicket, DEAL_PROFIT)
                   + HistoryDealGetDouble(dealTicket, DEAL_SWAP)
                   + HistoryDealGetDouble(dealTicket, DEAL_COMMISSION);
      }
   }

   double floating = 0.0;
   for(int i = 0; i < PositionsTotal(); i++)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
      if((ulong)PositionGetInteger(POSITION_MAGIC) != InpMagicNumber) continue;
      floating += PositionGetDouble(POSITION_PROFIT) + PositionGetDouble(POSITION_SWAP);
   }
   return realized + floating;
}

bool IsConsecutiveLossCooldown(int &remainMinutes)
{
   remainMinutes = 0;
   if(InpMaxConsecLosses <= 0 || InpLossCooldownMin <= 0) return false;

   datetime lookback = TimeCurrent() - (datetime)(86400 * 3);
   if(!HistorySelect(lookback, TimeCurrent())) return false;

   int total = HistoryDealsTotal();
   int consecLosses = 0;
   datetime lastLossTime = 0;

   for(int i = total - 1; i >= 0; i--)
   {
      ulong dealTicket = HistoryDealGetTicket(i);
      if(dealTicket == 0) continue;
      if((ulong)HistoryDealGetInteger(dealTicket, DEAL_MAGIC) != InpMagicNumber) continue;
      long entry = HistoryDealGetInteger(dealTicket, DEAL_ENTRY);
      if(entry != DEAL_ENTRY_OUT && entry != DEAL_ENTRY_INOUT) continue;

      double pnl = HistoryDealGetDouble(dealTicket, DEAL_PROFIT)
                 + HistoryDealGetDouble(dealTicket, DEAL_SWAP)
                 + HistoryDealGetDouble(dealTicket, DEAL_COMMISSION);
      if(pnl < 0.0)
      {
         consecLosses++;
         if(lastLossTime == 0)
            lastLossTime = (datetime)HistoryDealGetInteger(dealTicket, DEAL_TIME);
      }
      else
      {
         break;
      }
   }

   if(consecLosses >= InpMaxConsecLosses && lastLossTime > 0)
   {
      long elapsedSec = (long)(TimeCurrent() - lastLossTime);
      long coolSec    = (long)InpLossCooldownMin * 60;
      if(elapsedSec < coolSec)
      {
         remainMinutes = (int)MathCeil((coolSec - elapsedSec) / 60.0);
         return true;
      }
   }
   return false;
}

bool IsPostCloseCooldown(int &remainMinutes, bool &wasLoss, datetime &lastCloseTime)
{
   remainMinutes = 0;
   wasLoss = false;
   lastCloseTime = 0;

   datetime lookback = TimeCurrent() - (datetime)(86400 * 3);
   if(!HistorySelect(lookback, TimeCurrent())) return false;

   int total = HistoryDealsTotal();
   for(int i = total - 1; i >= 0; i--)
   {
      ulong dealTicket = HistoryDealGetTicket(i);
      if(dealTicket == 0) continue;
      if((ulong)HistoryDealGetInteger(dealTicket, DEAL_MAGIC) != InpMagicNumber) continue;
      long entry = HistoryDealGetInteger(dealTicket, DEAL_ENTRY);
      if(entry != DEAL_ENTRY_OUT && entry != DEAL_ENTRY_INOUT) continue;

      lastCloseTime = (datetime)HistoryDealGetInteger(dealTicket, DEAL_TIME);
      double pnl = HistoryDealGetDouble(dealTicket, DEAL_PROFIT)
                 + HistoryDealGetDouble(dealTicket, DEAL_SWAP)
                 + HistoryDealGetDouble(dealTicket, DEAL_COMMISSION);
      wasLoss = (pnl < 0.0);

      int coolMin = wasLoss ? InpCooldownAfterLossMin : InpCooldownAfterWinMin;
      if(coolMin <= 0) return false;

      long elapsedSec = (long)(TimeCurrent() - lastCloseTime);
      long coolSec    = (long)coolMin * 60;
      if(elapsedSec >= 0 && elapsedSec < coolSec)
      {
         remainMinutes = (int)MathCeil((coolSec - elapsedSec) / 60.0);
         return true;
      }
      return false;
   }
   return false;
}

double CalculateLotSize(const double slDistancePrice)
{
   double minLot  = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   double maxLot  = MathMin(SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX), InpMaxLot);
   double lotStep = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   if(lotStep <= 0.0) lotStep = 0.01;

   double balance = AccountInfoDouble(ACCOUNT_BALANCE);
   double rawLot  = InpFixedLot;

   if(InpLotMode == LOT_DYNAMIC_RISK_PCT && slDistancePrice > 0.0)
   {
      double riskMoney = balance * (InpRiskPercent / 100.0);
      double tickValue = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_VALUE);
      double tickSize  = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
      if(tickValue > 0.0 && tickSize > 0.0)
      {
         double lossPerLot = (slDistancePrice / tickSize) * tickValue;
         if(lossPerLot > 0.0)
            rawLot = riskMoney / lossPerLot;
      }
   }
   else if(InpLotMode == LOT_DYNAMIC_BALANCE_STEP)
   {
      if(InpBalancePerStep > 0.0 && InpLotPerStep > 0.0)
      {
         double units = MathFloor(balance / InpBalancePerStep);
         rawLot = MathMax(1.0, units) * InpLotPerStep;
      }
   }

   double steps = MathFloor(rawLot / lotStep);
   double normLot = steps * lotStep;
   normLot = MathMax(minLot, MathMin(maxLot, normLot));
   return NormalizeDouble(normLot, 2);
}

void CloseOppositePositions(const string incomingDecision)
{
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
      if((ulong)PositionGetInteger(POSITION_MAGIC) != InpMagicNumber) continue;

      long ptype = PositionGetInteger(POSITION_TYPE);
      if(incomingDecision == "BUY" && ptype == POSITION_TYPE_SELL)
         g_trade.PositionClose(ticket);
      if(incomingDecision == "SELL" && ptype == POSITION_TYPE_BUY)
         g_trade.PositionClose(ticket);
   }
}

//+------------------------------------------------------------------+
//| Helper: Pip Size (XAUUSD 2-digit -> 1 pip = 10 pts = $0.10)      |
//+------------------------------------------------------------------+
double GetPipSize()
{
   double point  = SymbolInfoDouble(_Symbol, SYMBOL_POINT);
   int    digits = (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);
   // 2-digit Gold (3628.76 -> point=0.01) or 3/5-digit FX -> 1 pip = 10 points
   if(digits == 2 || digits == 3 || digits == 5)
      return point * 10.0;
   return point;
}

bool IsWithinTradingHours()
{
   if(!InpUseSessionFilter) return true;
   MqlDateTime dt;
   TimeToStruct(TimeCurrent(), dt);
   int h = dt.hour;
   if(InpStartHour <= InpFinishHour)
      return (h >= InpStartHour && h < InpFinishHour);
   // Overnight window (e.g., 15:00 -> 11:00 next day)
   return (h >= InpStartHour || h < InpFinishHour);
}

//+------------------------------------------------------------------+
//| Active Position Management: BE, Trailing Stop & TP Runner        |
//+------------------------------------------------------------------+
void ManageOpenPositions()
{
   if(!InpUseBreakeven && !InpUseTrailingStop && !InpUseTpExtension) return;

   double point       = SymbolInfoDouble(_Symbol, SYMBOL_POINT);
   double pipSize     = GetPipSize();
   int    digits      = (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);
   double bid         = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   double ask         = SymbolInfoDouble(_Symbol, SYMBOL_ASK);
   double minStep     = MathMax(1.0, InpTrailStepPoints) * point;
   double brokerStop  = MathMax(15.0, (double)SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL) + 5.0) * point;

   for(int i = 0; i < PositionsTotal(); i++)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
      if((ulong)PositionGetInteger(POSITION_MAGIC) != InpMagicNumber) continue;

      long   ptype = PositionGetInteger(POSITION_TYPE);
      double openP = PositionGetDouble(POSITION_PRICE_OPEN);
      double curSL = PositionGetDouble(POSITION_SL);
      double curTP = PositionGetDouble(POSITION_TP);
      double newSL = curSL;
      double newTP = curTP;
      bool   tpExtended = false;

      if(ticket != g_lastExtTicket)
      {
         g_lastExtTicket = ticket;
         g_lastExtCount  = 0;
      }

      if(ptype == POSITION_TYPE_BUY)
      {
         double profitPips = (bid - openP) / pipSize;
         if(InpUseBreakeven && profitPips >= InpBeTriggerPips)
         {
            double beSL = NormalizeDouble(openP + InpBeLockPips * pipSize, digits);
            if(curSL == 0.0 || beSL > curSL)
               newSL = beSL;
         }
         if(InpUseTrailingStop && profitPips >= InpTrailFromPips)
         {
            double trailSL = NormalizeDouble(bid - InpTrailDistPips * pipSize, digits);
            if(trailSL > newSL)
               newSL = trailSL;
         }

         // Dynamic TP Runner: extend TP further & lock profit tighter with SL
         if(InpUseTpExtension && curTP > openP && bid > openP &&
            (InpMaxTpExtensions == 0 || g_lastExtCount < InpMaxTpExtensions))
         {
            double distToTpPips = (curTP - bid) / pipSize;
            if(distToTpPips <= InpTpExtTriggerPips)
            {
               double candidateTP = NormalizeDouble(curTP + InpTpExtStepPips * pipSize, digits);
               double lockSL      = NormalizeDouble(bid - InpTpExtLockPips * pipSize, digits);
               double minProfitSL = NormalizeDouble(openP + 10.0 * pipSize, digits);
               if(lockSL < minProfitSL) lockSL = minProfitSL;
               if(lockSL < bid - brokerStop && lockSL > newSL)
                  newSL = lockSL;
               if(candidateTP > bid + brokerStop)
               {
                  newTP      = candidateTP;
                  tpExtended = true;
               }
            }
         }

         bool slChanged = (newSL > curSL + minStep && newSL < bid - brokerStop);
         if(tpExtended || slChanged)
         {
            double finalSL = slChanged ? newSL : curSL;
            double finalTP = tpExtended ? newTP : curTP;
            if(g_trade.PositionModify(ticket, finalSL, finalTP))
            {
               if(tpExtended)
               {
                  g_lastExtCount++;
                  g_lastStatusMsg = StringFormat("TP RUNNER #%d: TP->%.2f | SL kunci->%.2f", g_lastExtCount, finalTP, finalSL);
                  Print(g_lastStatusMsg);
               }
            }
         }
      }
      else if(ptype == POSITION_TYPE_SELL)
      {
         double profitPips = (openP - ask) / pipSize;
         if(InpUseBreakeven && profitPips >= InpBeTriggerPips)
         {
            double beSL = NormalizeDouble(openP - InpBeLockPips * pipSize, digits);
            if(curSL == 0.0 || beSL < curSL)
               newSL = beSL;
         }
         if(InpUseTrailingStop && profitPips >= InpTrailFromPips)
         {
            double trailSL = NormalizeDouble(ask + InpTrailDistPips * pipSize, digits);
            if(newSL == 0.0 || trailSL < newSL)
               newSL = trailSL;
         }

         // Dynamic TP Runner: extend TP further down & lock profit tighter with SL
         if(InpUseTpExtension && curTP > 0.0 && curTP < openP && ask < openP &&
            (InpMaxTpExtensions == 0 || g_lastExtCount < InpMaxTpExtensions))
         {
            double distToTpPips = (ask - curTP) / pipSize;
            if(distToTpPips <= InpTpExtTriggerPips)
            {
               double candidateTP = NormalizeDouble(curTP - InpTpExtStepPips * pipSize, digits);
               double lockSL      = NormalizeDouble(ask + InpTpExtLockPips * pipSize, digits);
               double minProfitSL = NormalizeDouble(openP - 10.0 * pipSize, digits);
               if(lockSL > minProfitSL) lockSL = minProfitSL;
               if(lockSL > ask + brokerStop && (newSL == 0.0 || lockSL < newSL))
                  newSL = lockSL;
               if(candidateTP > 0.0 && candidateTP < ask - brokerStop)
               {
                  newTP      = candidateTP;
                  tpExtended = true;
               }
            }
         }

         bool slChanged = ((curSL == 0.0 || newSL < curSL - minStep) && newSL > ask + brokerStop);
         if(tpExtended || slChanged)
         {
            double finalSL = slChanged ? newSL : curSL;
            double finalTP = tpExtended ? newTP : curTP;
            if(g_trade.PositionModify(ticket, finalSL, finalTP))
            {
               if(tpExtended)
               {
                  g_lastExtCount++;
                  g_lastStatusMsg = StringFormat("TP RUNNER #%d: TP->%.2f | SL kunci->%.2f", g_lastExtCount, finalTP, finalSL);
                  Print(g_lastStatusMsg);
               }
            }
         }
      }
   }
}

//+------------------------------------------------------------------+
//| Execute Trade Based on Verified Multi-Robot Signal               |
//+------------------------------------------------------------------+
void ProcessSignalExecution()
{
   if(!g_sig.valid) return;

   // Alert once per new actionable signal
   if(InpPopupAlert && g_sig.signal_id != g_lastAlertSignalId &&
      (g_sig.decision == "BUY" || g_sig.decision == "SELL"))
   {
      g_lastAlertSignalId = g_sig.signal_id;
      Alert(StringFormat("GoldAI %s %s | Keyakinan: %.1f%% | Entry: %.2f | SL: %.2f | TP2: %.2f",
                         g_sig.symbol, g_sig.decision, g_sig.final_confidence,
                         g_sig.entry, g_sig.sl, g_sig.tp2));
   }

   if(InpExecutionMode == MODE_SIGNAL_ONLY)
   {
      g_lastStatusMsg = "Mode Signal-Only (Auto-Trade nonaktif)";
      return;
   }

   if(g_sig.signal_id == g_lastTradedSignalId)
   {
      g_lastStatusMsg = "Sinyal " + g_sig.signal_id + " sudah diproses";
      return;
   }

   if(g_sig.decision != "BUY" && g_sig.decision != "SELL")
   {
      g_lastStatusMsg = "Keputusan WAIT - menunggu peluang lebih kuat";
      return;
   }

   // Direction & trading-hours filters
   if(InpOnlyBuy && g_sig.decision != "BUY")
   {
      g_lastStatusMsg = "Filter Only BUY aktif - sinyal SELL dilewati";
      return;
   }
   if(InpOnlySell && g_sig.decision != "SELL")
   {
      g_lastStatusMsg = "Filter Only SELL aktif - sinyal BUY dilewati";
      return;
   }
   if(!IsWithinTradingHours())
   {
      g_lastStatusMsg = StringFormat("Di luar jam trading (%02d:00-%02d:00 broker)", InpStartHour, InpFinishHour);
      return;
   }

   // Freshness check
   long nowUtc = (long)TimeGMT();
   if(g_sig.epoch_utc > 0 && (nowUtc - g_sig.epoch_utc) > InpMaxSignalAgeSec)
   {
      g_lastStatusMsg = "Sinyal kadaluarsa (> " + IntegerToString(InpMaxSignalAgeSec) + "s)";
      return;
   }

   // Python safety gate (News Blackout / Session Rollover / Min R:R)
   if(InpRespectPyGate && g_sig.auto_trade_allowed == 0)
   {
      g_lastStatusMsg = "Ditahan Python: " + g_sig.blocked_reason;
      return;
   }

   // Confidence threshold check
   if(g_sig.final_confidence < InpMinConfidence)
   {
      g_lastStatusMsg = StringFormat("Keyakinan %.1f%% < batas %.1f%%", g_sig.final_confidence, InpMinConfidence);
      return;
   }

   // Spread guard
   long spreadPts = SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);
   if(spreadPts > InpMaxSpreadPoints)
   {
      g_lastStatusMsg = StringFormat("Spread tinggi (%d > %d pts)", spreadPts, InpMaxSpreadPoints);
      return;
   }

   // Daily drawdown guard
   double balance = AccountInfoDouble(ACCOUNT_BALANCE);
   double todayPnL = GetTodayProfitLoss();
   double maxLossMoney = balance * (InpMaxDailyLossPct / 100.0);
   if(todayPnL <= -maxLossMoney)
   {
      g_lastStatusMsg = StringFormat("Batas Rugi Harian tercapai (%.2f)", todayPnL);
      return;
   }

   // Consecutive-loss Circuit Breaker (prevents repeated counter-trend losses!)
   int coolRemainMin = 0;
   if(IsConsecutiveLossCooldown(coolRemainMin))
   {
      g_lastStatusMsg = StringFormat("CIRCUIT BREAKER: %d loss beruntun - jeda %d menit",
                                     InpMaxConsecLosses, coolRemainMin);
      return;
   }

   // Post-Close Cooldown & Stale Pre-Close Signal Guard (prevents 1-second revenge re-entry!)
   int postCoolMin = 0;
   bool postWasLoss = false;
   datetime lastCloseServerTime = 0;
   if(IsPostCloseCooldown(postCoolMin, postWasLoss, lastCloseServerTime))
   {
      if(postWasLoss)
         g_lastStatusMsg = StringFormat("Jeda pasca-SL (anti pisau jatuh): %d menit lagi", postCoolMin);
      else
         g_lastStatusMsg = StringFormat("Jeda pasca-TP/Trail (tunggu pullback): %d menit lagi", postCoolMin);
      return;
   }
   if(lastCloseServerTime > 0 && g_sig.epoch_utc > 0)
   {
      long brokerOffsetSec = (long)TimeCurrent() - (long)TimeGMT();
      long lastCloseUtc    = (long)lastCloseServerTime - brokerOffsetSec;
      if(g_sig.epoch_utc <= lastCloseUtc)
      {
         g_lastStatusMsg = "Menunggu analisa baru pasca-penutupan posisi...";
         return;
      }
   }

   if(InpCloseOnOpposite)
      CloseOppositePositions(g_sig.decision);

   int buys = 0, sells = 0;
   int totalOpen = CountOpenPositions(buys, sells);
   if(totalOpen >= InpMaxOpenPositions)
   {
      g_lastStatusMsg = StringFormat("Posisi aktif penuh (%d/%d)", totalOpen, InpMaxOpenPositions);
      return;
   }

   int    digits  = (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);
   double ask     = SymbolInfoDouble(_Symbol, SYMBOL_ASK);
   double bid     = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   double pipSize = GetPipSize();
   double sl      = 0.0;
   double tp      = 0.0;

   if(InpSlTpMode == SLTP_FIXED_PIPS)
   {
      // Wide breathing SL/TP directly in Gold pips (1 pip = $0.10 = 10 pts)
      double slOffset = InpStopLossPips * pipSize;
      double tpOffset = InpTakeProfitPips * pipSize;
      if(g_sig.decision == "BUY")
      {
         sl = (InpStopLossPips > 0.0) ? NormalizeDouble(ask - slOffset, digits) : 0.0;
         tp = (InpTakeProfitPips > 0.0) ? NormalizeDouble(ask + tpOffset, digits) : 0.0;
      }
      else
      {
         sl = (InpStopLossPips > 0.0) ? NormalizeDouble(bid + slOffset, digits) : 0.0;
         tp = (InpTakeProfitPips > 0.0) ? NormalizeDouble(bid - tpOffset, digits) : 0.0;
      }
   }
   else
   {
      // Dynamic ATR + Swing Structure levels computed by Python
      double chosenTP = g_sig.tp2;
      if(InpTpTarget == TP_TARGET_1) chosenTP = g_sig.tp1;
      else if(InpTpTarget == TP_TARGET_3) chosenTP = g_sig.tp3;
      sl = NormalizeDouble(g_sig.sl, digits);
      tp = NormalizeDouble(chosenTP, digits);
   }

   // Sanity check SL & TP sides relative to live broker quote
   double slDist = 0.0;
   if(g_sig.decision == "BUY")
   {
      if(sl <= 0.0 || sl >= ask || tp <= ask)
      {
         g_lastStatusMsg = "Level SL/TP tidak valid terhadap harga Ask live";
         return;
      }
      slDist = ask - sl;
   }
   else
   {
      if(sl <= 0.0 || sl <= bid || tp >= bid)
      {
         g_lastStatusMsg = "Level SL/TP tidak valid terhadap harga Bid live";
         return;
      }
      slDist = bid > 0 ? (sl - bid) : 0.0;
   }

   double lot = CalculateLotSize(slDist);
   string comment = InpOrderComment + "|" + IntegerToString((int)MathRound(g_sig.final_confidence)) + "%";

   bool ok = false;
   if(g_sig.decision == "BUY")
      ok = g_trade.Buy(lot, _Symbol, ask, sl, tp, comment);
   else
      ok = g_trade.Sell(lot, _Symbol, bid, sl, tp, comment);

   if(ok && (g_trade.ResultRetcode() == TRADE_RETCODE_DONE || g_trade.ResultRetcode() == TRADE_RETCODE_PLACED))
   {
      g_lastTradedSignalId = g_sig.signal_id;
      ulong ticket = g_trade.ResultOrder();
      double fillP = g_trade.ResultPrice();
      g_lastStatusMsg = StringFormat("TEREKSEKUSI %s %.2f lot @ %.2f (#%I64u)", g_sig.decision, lot, fillP, ticket);
      ReportExecutionToBridge(g_sig.signal_id, "EXECUTED", ticket, g_sig.decision, lot, fillP, sl, tp, "OK");
   }
   else
   {
      string errMsg = StringFormat("Order gagal retcode=%u (%s)", g_trade.ResultRetcode(), g_trade.ResultRetcodeDescription());
      g_lastStatusMsg = errMsg;
      ReportExecutionToBridge(g_sig.signal_id, "FAILED", 0, g_sig.decision, lot, 0.0, sl, tp, errMsg);
   }
}

//+------------------------------------------------------------------+
//| On-Chart Institutional HUD Dashboard                             |
//+------------------------------------------------------------------+
void SetHudLabel(const string name, const string text, const int x, const int y,
                 const color clr, const int fontSize = 9, const bool bold = false)
{
   if(ObjectFind(0, name) < 0)
      ObjectCreate(0, name, OBJ_LABEL, 0, 0, 0);
   ObjectSetInteger(0, name, OBJPROP_CORNER, CORNER_LEFT_UPPER);
   ObjectSetInteger(0, name, OBJPROP_XDISTANCE, x);
   ObjectSetInteger(0, name, OBJPROP_YDISTANCE, y);
   ObjectSetString(0, name, OBJPROP_FONT, bold ? "Consolas Bold" : "Consolas");
   ObjectSetInteger(0, name, OBJPROP_FONTSIZE, fontSize);
   ObjectSetInteger(0, name, OBJPROP_COLOR, clr);
   ObjectSetString(0, name, OBJPROP_TEXT, text);
}

void DrawDashboard()
{
   if(!InpShowDashboard) return;

   string bg = "GOLDAI_HUD_BG";
   if(ObjectFind(0, bg) < 0)
      ObjectCreate(0, bg, OBJ_RECTANGLE_LABEL, 0, 0, 0);
   ObjectSetInteger(0, bg, OBJPROP_CORNER, CORNER_LEFT_UPPER);
   ObjectSetInteger(0, bg, OBJPROP_XDISTANCE, 12);
   ObjectSetInteger(0, bg, OBJPROP_YDISTANCE, 24);
   ObjectSetInteger(0, bg, OBJPROP_XSIZE, 436);
   ObjectSetInteger(0, bg, OBJPROP_YSIZE, 344);
   ObjectSetInteger(0, bg, OBJPROP_BGCOLOR, C'18,22,30');
   ObjectSetInteger(0, bg, OBJPROP_BORDER_COLOR, C'212,175,55');
   ObjectSetInteger(0, bg, OBJPROP_BORDER_TYPE, BORDER_FLAT);

   int x = 24;
   int y = 34;
   int step = 18;

   SetHudLabel("GOLDAI_TITLE", "GOLD AI MULTI-ROBOT + NEURAL NETWORK", x, y, C'245,205,75', 10, true);
   y += 22;

   string modeStr = (InpExecutionMode == MODE_AUTO_TRADE) ? "AUTO-TRADE" : "SIGNAL-ONLY";
   SetHudLabel("GOLDAI_META", StringFormat("Mode: %s | Bridge: %s | Spread: %d pts",
               modeStr, g_lastChannelUsed, (int)SymbolInfoInteger(_Symbol, SYMBOL_SPREAD)), x, y, C'175,185,200', 8);
   y += step;

   if(!g_sig.valid)
   {
      SetHudLabel("GOLDAI_DEC", "Menunggu sinyal dari Python (jalankan main.py run)...", x, y + 10, clrOrange, 9, true);
      return;
   }

   color decClr = clrGold;
   if(g_sig.decision == "BUY") decClr = clrLime;
   else if(g_sig.decision == "SELL") decClr = clrTomato;

   SetHudLabel("GOLDAI_DEC", StringFormat("SINYAL: %s  |  KEYAKINAN: %.1f%%", g_sig.decision, g_sig.final_confidence), x, y, decClr, 11, true);
   y += 22;

   SetHudLabel("GOLDAI_PROBS", StringFormat("BUY: %.1f%%   SELL: %.1f%%   WAIT: %.1f%%",
               g_sig.buy_confidence, g_sig.sell_confidence, g_sig.neutral_confidence), x, y, clrWhite, 9);
   y += step;

   SetHudLabel("GOLDAI_LVLS1", StringFormat("Entry: %.2f  |  SL: %.2f  |  ATR: %.2f",
               g_sig.entry, g_sig.sl, g_sig.atr), x, y, C'210,220,235', 9);
   y += step;

   SetHudLabel("GOLDAI_LVLS2", StringFormat("TP1: %.2f | TP2: %.2f | TP3: %.2f (RR 1:%.1f)",
               g_sig.tp1, g_sig.tp2, g_sig.tp3, g_sig.rr_tp2), x, y, C'130,230,175', 9);
   y += 22;

   SetHudLabel("GOLDAI_R_HDR", "--- SKOR 9 ROBOT ANALISA ---", x, y, C'212,175,55', 8, true);
   y += step;
   SetHudLabel("GOLDAI_R1", StringFormat("Teknikal (MTF): %-4s (%+5.1f) | S/R Sniper  : %-4s (%+5.1f)",
               g_sig.tech_dir, g_sig.tech_score, g_sig.sr_dir, g_sig.sr_score), x, y, clrWhite, 8);
   y += step;
   SetHudLabel("GOLDAI_R2", StringFormat("AI Ensemble   : %-4s (%+5.1f) | SMC Liquid  : %-4s (%+5.1f)",
               g_sig.nn_dir, g_sig.nn_score, g_sig.smc_dir, g_sig.smc_score), x, y, clrWhite, 8);
   y += step;
   SetHudLabel("GOLDAI_R3", StringFormat("Fundamental   : %-4s (%+5.1f) | Intermarket : %-4s (%+5.1f)",
               g_sig.fund_dir, g_sig.fund_score, g_sig.macro_dir, g_sig.macro_score), x, y, clrWhite, 8);
   y += step;
   SetHudLabel("GOLDAI_R4", StringFormat("Sentimen      : %-4s (%+5.1f) | Vol & Sesi  : %-4s (%+5.1f)",
               g_sig.sent_dir, g_sig.sent_score, g_sig.vol_dir, g_sig.vol_score), x, y, clrWhite, 8);
   y += step;
   double estSlDist = (InpSlTpMode == SLTP_FIXED_PIPS) ? (InpStopLossPips * GetPipSize()) : MathAbs(g_sig.entry - g_sig.sl);
   double nextLot = CalculateLotSize(estSlDist);
   SetHudLabel("GOLDAI_R5", StringFormat("Auditor Coach : %-4s (AUDIT) | Lot Dinamis : %.2f lot",
               g_sig.audit_dir, nextLot), x, y, C'140,225,255', 8);
   y += 22;

   double todayPnL = GetTodayProfitLoss();
   color pnlClr = (todayPnL >= 0.0) ? clrLime : clrTomato;
   SetHudLabel("GOLDAI_PNL", StringFormat("P&L Hari Ini: %+.2f | ID: %s", todayPnL, g_sig.signal_id), x, y, pnlClr, 8);
   y += step;

   SetHudLabel("GOLDAI_STAT", "Status: " + StringSubstr(g_lastStatusMsg, 0, 56), x, y, C'190,200,215', 8);
}

void ClearDashboard()
{
   int total = ObjectsTotal(0, 0, -1);
   for(int i = total - 1; i >= 0; i--)
   {
      string name = ObjectName(0, i, 0, -1);
      if(StringFind(name, "GOLDAI_") == 0)
         ObjectDelete(0, name);
   }
}

//+------------------------------------------------------------------+
//| Poll Python Signal & Trigger Execution                           |
//+------------------------------------------------------------------+
void PollSignal()
{
   string json = "";
   bool ok = false;

   if(InpBridgeSource == BRIDGE_HTTP_ONLY)
   {
      ok = FetchFromHttp(json);
      if(ok) g_lastChannelUsed = "HTTP";
   }
   else if(InpBridgeSource == BRIDGE_COMMON_FILE_ONLY)
   {
      ok = FetchFromCommonFile(json);
      if(ok) g_lastChannelUsed = "FILE";
   }
   else
   {
      ok = FetchFromHttp(json);
      if(ok)
      {
         g_lastChannelUsed = "HTTP";
      }
      else
      {
         ok = FetchFromCommonFile(json);
         if(ok) g_lastChannelUsed = "FILE";
      }
   }

   if(!ok)
   {
      g_lastChannelUsed = "OFFLINE";
      g_lastStatusMsg = "Bridge tidak terjangkau (jalankan main.py run)";
      DrawDashboard();
      return;
   }

   SignalData parsed;
   if(ParseSignalJson(json, parsed))
   {
      g_sig = parsed;
      ProcessSignalExecution();
   }
   else
   {
      g_lastStatusMsg = "Format JSON sinyal tidak valid";
   }

   DrawDashboard();
}

//+------------------------------------------------------------------+
//| Expert Lifecycle Functions                                       |
//+------------------------------------------------------------------+
int OnInit()
{
   g_trade.SetExpertMagicNumber(InpMagicNumber);
   g_trade.SetTypeFilling(DetectFillingMode());
   g_trade.SetDeviationInPoints(30);

   g_sig.valid = false;
   EventSetTimer(MathMax(2, InpPollSeconds));
   PollSignal();

   Print("GoldAI_MasterBridge_EA initialized on ", _Symbol, " | Magic: ", InpMagicNumber);
   return INIT_SUCCEEDED;
}

void OnDeinit(const int reason)
{
   EventKillTimer();
   ClearDashboard();
}

void OnTimer()
{
   PollSignal();
}

void OnTick()
{
   ManageOpenPositions();
}
//+------------------------------------------------------------------+
