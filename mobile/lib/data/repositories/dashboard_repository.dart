import 'dart:convert';
import 'package:http/http.dart' as http;
import '../../core/network/api_config.dart';
import '../../core/network/network_manager.dart';
import '../models/dashboard_data_model.dart';
import '../models/paper_trading_api_models.dart';
import '../models/scan_result_model.dart';
import 'paper_trading_repository.dart';
import 'scanner_repository.dart';

class DashboardPaperAccountLabels {
  final String paperEquityLabel;
  final String paperAvailableCashLabel;
  final String paperUsedMarginLabel;
  final String paperPnlLabel;
  final String paperOpenPositionsLabel;

  const DashboardPaperAccountLabels({
    this.paperEquityLabel = 'UNAVAILABLE',
    this.paperAvailableCashLabel = 'UNAVAILABLE',
    this.paperUsedMarginLabel = 'UNAVAILABLE',
    this.paperPnlLabel = 'UNAVAILABLE',
    this.paperOpenPositionsLabel = 'UNAVAILABLE',
  });
}

class DashboardRepository {
  final ScannerRepository _scannerRepository;
  final PaperTradingRepository _paperTradingRepository;

  DashboardRepository({
    ScannerRepository? scannerRepository,
    PaperTradingRepository? paperTradingRepository,
  }) : _scannerRepository = scannerRepository ?? ScannerRepository(),
       _paperTradingRepository =
           paperTradingRepository ?? PaperTradingRepository();

  Future<String> checkServerHealth() async {
    final isHealthy = await NetworkManager.instance.checkServerHealth();
    if (isHealthy) return 'ONLINE';
    for (int attempt = 1; attempt <= 2; attempt++) {
      try {
        final response = await http
            .get(
              Uri.parse('${ApiConfig.baseUrl}/health'),
              headers: ApiConfig.defaultHeaders(),
            )
            .timeout(const Duration(seconds: ApiConfig.healthTimeoutSeconds));

        if (response.statusCode == 200) {
          return 'ONLINE';
        }
      } catch (_) {
        if (attempt == 1) {
          await ApiConfig.autoDiscoverReachableServer();
        }
      }
    }
    return 'OFFLINE';
  }

  String getMarketStatus() {
    final nmStatus = NetworkManager.instance.marketStatus;
    if (nmStatus.isNotEmpty && nmStatus != 'UNKNOWN') {
      return nmStatus;
    }
    final now = DateTime.now();
    final ist = now.toUtc().add(const Duration(hours: 5, minutes: 30));

    if (ist.weekday == DateTime.saturday || ist.weekday == DateTime.sunday) {
      return 'CLOSED (Weekend)';
    }

    final timeInMinutes = ist.hour * 60 + ist.minute;
    final preOpenStart = 9 * 60; // 09:00 IST
    final marketOpen = 9 * 60 + 15; // 09:15 IST
    final marketClose = 15 * 60 + 30; // 15:30 IST

    if (timeInMinutes >= preOpenStart && timeInMinutes < marketOpen) {
      return 'PRE-OPEN';
    } else if (timeInMinutes >= marketOpen && timeInMinutes < marketClose) {
      return 'OPEN';
    } else {
      return 'CLOSED';
    }
  }

  static String buildProviderStatusLabel({
    required String provider,
    required String providerHealth,
    required bool fallbackUsed,
    required bool paytmAuthenticated,
  }) {
    final p = provider.trim().toUpperCase();
    final h = providerHealth.trim().toUpperCase();
    final healthSuffix = (h.isNotEmpty && h != 'UNKNOWN') ? ' ($h)' : '';

    if (p.contains('PAYTM')) {
      if (paytmAuthenticated) {
        return fallbackUsed
            ? 'Provider: Paytm Money (Fallback Active)'
            : 'Broker: Paytm Money (Authenticated)';
      }
      return fallbackUsed
          ? 'Broker: Paytm Unauthenticated (Fallback Active)'
          : 'Broker: Paytm Unauthenticated';
    }
    if (p.contains('ANGEL')) {
      return fallbackUsed
          ? 'Provider: Angel One (Fallback Active)'
          : 'Provider: Angel One$healthSuffix';
    }
    if (p.contains('DHAN')) {
      return fallbackUsed
          ? 'Provider: Dhan (Fallback Active)'
          : 'Provider: Dhan$healthSuffix';
    }
    if (p.contains('YAHOO') || p.contains('YFINANCE')) {
      return fallbackUsed
          ? 'Provider: Yahoo Finance (Fallback Active)'
          : 'Provider: Yahoo Finance';
    }
    if (p.isEmpty || p == 'UNKNOWN') {
      return fallbackUsed ? 'Provider: Fallback Active' : 'Provider: Unknown';
    }
    return fallbackUsed
        ? 'Provider: ${provider.trim()} (Fallback Active)'
        : 'Provider: ${provider.trim()}$healthSuffix';
  }

  Future<DashboardDataModel> getDashboardData() async {
    final serverStatus = await checkServerHealth();
    String marketStatus = getMarketStatus();

    String lastScanTime = 'UNAVAILABLE';
    String cacheAgeDisplay = 'UNAVAILABLE';
    bool isStale = true;
    String provider = NetworkManager.instance.provider;
    String providerHealth = NetworkManager.instance.providerHealth;
    bool fallbackUsed = NetworkManager.instance.fallbackUsed;
    bool paytmAuthenticated = NetworkManager.instance.paytmAuthenticated;
    String brokerStatusLabel = buildProviderStatusLabel(
      provider: provider,
      providerHealth: providerHealth,
      fallbackUsed: fallbackUsed,
      paytmAuthenticated: paytmAuthenticated,
    );
    String actualBrokerFundsLabel =
        (provider.trim().toUpperCase().contains('PAYTM') && !paytmAuthenticated)
        ? 'UNAVAILABLE (Paytm 401 Unauthenticated)'
        : 'UNAVAILABLE (Live Funds Endpoint Not Queried)';
    String virtualRiskCapitalLabel = 'UNAVAILABLE';
    String paperEquityLabel = 'UNAVAILABLE';
    String paperAvailableCashLabel = 'UNAVAILABLE';
    String paperUsedMarginLabel = 'UNAVAILABLE';
    String paperPnlLabel = 'UNAVAILABLE';
    String paperOpenPositionsLabel = 'UNAVAILABLE';

    int totalScanned = 0;
    int qualifiedSignals = 0;
    String marketQuality = 'UNAVAILABLE';
    bool isOnline = serverStatus == 'ONLINE';
    List<ScanResultModel> qualifiedResults = const [];
    ScanResultModel? topPick;

    if (isOnline) {
      try {
        final scanResponse = await _scannerRepository.getSwingScans();
        totalScanned = scanResponse.totalScanned;
        qualifiedResults = scanResponse.qualifiedResults;
        qualifiedSignals = qualifiedResults.length;
        marketQuality = scanResponse.marketQuality;
        lastScanTime = scanResponse.timestamp;
        cacheAgeDisplay = scanResponse.formattedCacheAge;
        isStale = scanResponse.isStale;
        provider = scanResponse.provider;
        providerHealth = scanResponse.providerHealth;
        fallbackUsed = scanResponse.fallbackUsed;
        paytmAuthenticated = scanResponse.paytmAuthenticated;
        if (scanResponse.marketStatus.isNotEmpty &&
            scanResponse.marketStatus != 'UNKNOWN') {
          marketStatus = scanResponse.marketStatus;
        }
        brokerStatusLabel = buildProviderStatusLabel(
          provider: provider,
          providerHealth: providerHealth,
          fallbackUsed: fallbackUsed,
          paytmAuthenticated: paytmAuthenticated,
        );
        actualBrokerFundsLabel =
            (provider.trim().toUpperCase().contains('PAYTM') &&
                !paytmAuthenticated)
            ? 'UNAVAILABLE (Paytm 401 Unauth)'
            : 'UNAVAILABLE (Check Live Broker Funds)';

        final buyCandidates =
            qualifiedResults.where((r) {
              final status = r.status?.trim().toUpperCase() ?? '';
              if (status == 'NO_DATA' || status == 'INSUFFICIENT_DATA') {
                return false;
              }
              final sig = r.signal?.trim().toUpperCase() ?? '';
              return sig == 'BUY' ||
                  sig == 'STRONG_BUY' ||
                  sig == 'INSTITUTIONAL_BUY';
            }).toList()..sort((a, b) {
              final sa = a.score;
              final sb = b.score;
              if (sa == null && sb == null) return 0;
              if (sa == null) return 1;
              if (sb == null) return -1;
              return sb.compareTo(sa);
            });
        if (buyCandidates.isNotEmpty) {
          topPick = buyCandidates.first;
        }
      } catch (e) {
        lastScanTime = 'Scan Error';
        marketQuality = 'ERROR';
      }

      // Fetch Virtual Risk Capital separately from Actual Broker Funds
      try {
        final riskResp = await http
            .get(
              Uri.parse('${NetworkManager.instance.baseUrl}/risk/report'),
              headers: NetworkManager.instance.defaultHeaders(),
            )
            .timeout(const Duration(seconds: 6));
        if (riskResp.statusCode == 200) {
          final rData = json.decode(riskResp.body) as Map<String, dynamic>;
          final report = rData['report'] as Map<String, dynamic>? ?? rData;
          final cap = (report['capital'] as num?)?.toDouble();
          if (cap != null) {
            virtualRiskCapitalLabel = '₹${cap.toStringAsFixed(0)} (Virtual)';
          }
        }
      } catch (_) {}

      // Fetch Paper Trading Account separately from Actual Broker Funds
      final paperLabels = await fetchPaperAccountLabels();
      paperEquityLabel = paperLabels.paperEquityLabel;
      paperAvailableCashLabel = paperLabels.paperAvailableCashLabel;
      paperUsedMarginLabel = paperLabels.paperUsedMarginLabel;
      paperPnlLabel = paperLabels.paperPnlLabel;
      paperOpenPositionsLabel = paperLabels.paperOpenPositionsLabel;
    } else {
      lastScanTime = 'Server Unreachable';
      marketQuality = 'OFFLINE';
    }

    return DashboardDataModel(
      serverStatus: serverStatus,
      marketStatus: marketStatus,
      lastScanTime: lastScanTime,
      cacheAgeDisplay: cacheAgeDisplay,
      isStale: isStale,
      provider: provider,
      providerHealth: providerHealth,
      fallbackUsed: fallbackUsed,
      paytmAuthenticated: paytmAuthenticated,
      brokerStatusLabel: brokerStatusLabel,
      actualBrokerFundsLabel: actualBrokerFundsLabel,
      virtualRiskCapitalLabel: virtualRiskCapitalLabel,
      paperEquityLabel: paperEquityLabel,
      paperAvailableCashLabel: paperAvailableCashLabel,
      paperUsedMarginLabel: paperUsedMarginLabel,
      paperPnlLabel: paperPnlLabel,
      paperOpenPositionsLabel: paperOpenPositionsLabel,
      totalScanned: totalScanned,
      qualifiedSignals: qualifiedSignals,
      marketQuality: marketQuality,
      isOnline: isOnline,
      qualifiedResults: qualifiedResults,
      topPick: topPick,
    );
  }

  Future<DashboardPaperAccountLabels> fetchPaperAccountLabels() async {
    try {
      final account = await _paperTradingRepository.getAccount();
      return mapPaperAccountToLabels(account);
    } catch (_) {
      return const DashboardPaperAccountLabels();
    }
  }

  static DashboardPaperAccountLabels mapPaperAccountToLabels(
    PaperAccountModel account,
  ) {
    if (account.isPaperTrading != true) {
      return const DashboardPaperAccountLabels();
    }

    final eq = account.totalEquity;
    final avail = account.availableCash;
    final margin = account.usedMargin;
    final pnl = account.dailyPnl;
    final retPct = account.overallReturnPct;
    final openCnt = account.openPositionsCount;

    String pnlLabel = 'UNAVAILABLE';
    if (pnl != null && retPct != null) {
      final pnlSign = pnl < 0 ? '-' : '+';
      final retSign = retPct < 0 ? '-' : '+';
      pnlLabel =
          '$pnlSign₹${pnl.abs().toStringAsFixed(2)} ($retSign${retPct.abs().toStringAsFixed(2)}%)';
    } else if (pnl != null) {
      final pnlSign = pnl < 0 ? '-' : '+';
      pnlLabel = '$pnlSign₹${pnl.abs().toStringAsFixed(2)}';
    }

    return DashboardPaperAccountLabels(
      paperEquityLabel: eq != null
          ? '₹${eq.toStringAsFixed(2)} (Paper)'
          : 'UNAVAILABLE',
      paperAvailableCashLabel: avail != null
          ? '₹${avail.toStringAsFixed(2)}'
          : 'UNAVAILABLE',
      paperUsedMarginLabel: margin != null
          ? '₹${margin.toStringAsFixed(2)}'
          : 'UNAVAILABLE',
      paperPnlLabel: pnlLabel,
      paperOpenPositionsLabel: openCnt != null
          ? '$openCnt Paper'
          : 'UNAVAILABLE',
    );
  }
}
