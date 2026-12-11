import 'dart:async';
import 'package:flutter/material.dart';
import '../../../core/bus/live_data_bus.dart';
import '../../../data/models/live_holdings_model.dart';
import '../../../data/models/order_model.dart';
import '../../../data/models/scan_response_model.dart';
import '../../../data/models/scan_result_model.dart';
import '../../../data/repositories/live_holdings_repository.dart';
import '../../../data/repositories/order_repository.dart';
import '../../../data/repositories/scanner_repository.dart';
import '../../widgets/scanner_loading_shimmer.dart';
import '../stock_detail/stock_detail_screen.dart';
import 'widgets/scanner_summary_panel.dart';
import '../../widgets/decision_center_widget.dart';
import '../../widgets/unified_scanner_card.dart';
import '../../widgets/footer_status_widget.dart';

class ScannerTabDatasets {
  final List<ScanResultModel> swingList;
  final List<ScanResultModel> intradayList;
  final List<ScanResultModel> volumeList;
  final List<ScanResultModel> breakoutList;
  final List<ScanResultModel> watchlistList;
  final List<ScanResultModel> todaysBestList;

  const ScannerTabDatasets({
    required this.swingList,
    required this.intradayList,
    required this.volumeList,
    required this.breakoutList,
    required this.watchlistList,
    required this.todaysBestList,
  });
}

class PendingOrderSymbolGroup {
  final String groupKey;
  final String displaySymbol;
  final List<OrderBookItemModel> orders;

  const PendingOrderSymbolGroup({
    required this.groupKey,
    required this.displaySymbol,
    required this.orders,
  });
}

enum WatchlistFetchStatus {
  initial,
  loading,
  loaded,
  brokerUnconfigured,
  brokerAuthError,
  brokerUnavailable,
  unknownConnection,
  error,
}

enum LiveHoldingsFetchStatus {
  initial,
  loading,
  loaded,
  brokerUnconfigured,
  brokerUnsupported,
  brokerAuthError,
  brokerUnavailable,
  unknownConnection,
  error,
}

class ScannerScreen extends StatefulWidget {
  const ScannerScreen({
    super.key,
    this.repository,
    this.orderRepository,
    this.liveHoldingsRepository,
  });

  final ScannerRepository? repository;
  final OrderRepository? orderRepository;
  final LiveHoldingsRepository? liveHoldingsRepository;

  static const Set<String> supportedSwingSignals = {
    'BUY',
    'STRONG_BUY',
    'INSTITUTIONAL_BUY',
    'SELL',
    'STRONG_SELL',
    'INSTITUTIONAL_SELL',
    'EARLY SELL',
    'WATCH',
    'READY',
  };

  static const Set<String> unavailableItemStatuses = {
    'NO_DATA',
    'INSUFFICIENT_DATA',
  };

  static bool isSupportedSwingSignal(String? rawSignal) {
    if (rawSignal == null) return false;
    final norm = rawSignal.trim().toUpperCase();
    if (norm.isEmpty) return false;
    return supportedSwingSignals.contains(norm);
  }

  static bool isEligibleSignalItem(ScanResultModel item) {
    final status = item.status?.trim().toUpperCase() ?? '';
    if (unavailableItemStatuses.contains(status)) {
      return false;
    }
    return isSupportedSwingSignal(item.signal);
  }

  /// Normalizes symbol identity across case, whitespace, and exchange prefixes/suffixes.
  static String normalizeSymbol(String rawSymbol) {
    var s = rawSymbol.trim().toUpperCase();
    if (s.isEmpty) return '';
    if (s.startsWith('NSE:')) {
      s = s.substring(4).trim();
    } else if (s.startsWith('BSE:')) {
      s = s.substring(4).trim();
    }
    if (s.endsWith('.NS') || s.endsWith('.BO')) {
      s = s.substring(0, s.length - 3).trim();
    }
    return s;
  }

  /// Extracts exchange identity (`NSE` / `BSE` / `null`) and base symbol without guessing.
  static ({String? exchange, String base}) parseSymbolIdentity(
    String rawSymbol,
  ) {
    var s = rawSymbol.trim().toUpperCase();
    if (s.isEmpty) return (exchange: null, base: '');

    String? exchange;
    if (s.startsWith('NSE:')) {
      exchange = 'NSE';
      s = s.substring(4).trim();
    } else if (s.startsWith('BSE:')) {
      exchange = 'BSE';
      s = s.substring(4).trim();
    }

    if (s.endsWith('.NS')) {
      exchange ??= 'NSE';
      s = s.substring(0, s.length - 3).trim();
    } else if (s.endsWith('.BO')) {
      exchange ??= 'BSE';
      s = s.substring(0, s.length - 3).trim();
    }

    return (exchange: exchange, base: s);
  }

  /// Exchange-aware symbol comparison: matches exact exchange when both are known,
  /// and falls back to base symbol only when at least one side lacks exchange metadata.
  static bool symbolsMatch(String a, String b) {
    final ia = parseSymbolIdentity(a);
    final ib = parseSymbolIdentity(b);
    if (ia.base.isEmpty || ib.base.isEmpty) return false;
    if (ia.base != ib.base) return false;
    if (ia.exchange != null && ib.exchange != null) {
      return ia.exchange == ib.exchange;
    }
    return true;
  }

  /// Canonical key preserving known exchange (`NSE:RELIANCE`) or bare base (`RELIANCE`).
  static String symbolGroupKey(String rawSymbol) {
    final id = parseSymbolIdentity(rawSymbol);
    if (id.base.isEmpty) return '';
    return id.exchange != null ? '${id.exchange}:${id.base}' : id.base;
  }

  static bool matchesPendingSymbolSet(
    String scanSymbol,
    Set<String> pendingKeys,
  ) {
    if (pendingKeys.isEmpty) return false;
    return pendingKeys.any((key) => symbolsMatch(scanSymbol, key));
  }

  static const Set<String> qualifyingPendingOrderStatuses = {
    'OPEN',
    'PENDING',
    'TRIGGER_PENDING',
    'PARTIALLY_FILLED',
  };

  /// Returns true only for active pending statuses; partial fills require positive `pendingQty`.
  static bool isQualifyingPendingOrder(OrderBookItemModel order) {
    final status = order.status.trim().toUpperCase();
    if (!qualifyingPendingOrderStatuses.contains(status)) return false;
    if (status == 'PARTIALLY_FILLED') {
      return order.pendingQty != null && order.pendingQty! > 0;
    }
    return true;
  }

  /// Extracts qualifying pending orders only when the broker envelope is healthy & connected.
  static List<OrderBookItemModel> extractQualifyingPendingOrders(
    OrderBookResponseModel response,
  ) {
    if (!response.isHealthyConnected ||
        response.providerHealth?.toUpperCase() == 'DEGRADED') {
      return const [];
    }
    final seenIds = <String>{};
    final result = <OrderBookItemModel>[];
    for (final order in response.orders) {
      if (!isQualifyingPendingOrder(order)) continue;
      final id = order.orderId.trim();
      if (id.isNotEmpty && !seenIds.add(id)) {
        continue;
      }
      result.add(order);
    }
    return result;
  }

  /// Groups active pending orders by exchange-aware symbol identity without merging distinct orders.
  static List<PendingOrderSymbolGroup> groupPendingOrdersBySymbol(
    List<OrderBookItemModel> orders,
  ) {
    final groups = <String, List<OrderBookItemModel>>{};
    final displaySymbols = <String, String>{};
    for (final order in orders) {
      final key = symbolGroupKey(order.symbol);
      if (key.isEmpty) continue;
      groups.putIfAbsent(key, () => []).add(order);
      displaySymbols.putIfAbsent(key, () => order.symbol.trim());
    }
    return groups.entries
        .map(
          (e) => PendingOrderSymbolGroup(
            groupKey: e.key,
            displaySymbol: displaySymbols[e.key] ?? e.key,
            orders: List.unmodifiable(e.value),
          ),
        )
        .toList();
  }

  /// Extracts verified Live Holdings only when backend metadata confirms LIVE_BROKER & healthy connection.
  static List<LiveHoldingItemModel> extractVerifiedLiveHoldings(
    LiveHoldingsResponseModel response,
  ) {
    if (!response.isVerifiedLive) {
      return const [];
    }
    return response.holdings;
  }

  /// Canonical exchange-aware key for a LiveHoldingItemModel (preserving explicit exchange).
  static String holdingIdentityKey(LiveHoldingItemModel holding) {
    final exch = holding.exchange?.trim().toUpperCase();
    if (exch != null && exch.isNotEmpty) {
      return symbolGroupKey('$exch:${holding.symbol}');
    }
    return symbolGroupKey(holding.symbol);
  }

  /// Deduplicates records within a single strategy dataset by normalized symbol,
  /// preserving order and all analytical/signal metadata of the kept record.
  static List<ScanResultModel> deduplicateBySymbol(
    List<ScanResultModel>? items,
  ) {
    if (items == null || items.isEmpty) return const [];
    final seen = <String>{};
    final result = <ScanResultModel>[];
    for (final item in items) {
      final key = normalizeSymbol(item.symbol);
      if (key.isEmpty) continue;
      if (seen.add(key)) {
        result.add(item);
      }
    }
    return result;
  }

  /// Builds per-tab datasets with independent Swing and Intraday deduplication,
  /// preserving overlapping analytical classifications and user Watchlist entries.
  static double? _parseNumericWithSuffix(String raw) {
    final cleaned = raw.trim().toUpperCase().replaceAll(',', '');
    if (cleaned.isEmpty ||
        cleaned == 'N/A' ||
        cleaned == 'NA' ||
        cleaned == '-' ||
        cleaned == '--' ||
        cleaned == 'UNKNOWN') {
      return null;
    }
    final match = RegExp(
      r'(-?\d+(?:\.\d+)?)\s*([KMB]|CR)?',
    ).firstMatch(cleaned);
    if (match == null) return null;
    final value = double.tryParse(match.group(1)!);
    if (value == null || !value.isFinite) return null;
    switch (match.group(2)) {
      case 'K':
        return value * 1e3;
      case 'M':
        return value * 1e6;
      case 'B':
        return value * 1e9;
      case 'CR':
        return value * 1e7;
      default:
        return value;
    }
  }

  static double? _parseRiskRewardRatio(String raw) {
    final cleaned = raw.trim().toUpperCase();
    if (cleaned.isEmpty ||
        cleaned == 'N/A' ||
        cleaned == 'NA' ||
        cleaned == '-' ||
        cleaned == '--' ||
        cleaned == 'UNKNOWN') {
      return null;
    }
    final colonMatch = RegExp(r':\s*(-?\d+(?:\.\d+)?)').firstMatch(cleaned);
    if (colonMatch != null) {
      final ratio = double.tryParse(colonMatch.group(1)!);
      return (ratio != null && ratio.isFinite) ? ratio : null;
    }
    final matches = RegExp(r'-?\d+(?:\.\d+)?').allMatches(cleaned).toList();
    if (matches.isEmpty) return null;
    final lastVal = double.tryParse(matches.last.group(0)!);
    return (lastVal != null && lastVal.isFinite) ? lastVal : null;
  }

  static double? _parseRiskSortValue(String raw) {
    final cleaned = raw.trim().toUpperCase();
    if (cleaned.isEmpty ||
        cleaned == 'N/A' ||
        cleaned == 'NA' ||
        cleaned == '-' ||
        cleaned == '--' ||
        cleaned == 'UNKNOWN') {
      return null;
    }
    switch (cleaned) {
      case 'VERY LOW':
      case 'LOWEST':
        return 1.0;
      case 'LOW':
        return 2.0;
      case 'MODERATE':
      case 'MEDIUM':
      case 'MED':
        return 3.0;
      case 'HIGH':
        return 4.0;
      case 'VERY HIGH':
      case 'HIGHEST':
        return 5.0;
      default:
        final numeric = double.tryParse(cleaned);
        return (numeric != null && numeric.isFinite) ? numeric : null;
    }
  }

  static double? _sortMetricValue(ScanResultModel item, String sortBy) {
    switch (sortBy) {
      case 'Confidence':
        final conf = item.confidence;
        return (conf != null && conf.isFinite) ? conf : null;
      case 'Volume':
        return _parseNumericWithSuffix(item.volume);
      case 'R:R':
        return _parseRiskRewardRatio(item.riskReward);
      case 'Risk':
        return _parseRiskSortValue(item.riskGrade);
      case 'AI Score':
      default:
        final sc = item.score;
        return (sc != null && sc.isFinite) ? sc : null;
    }
  }

  static List<ScanResultModel> sortResults(
    List<ScanResultModel> items,
    String sortBy,
  ) {
    if (items.length <= 1) {
      return List<ScanResultModel>.from(items);
    }
    final ascending = sortBy == 'Risk';
    final indexed =
        List<({int index, ScanResultModel item, double? value})>.generate(
          items.length,
          (i) => (
            index: i,
            item: items[i],
            value: _sortMetricValue(items[i], sortBy),
          ),
        );
    indexed.sort((a, b) {
      final va = a.value;
      final vb = b.value;
      if (va == null && vb == null) {
        return a.index.compareTo(b.index);
      }
      if (va == null) return 1;
      if (vb == null) return -1;
      final cmp = ascending ? va.compareTo(vb) : vb.compareTo(va);
      return cmp != 0 ? cmp : a.index.compareTo(b.index);
    });
    return indexed.map((entry) => entry.item).toList();
  }

  static ScannerTabDatasets buildTabDatasets({
    List<ScanResultModel>? swingResults,
    List<ScanResultModel>? intradayResults,
    String searchQuery = '',
    Set<String> heldSymbols = const {},
    Set<String> pendingOrderSymbols = const {},
    String sortBy = 'AI Score',
  }) {
    final normalizedQuery = searchQuery.trim().toUpperCase();
    bool matchesQuery(ScanResultModel r) {
      if (normalizedQuery.isEmpty) return true;
      return r.symbol.toUpperCase().contains(normalizedQuery) ||
          normalizeSymbol(r.symbol).contains(normalizedQuery) ||
          r.sector.toUpperCase().contains(normalizedQuery);
    }

    final swingDeduped = deduplicateBySymbol(swingResults);
    final intradayDeduped = deduplicateBySymbol(intradayResults);

    final swingFiltered = swingDeduped.where(matchesQuery).toList();
    final intradayFiltered = intradayDeduped.where(matchesQuery).toList();

    final swingList = sortResults(
      swingFiltered.where(isEligibleSignalItem).toList(),
      sortBy,
    );
    final intradayList = sortResults(
      intradayFiltered.where(isEligibleSignalItem).toList(),
      sortBy,
    );

    final volumeList = swingFiltered.where((r) {
      if (!isEligibleSignalItem(r)) return false;
      if (r.volume == 'N/A' || r.volume.isEmpty) return false;
      if (r.volume.contains('+') ||
          r.volume.contains('x') ||
          r.volume.contains('M') ||
          r.volume.contains('K'))
        return true;
      final volVal = double.tryParse(r.volume.replaceAll(',', '').trim()) ?? 0;
      return volVal > 100000;
    }).toList();

    final breakoutList = swingFiltered.where((r) {
      if (!isEligibleSignalItem(r)) return false;
      final t = r.trend.toUpperCase();
      return t.contains('BREAKOUT') ||
          t.contains('BUILDUP') ||
          t.contains('BULLISH');
    }).toList();

    final normalizedWatchSet = <String>{
      ...heldSymbols.map(normalizeSymbol).where((s) => s.isNotEmpty),
      ...pendingOrderSymbols.map(normalizeSymbol).where((s) => s.isNotEmpty),
    };
    final watchlistList = swingFiltered
        .where((r) => normalizedWatchSet.contains(normalizeSymbol(r.symbol)))
        .toList();

    final buyOnlyList = swingFiltered.where((r) {
      if (!isEligibleSignalItem(r)) return false;
      final sig = r.signal?.trim().toUpperCase() ?? '';
      return sig == 'BUY' || sig == 'STRONG_BUY' || sig == 'INSTITUTIONAL_BUY';
    }).toList();
    final sortedBuyList = List<ScanResultModel>.from(buyOnlyList)
      ..sort((a, b) {
        final sa = a.score ?? double.negativeInfinity;
        final sb = b.score ?? double.negativeInfinity;
        final cmpScore = sb.compareTo(sa);
        if (cmpScore != 0) return cmpScore;
        final ca = a.confidence ?? double.negativeInfinity;
        final cb = b.confidence ?? double.negativeInfinity;
        final cmpConf = cb.compareTo(ca);
        if (cmpConf != 0) return cmpConf;
        return b.riskReward.compareTo(a.riskReward);
      });
    final todaysBestList = sortedBuyList.take(10).toList();

    return ScannerTabDatasets(
      swingList: swingList,
      intradayList: intradayList,
      volumeList: volumeList,
      breakoutList: breakoutList,
      watchlistList: watchlistList,
      todaysBestList: todaysBestList,
    );
  }

  @override
  State<ScannerScreen> createState() => _ScannerScreenState();
}

class _ScannerScreenState extends State<ScannerScreen>
    with SingleTickerProviderStateMixin {
  late final ScannerRepository _repository =
      widget.repository ?? ScannerRepository();
  late final OrderRepository _orderRepository =
      widget.orderRepository ?? OrderRepository();
  late final LiveHoldingsRepository _liveHoldingsRepository =
      widget.liveHoldingsRepository ?? LiveHoldingsRepository();
  ScanResponseModel? _swingResponse;
  ScanResponseModel? _intradayResponse;
  bool _isSwingLoading = false;
  bool _isIntradayLoading = false;
  String? _swingError;
  String? _intradayError;
  WatchlistFetchStatus _watchlistStatus = WatchlistFetchStatus.initial;
  bool _isWatchlistFetching = false;
  List<OrderBookItemModel> _pendingOrders = const [];
  String? _watchlistMessage;
  LiveHoldingsFetchStatus _holdingsStatus = LiveHoldingsFetchStatus.initial;
  bool _isHoldingsFetching = false;
  List<LiveHoldingItemModel> _liveHoldings = const [];
  String? _holdingsMessage;
  String? _holdingsActiveBroker;
  Timer? _autoRefreshTimer;
  StreamSubscription? _busSubscription;
  late TabController _tabController;

  String _selectedUniverse = 'NIFTY 200';

  String _sortBy = 'AI Score';
  final List<String> _sortOptions = [
    'AI Score',
    'Confidence',
    'Volume',
    'R:R',
    'Risk',
  ];
  String _searchQuery = '';

  final Set<String> _heldSymbols = {};
  final Set<String> _pendingOrderSymbols = {};

  ScanResultModel? _compareItemA;
  ScanResultModel? _compareItemB;

  @override
  void initState() {
    super.initState();
    _tabController = TabController(length: 6, vsync: this);
    _tabController.addListener(_handleTabChange);
    _fetchSwingScans();
    _autoRefreshTimer = Timer.periodic(const Duration(seconds: 60), (_) {
      if (mounted) {
        _fetchSwingScans(isAutoRefresh: true);
        if (_tabController.index == 1) _fetchIntradayScans(isAutoRefresh: true);
      }
    });

    _busSubscription = LiveDataBus().stream.listen((event) {
      if (mounted && event.type == LiveEventType.scannerUpdate) {
        setState(() {});
      }
    });
  }

  void _handleTabChange() {
    if (_tabController.indexIsChanging) return;
    setState(() {
      if (_tabController.index == 1) {
        _selectedUniverse = 'F&O Stocks';
        if (_intradayResponse == null) {
          _fetchIntradayScans();
        }
      } else {
        _selectedUniverse = 'NIFTY 200';
        if (_tabController.index == 4 &&
            (_watchlistStatus == WatchlistFetchStatus.initial ||
                _holdingsStatus == LiveHoldingsFetchStatus.initial)) {
          _fetchWatchlistData();
        }
      }
    });
  }

  @override
  void dispose() {
    _autoRefreshTimer?.cancel();
    _busSubscription?.cancel();
    _tabController.removeListener(_handleTabChange);
    _tabController.dispose();
    super.dispose();
  }

  bool _isSwingFetching = false;
  bool _isIntradayFetching = false;

  Future<void> _fetchSwingScans({bool isAutoRefresh = false}) async {
    if (_isSwingFetching) return;
    _isSwingFetching = true;

    setState(() {
      _isSwingLoading = true;
      if (!isAutoRefresh) _swingError = null;
    });

    try {
      final response = await _repository.getSwingScans();
      if (mounted) {
        setState(() {
          _swingResponse = response;
          _isSwingLoading = false;
          _swingError = null;
        });
      }
    } catch (e) {
      if (mounted) {
        setState(() {
          _swingError = e.toString();
          _isSwingLoading = false;
        });
      }
    } finally {
      _isSwingFetching = false;
    }
  }

  Future<void> _fetchIntradayScans({bool isAutoRefresh = false}) async {
    if (_isIntradayFetching) return;
    _isIntradayFetching = true;

    setState(() {
      _isIntradayLoading = true;
      if (!isAutoRefresh) _intradayError = null;
    });

    try {
      final response = await _repository.getIntradayScans();
      if (mounted) {
        setState(() {
          _intradayResponse = response;
          _isIntradayLoading = false;
          _intradayError = null;
        });
      }
    } catch (e) {
      if (mounted) {
        setState(() {
          _intradayError = e.toString();
          _isIntradayLoading = false;
        });
      }
    } finally {
      _isIntradayFetching = false;
    }
  }

  Future<void> _fetchWatchlistOrders() async {
    if (_isWatchlistFetching) return;
    _isWatchlistFetching = true;

    setState(() {
      _watchlistStatus = WatchlistFetchStatus.loading;
      _watchlistMessage = null;
    });

    try {
      final response = await _orderRepository.fetchOrderBookWithStatus();
      if (!mounted) return;

      if (response.isHealthyConnected &&
          response.providerHealth?.toUpperCase() != 'DEGRADED') {
        final qualifying = ScannerScreen.extractQualifyingPendingOrders(
          response,
        );
        final keys = qualifying
            .map((o) => ScannerScreen.symbolGroupKey(o.symbol))
            .where((k) => k.isNotEmpty)
            .toSet();
        setState(() {
          _pendingOrders = qualifying;
          _pendingOrderSymbols
            ..clear()
            ..addAll(keys);
          _watchlistStatus = WatchlistFetchStatus.loaded;
          _watchlistMessage = null;
        });
      } else {
        final WatchlistFetchStatus nextStatus;
        if (response.status == 'BROKER_UNCONFIGURED') {
          nextStatus = WatchlistFetchStatus.brokerUnconfigured;
        } else if (response.status == 'BROKER_AUTH_ERROR') {
          nextStatus = WatchlistFetchStatus.brokerAuthError;
        } else if (response.status == 'BROKER_ERROR' ||
            response.providerHealth?.toUpperCase() == 'DEGRADED') {
          nextStatus = WatchlistFetchStatus.brokerUnavailable;
        } else if (response.brokerConnected == null ||
            response.status != 'OK') {
          nextStatus = WatchlistFetchStatus.unknownConnection;
        } else {
          nextStatus = WatchlistFetchStatus.brokerUnavailable;
        }
        setState(() {
          _pendingOrders = const [];
          _pendingOrderSymbols.clear();
          _watchlistStatus = nextStatus;
          _watchlistMessage = response.message;
        });
      }
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _pendingOrders = const [];
        _pendingOrderSymbols.clear();
        _watchlistStatus = WatchlistFetchStatus.error;
        _watchlistMessage = e.toString();
      });
    } finally {
      _isWatchlistFetching = false;
    }
  }

  Future<void> _fetchWatchlistHoldings() async {
    if (_isHoldingsFetching) return;
    _isHoldingsFetching = true;

    setState(() {
      _holdingsStatus = LiveHoldingsFetchStatus.loading;
      _holdingsMessage = null;
    });

    try {
      final response = await _liveHoldingsRepository.fetchLiveHoldings();
      if (!mounted) return;

      if (response.isVerifiedLive) {
        final verified = ScannerScreen.extractVerifiedLiveHoldings(response);
        final keys = verified
            .map(ScannerScreen.holdingIdentityKey)
            .where((k) => k.isNotEmpty)
            .toSet();
        setState(() {
          _liveHoldings = verified;
          _heldSymbols
            ..clear()
            ..addAll(keys);
          _holdingsActiveBroker = response.activeBroker;
          _holdingsStatus = LiveHoldingsFetchStatus.loaded;
          _holdingsMessage = null;
        });
      } else {
        final LiveHoldingsFetchStatus nextStatus;
        if (response.status == 'BROKER_UNCONFIGURED') {
          nextStatus = LiveHoldingsFetchStatus.brokerUnconfigured;
        } else if (response.status == 'BROKER_UNSUPPORTED') {
          nextStatus = LiveHoldingsFetchStatus.brokerUnsupported;
        } else if (response.status == 'BROKER_AUTH_ERROR') {
          nextStatus = LiveHoldingsFetchStatus.brokerAuthError;
        } else if (response.status == 'BROKER_ERROR' ||
            response.providerHealth?.toUpperCase() == 'DEGRADED') {
          nextStatus = LiveHoldingsFetchStatus.brokerUnavailable;
        } else {
          nextStatus = LiveHoldingsFetchStatus.unknownConnection;
        }
        setState(() {
          _liveHoldings = const [];
          _heldSymbols.clear();
          _holdingsActiveBroker = response.activeBroker;
          _holdingsStatus = nextStatus;
          _holdingsMessage = response.message;
        });
      }
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _liveHoldings = const [];
        _heldSymbols.clear();
        _holdingsStatus = LiveHoldingsFetchStatus.error;
        _holdingsMessage = e.toString();
      });
    } finally {
      _isHoldingsFetching = false;
    }
  }

  Future<void> _fetchWatchlistData() async {
    await Future.wait([_fetchWatchlistHoldings(), _fetchWatchlistOrders()]);
  }

  void _openDetail(ScanResultModel item) {
    Navigator.push(
      context,
      MaterialPageRoute(builder: (_) => StockDetailScreen(result: item)),
    );
  }

  void _showCompareModal(ScanResultModel a, ScanResultModel b) {
    showModalBottomSheet(
      context: context,
      backgroundColor: const Color(0xFF161B22),
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(20)),
      ),
      builder: (_) {
        return Padding(
          padding: const EdgeInsets.all(20),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  const Text(
                    'Scanner Setup Comparison',
                    style: TextStyle(
                      color: Colors.white,
                      fontWeight: FontWeight.bold,
                      fontSize: 16,
                    ),
                  ),
                  IconButton(
                    icon: const Icon(Icons.close, color: Colors.grey),
                    onPressed: () => Navigator.pop(context),
                  ),
                ],
              ),
              const Divider(color: Colors.white10),
              Table(
                border: TableBorder.all(
                  color: Colors.white10,
                  borderRadius: BorderRadius.circular(8),
                ),
                children: [
                  TableRow(
                    children: [
                      _tableCell('Metric', isHeader: true),
                      _tableCell(
                        a.symbol,
                        isHeader: true,
                        col: Colors.cyanAccent,
                      ),
                      _tableCell(
                        b.symbol,
                        isHeader: true,
                        col: Colors.amberAccent,
                      ),
                    ],
                  ),
                  TableRow(
                    children: [
                      _tableCell('AI Score'),
                      _tableCell(a.score != null ? '${a.score}' : '--'),
                      _tableCell(b.score != null ? '${b.score}' : '--'),
                    ],
                  ),
                  TableRow(
                    children: [
                      _tableCell('Confidence'),
                      _tableCell(
                        a.confidence != null ? '${a.confidence}%' : '--',
                      ),
                      _tableCell(
                        b.confidence != null ? '${b.confidence}%' : '--',
                      ),
                    ],
                  ),
                  TableRow(
                    children: [
                      _tableCell('Signal'),
                      _tableCell(a.displaySignal, col: Colors.greenAccent),
                      _tableCell(b.displaySignal, col: Colors.greenAccent),
                    ],
                  ),
                  TableRow(
                    children: [
                      _tableCell('Risk Reward'),
                      _tableCell(a.riskReward),
                      _tableCell(b.riskReward),
                    ],
                  ),
                  TableRow(
                    children: [
                      _tableCell('Volume'),
                      _tableCell(a.volume),
                      _tableCell(b.volume),
                    ],
                  ),
                ],
              ),
            ],
          ),
        );
      },
    );
  }

  Widget _tableCell(
    String text, {
    bool isHeader = false,
    Color col = Colors.white,
  }) {
    return Padding(
      padding: const EdgeInsets.all(8),
      child: Text(
        text,
        style: TextStyle(
          color: isHeader
              ? (col == Colors.white ? Colors.cyanAccent : col)
              : col,
          fontWeight: isHeader ? FontWeight.bold : FontWeight.normal,
          fontSize: isHeader ? 12 : 11,
        ),
      ),
    );
  }

  Widget _buildHeaderStatusSubtitle() {
    final bool isIntradayTab = _tabController.index == 1;
    final ScanResponseModel? resp = isIntradayTab
        ? _intradayResponse
        : _swingResponse;
    final String? err = isIntradayTab ? _intradayError : _swingError;

    if (err != null && resp != null) {
      return Text(
        'REFRESH FAILED ⚠️ • Cached (${resp.formattedCacheAge} old)',
        overflow: TextOverflow.ellipsis,
        style: const TextStyle(
          fontSize: 10,
          color: Colors.redAccent,
          fontWeight: FontWeight.w600,
        ),
      );
    }

    if (resp == null) {
      return Text(
        err != null
            ? 'OFFLINE • Connection Failed'
            : 'CONNECTING • Verifying Telemetry...',
        overflow: TextOverflow.ellipsis,
        style: TextStyle(
          fontSize: 10,
          color: err != null ? Colors.redAccent : Colors.grey,
        ),
      );
    }

    final String providerUpper = resp.provider.trim().toUpperCase();
    final bool isPaytmProvider = providerUpper.contains('PAYTM');
    final bool isYahooProvider =
        providerUpper.contains('YAHOO') || providerUpper.contains('YFINANCE');
    final bool isTrulyLive =
        !resp.isStale &&
        !resp.fallbackUsed &&
        (!isPaytmProvider || resp.paytmAuthenticated) &&
        resp.marketStatus.toUpperCase() == 'OPEN' &&
        resp.providerHealth.toUpperCase() == 'HEALTHY';

    if (isTrulyLive) {
      return Text(
        'LIVE 🟢 • ${resp.provider} • Scan ${resp.timestamp}',
        overflow: TextOverflow.ellipsis,
        style: const TextStyle(fontSize: 10, color: Colors.greenAccent),
      );
    }

    final String stateLabel = resp.isStale
        ? 'STALE CACHE (${resp.formattedCacheAge} old)'
        : (resp.marketStatus.toUpperCase() == 'OPEN'
              ? 'SNAPSHOT'
              : 'MARKET ${resp.marketStatus.toUpperCase()}');
    final String providerLabel = resp.fallbackUsed
        ? (isYahooProvider
              ? 'Yahoo Fallback'
              : (providerUpper != 'UNKNOWN' && resp.provider.trim().isNotEmpty
                    ? '${resp.provider} (Fallback)'
                    : 'Fallback Used'))
        : (providerUpper == 'UNKNOWN' ? 'Provider Unavailable' : resp.provider);

    final List<String> parts = [stateLabel, providerLabel];
    if (isPaytmProvider) {
      parts.add(resp.paytmAuthenticated ? 'Paytm Auth' : 'Paytm Unauth');
    } else if (resp.marketDataFreshness != null) {
      parts.add('Data ${resp.marketDataFreshness}');
    } else if (resp.providerHealth.toUpperCase() != 'UNKNOWN') {
      parts.add(resp.providerHealth);
    }

    return Text(
      parts.join(' • '),
      overflow: TextOverflow.ellipsis,
      style: TextStyle(
        fontSize: 10,
        color:
            resp.isStale ||
                resp.fallbackUsed ||
                (isPaytmProvider && !resp.paytmAuthenticated)
            ? Colors.amberAccent
            : Colors.white70,
      ),
    );
  }

  Widget _buildDataIntegrityBanner() {
    final bool isIntradayTab = _tabController.index == 1;
    final ScanResponseModel? resp = isIntradayTab
        ? _intradayResponse
        : _swingResponse;
    final String? err = isIntradayTab ? _intradayError : _swingError;

    if (resp == null) return const SizedBox.shrink();

    final List<Widget> banners = [];

    if (err != null) {
      banners.add(
        Container(
          width: double.infinity,
          margin: const EdgeInsets.fromLTRB(12, 6, 12, 2),
          padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
          decoration: BoxDecoration(
            color: Colors.redAccent.withValues(alpha: 0.15),
            borderRadius: BorderRadius.circular(8),
            border: Border.all(color: Colors.redAccent.withValues(alpha: 0.6)),
          ),
          child: Row(
            children: [
              const Icon(
                Icons.error_outline,
                color: Colors.redAccent,
                size: 16,
              ),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  'REFRESH FAILED: Showing last cached results from ${resp.timestamp} (Age: ${resp.formattedCacheAge}). Old results are NOT live.',
                  style: const TextStyle(
                    color: Colors.redAccent,
                    fontSize: 10,
                    fontWeight: FontWeight.w700,
                  ),
                ),
              ),
              InkWell(
                onTap: () {
                  if (isIntradayTab) {
                    _fetchIntradayScans();
                  } else {
                    _fetchSwingScans();
                  }
                },
                child: const Padding(
                  padding: EdgeInsets.symmetric(horizontal: 4, vertical: 2),
                  child: Icon(Icons.refresh, color: Colors.redAccent, size: 16),
                ),
              ),
            ],
          ),
        ),
      );
    }

    final String providerUpper = resp.provider.trim().toUpperCase();
    final bool isPaytmProvider = providerUpper.contains('PAYTM');
    final bool isYahooProvider =
        providerUpper.contains('YAHOO') || providerUpper.contains('YFINANCE');
    final bool needsSafetyBanner =
        resp.isStale ||
        resp.fallbackUsed ||
        (isPaytmProvider && !resp.paytmAuthenticated) ||
        resp.marketStatus.toUpperCase() != 'OPEN' ||
        resp.providerHealth.toUpperCase() != 'HEALTHY' ||
        (resp.marketDataFreshness != null &&
            resp.marketDataFreshness != 'LIVE' &&
            resp.marketDataFreshness != 'FRESH');

    if (needsSafetyBanner) {
      final List<String> notices = [];
      if (resp.isStale) {
        notices.add(
          'STALE DATA (${resp.formattedCacheAge} old • Scan: ${resp.timestamp}) — Cached signals are NOT actionable live signals.',
        );
      } else {
        notices.add(
          'Scan Time: ${resp.timestamp} (Age: ${resp.formattedCacheAge})',
        );
      }
      if (isPaytmProvider && !resp.paytmAuthenticated) {
        notices.add('Paytm Money: Unauthenticated (401)');
      }
      if (resp.fallbackUsed) {
        notices.add(
          isYahooProvider
              ? 'Fallback: Yahoo Finance'
              : (providerUpper != 'UNKNOWN' && resp.provider.trim().isNotEmpty
                    ? 'Fallback: ${resp.provider}'
                    : 'Fallback Used'),
        );
      } else if (providerUpper != 'UNKNOWN') {
        notices.add('Provider: ${resp.provider}');
      } else {
        notices.add('Provider: Unavailable');
      }
      if (resp.marketDataFreshness != null) {
        notices.add('Freshness: ${resp.marketDataFreshness}');
      }
      if (resp.candleCoverageVerified == false) {
        notices.add('Candle Coverage: Unverified');
      }
      if (resp.marketStatus.toUpperCase() != 'OPEN') {
        notices.add('Market: ${resp.marketStatus}');
      }

      banners.add(
        Container(
          width: double.infinity,
          margin: const EdgeInsets.fromLTRB(12, 4, 12, 2),
          padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 7),
          decoration: BoxDecoration(
            color: Colors.amber.withValues(alpha: 0.12),
            borderRadius: BorderRadius.circular(8),
            border: Border.all(
              color: Colors.amberAccent.withValues(alpha: 0.5),
            ),
          ),
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Padding(
                padding: EdgeInsets.only(top: 1),
                child: Icon(
                  Icons.warning_amber_rounded,
                  color: Colors.amberAccent,
                  size: 15,
                ),
              ),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  notices.join(' • '),
                  style: const TextStyle(
                    color: Colors.amberAccent,
                    fontSize: 10,
                    fontWeight: FontWeight.w600,
                    height: 1.3,
                  ),
                ),
              ),
            ],
          ),
        ),
      );
    }

    if (banners.isEmpty) return const SizedBox.shrink();
    return Column(children: banners);
  }

  @override
  Widget build(BuildContext context) {
    final bool isIntradayTab = _tabController.index == 1;
    final ScanResponseModel? activeResponse = isIntradayTab
        ? _intradayResponse
        : _swingResponse;

    return Scaffold(
      backgroundColor: const Color(0xFF0B0E14),
      appBar: AppBar(
        backgroundColor: const Color(0xFF0B0E14),
        title: Row(
          children: [
            Container(
              padding: const EdgeInsets.all(6),
              decoration: BoxDecoration(
                gradient: const LinearGradient(
                  colors: [Colors.cyanAccent, Colors.blueAccent],
                ),
                borderRadius: BorderRadius.circular(8),
              ),
              child: const Icon(Icons.radar, color: Colors.black, size: 18),
            ),
            const SizedBox(width: 8),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const Text(
                    'Institutional Decision Terminal',
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(fontWeight: FontWeight.bold, fontSize: 16),
                  ),
                  _buildHeaderStatusSubtitle(),
                ],
              ),
            ),
          ],
        ),
        actions: [
          Center(
            child: Container(
              margin: const EdgeInsets.only(right: 4),
              padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
              decoration: BoxDecoration(
                color: Colors.cyanAccent.withValues(alpha: 0.1),
                borderRadius: BorderRadius.circular(12),
                border: Border.all(
                  color: Colors.cyanAccent.withValues(alpha: 0.35),
                ),
              ),
              child: Text(
                _selectedUniverse,
                style: const TextStyle(
                  color: Colors.cyanAccent,
                  fontSize: 11,
                  fontWeight: FontWeight.bold,
                ),
              ),
            ),
          ),
          IconButton(
            icon: const Icon(Icons.refresh),
            onPressed:
                (_isSwingLoading ||
                    _isIntradayLoading ||
                    _isWatchlistFetching ||
                    _isHoldingsFetching)
                ? null
                : () {
                    if (_tabController.index == 1) {
                      _fetchIntradayScans();
                    } else if (_tabController.index == 4) {
                      _fetchWatchlistData();
                    } else {
                      _fetchSwingScans();
                    }
                  },
          ),
        ],
        bottom: TabBar(
          controller: _tabController,
          isScrollable: true,
          tabs: const [
            Tab(text: 'Swing Scanner'),
            Tab(text: 'Intraday Scanner'),
            Tab(text: 'High Volume'),
            Tab(text: 'Breakout'),
            Tab(text: 'Watchlist'),
            Tab(text: "Today's Best"),
          ],
        ),
      ),
      body: Column(
        children: [
          _buildDataIntegrityBanner(),
          _buildScannerDecisionHeader(),
          _buildFilterBar(),
          Expanded(child: _buildBody()),
          FooterStatusWidget(
            provider: activeResponse?.provider,
            providerHealth: activeResponse?.providerHealth,
            fallbackUsed: activeResponse?.fallbackUsed,
            marketStatus: activeResponse?.marketStatus,
          ),
        ],
      ),
    );
  }

  Widget _buildScannerDecisionHeader() {
    final bool isIntradayTab = _tabController.index == 1;
    final activeResponse = isIntradayTab ? _intradayResponse : _swingResponse;

    if (activeResponse != null) {
      return ScannerSummaryPanel(
        response: activeResponse,
        universeName: _selectedUniverse,
      );
    }
    final results = activeResponse?.qualifiedResults ?? [];
    final totalScanned = activeResponse?.totalScanned ?? 0;
    final buyCount = results
        .where(
          (r) => [
            'BUY',
            'STRONG_BUY',
            'INSTITUTIONAL_BUY',
          ].contains((r.signal ?? '').toUpperCase()),
        )
        .length;
    final sellCount = results
        .where(
          (r) => [
            'SELL',
            'STRONG_SELL',
            'INSTITUTIONAL_SELL',
            'EARLY SELL',
          ].contains((r.signal ?? '').toUpperCase()),
        )
        .length;
    final watchCount = results
        .where(
          (r) => ['WATCH', 'READY'].contains((r.signal ?? '').toUpperCase()),
        )
        .length;
    final qualCount = results.length;

    return DecisionCenterWidget(
      buyCount: buyCount,
      sellCount: sellCount,
      watchCount: watchCount,
      qualifiedCount: qualCount,
      totalScanned: totalScanned,
      onRefresh: () {
        _fetchSwingScans();
        _fetchIntradayScans();
      },
    );
  }

  Widget _buildFilterBar() {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 6),
      color: const Color(0xFF0B0E14),
      child: Row(
        children: [
          Expanded(
            child: SizedBox(
              height: 34,
              child: TextField(
                style: const TextStyle(color: Colors.white, fontSize: 12),
                decoration: InputDecoration(
                  hintText: 'Search symbol or sector...',
                  hintStyle: const TextStyle(color: Colors.grey, fontSize: 11),
                  prefixIcon: const Icon(
                    Icons.search,
                    size: 16,
                    color: Colors.grey,
                  ),
                  contentPadding: const EdgeInsets.symmetric(vertical: 0),
                  filled: true,
                  fillColor: const Color(0xFF161B22),
                  border: OutlineInputBorder(
                    borderRadius: BorderRadius.circular(8),
                    borderSide: BorderSide.none,
                  ),
                ),
                onChanged: (v) =>
                    setState(() => _searchQuery = v.toUpperCase()),
              ),
            ),
          ),
          const SizedBox(width: 8),
          DropdownButton<String>(
            value: _sortBy,
            dropdownColor: const Color(0xFF161B22),
            underline: const SizedBox(),
            items: _sortOptions
                .map(
                  (s) => DropdownMenuItem(
                    value: s,
                    child: Text(
                      'Sort: $s',
                      style: const TextStyle(
                        color: Colors.cyanAccent,
                        fontSize: 11,
                      ),
                    ),
                  ),
                )
                .toList(),
            onChanged: (v) {
              if (v != null) setState(() => _sortBy = v);
            },
          ),
        ],
      ),
    );
  }

  Widget _buildScannerConnectionNotice({
    required String error,
    required bool isLoading,
    required VoidCallback onRetry,
  }) {
    final isWaking =
        error.contains('Render is waking up') ||
        error.contains('Starting Cloud Server');
    return SingleChildScrollView(
      child: Center(
        child: Padding(
          padding: const EdgeInsets.all(24.0),
          child: Container(
            padding: const EdgeInsets.all(20.0),
            decoration: BoxDecoration(
              color: const Color(0xFF161B22),
              borderRadius: BorderRadius.circular(16),
              border: Border.all(
                color: isWaking
                    ? Colors.amberAccent.withValues(alpha: 0.5)
                    : Colors.redAccent.withValues(alpha: 0.3),
              ),
            ),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                Icon(
                  isWaking ? Icons.cloud_sync : Icons.wifi_off_rounded,
                  color: isWaking ? Colors.amberAccent : Colors.redAccent,
                  size: 44,
                ),
                const SizedBox(height: 12),
                Text(
                  isWaking ? 'Starting Cloud Server...' : 'Connection Notice',
                  style: TextStyle(
                    color: isWaking ? Colors.amberAccent : Colors.white,
                    fontSize: 16,
                    fontWeight: FontWeight.bold,
                  ),
                ),
                const SizedBox(height: 8),
                Text(
                  error,
                  textAlign: TextAlign.center,
                  style: const TextStyle(
                    color: Colors.white70,
                    fontSize: 12,
                    height: 1.4,
                  ),
                ),
                const SizedBox(height: 16),
                if (isWaking || isLoading)
                  const SizedBox(
                    width: 24,
                    height: 24,
                    child: CircularProgressIndicator(
                      strokeWidth: 2.5,
                      color: Colors.amberAccent,
                    ),
                  )
                else
                  ElevatedButton.icon(
                    onPressed: onRetry,
                    icon: const Icon(Icons.refresh, size: 16),
                    label: const Text('Retry Connection'),
                    style: ElevatedButton.styleFrom(
                      backgroundColor: Colors.blueAccent,
                      shape: RoundedRectangleBorder(
                        borderRadius: BorderRadius.circular(8),
                      ),
                    ),
                  ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  Widget _buildBody() {
    final datasets = ScannerScreen.buildTabDatasets(
      swingResults: _swingResponse?.qualifiedResults,
      intradayResults: _intradayResponse?.qualifiedResults,
      searchQuery: _searchQuery,
      heldSymbols: _heldSymbols,
      pendingOrderSymbols: _pendingOrderSymbols,
      sortBy: _sortBy,
    );

    return TabBarView(
      controller: _tabController,
      children: [
        _buildSwingScannerTab(datasets.swingList),
        _buildIntradayScannerTab(datasets.intradayList),
        _buildHighVolumeTab(datasets.volumeList),
        _buildBreakoutTab(datasets.breakoutList),
        _buildWatchlistTab(),
        _buildTodaysBestTab(datasets.todaysBestList),
      ],
    );
  }

  Widget _buildSwingScannerTab(List<ScanResultModel> list) {
    if (_isSwingLoading && _swingResponse == null) {
      return const ScannerLoadingShimmer();
    }

    if (_swingError != null && _swingResponse == null) {
      return _buildScannerConnectionNotice(
        error: _swingError!,
        isLoading: _isSwingLoading,
        onRetry: _fetchSwingScans,
      );
    }

    if (!_isSwingLoading && list.isEmpty) {
      return RefreshIndicator(
        onRefresh: _fetchSwingScans,
        child: LayoutBuilder(
          builder: (context, constraints) => SingleChildScrollView(
            physics: const AlwaysScrollableScrollPhysics(),
            child: SizedBox(
              height: constraints.maxHeight,
              child: _emptyState('No qualified opportunities available.'),
            ),
          ),
        ),
      );
    }

    return RefreshIndicator(
      onRefresh: _fetchSwingScans,
      child: ListView.builder(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.all(16),
        itemCount: list.length + 1,
        itemBuilder: (ctx, i) {
          if (i == list.length) {
            return AdvancedDiagnosticsWidget(response: _swingResponse);
          }
          final item = list[i];
          final isHeld = ScannerScreen.matchesPendingSymbolSet(
            item.symbol,
            _heldSymbols,
          );
          final isPending = ScannerScreen.matchesPendingSymbolSet(
            item.symbol,
            _pendingOrderSymbols,
          );

          return UnifiedScannerCard(
            item: item,
            rank: i + 1,
            scannerType: 'Swing',
            isHeld: isHeld,
            isPending: isPending,
            isStale: _swingResponse?.isStale ?? false,
            fallbackUsed: _swingResponse?.fallbackUsed ?? false,
            marketStatus: _swingResponse?.marketStatus ?? 'UNKNOWN',
            onTap: () => _openDetail(item),
            onCompareSelect: (selectedItem) {
              if (_compareItemA == null) {
                _compareItemA = selectedItem;
                ScaffoldMessenger.of(context).showSnackBar(
                  SnackBar(
                    content: Text(
                      'Selected ${selectedItem.symbol} for comparison. Tap another setup to compare.',
                    ),
                  ),
                );
              } else {
                _compareItemB = selectedItem;
                _showCompareModal(_compareItemA!, _compareItemB!);
                _compareItemA = null;
                _compareItemB = null;
              }
            },
          );
        },
      ),
    );
  }

  Widget _buildIntradayScannerTab(List<ScanResultModel> list) {
    if (_isIntradayLoading && _intradayResponse == null) {
      return const ScannerLoadingShimmer();
    }

    if (_intradayError != null && _intradayResponse == null) {
      return _buildScannerConnectionNotice(
        error: _intradayError!,
        isLoading: _isIntradayLoading,
        onRetry: _fetchIntradayScans,
      );
    }

    if (!_isIntradayLoading && list.isEmpty) {
      return RefreshIndicator(
        onRefresh: _fetchIntradayScans,
        child: LayoutBuilder(
          builder: (context, constraints) => SingleChildScrollView(
            physics: const AlwaysScrollableScrollPhysics(),
            child: SizedBox(
              height: constraints.maxHeight,
              child: _emptyState('No qualified opportunities available.'),
            ),
          ),
        ),
      );
    }

    return RefreshIndicator(
      onRefresh: _fetchIntradayScans,
      child: ListView.builder(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.all(16),
        itemCount: list.length + 1,
        itemBuilder: (ctx, i) {
          if (i == list.length) {
            return AdvancedDiagnosticsWidget(response: _intradayResponse);
          }
          final item = list[i];
          final isHeld = ScannerScreen.matchesPendingSymbolSet(
            item.symbol,
            _heldSymbols,
          );
          final isPending = ScannerScreen.matchesPendingSymbolSet(
            item.symbol,
            _pendingOrderSymbols,
          );

          return UnifiedScannerCard(
            item: item,
            rank: i + 1,
            scannerType: 'Intraday',
            isHeld: isHeld,
            isPending: isPending,
            isStale: _intradayResponse?.isStale ?? false,
            fallbackUsed: _intradayResponse?.fallbackUsed ?? false,
            marketStatus: _intradayResponse?.marketStatus ?? 'UNKNOWN',
            onTap: () => _openDetail(item),
            onCompareSelect: (selectedItem) {
              if (_compareItemA == null) {
                _compareItemA = selectedItem;
                ScaffoldMessenger.of(context).showSnackBar(
                  SnackBar(
                    content: Text(
                      'Selected ${selectedItem.symbol} for comparison. Tap another setup to compare.',
                    ),
                  ),
                );
              } else {
                _compareItemB = selectedItem;
                _showCompareModal(_compareItemA!, _compareItemB!);
                _compareItemA = null;
                _compareItemB = null;
              }
            },
          );
        },
      ),
    );
  }

  Widget _buildHighVolumeTab(List<ScanResultModel> list) {
    if (_isSwingLoading && _swingResponse == null) {
      return const ScannerLoadingShimmer();
    }
    if (_swingError != null && _swingResponse == null) {
      return _buildScannerConnectionNotice(
        error: _swingError!,
        isLoading: _isSwingLoading,
        onRetry: _fetchSwingScans,
      );
    }
    if (list.isEmpty)
      return _emptyState('No qualified opportunities available.');

    return ListView.builder(
      padding: const EdgeInsets.all(16),
      itemCount: list.length,
      itemBuilder: (ctx, i) {
        final item = list[i];
        return Card(
          color: const Color(0xFF161B22),
          margin: const EdgeInsets.only(bottom: 12),
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(14),
            side: BorderSide(color: Colors.blueAccent.withValues(alpha: 0.3)),
          ),
          child: InkWell(
            borderRadius: BorderRadius.circular(14),
            onTap: () => _openDetail(item),
            child: Padding(
              padding: const EdgeInsets.all(14),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    mainAxisAlignment: MainAxisAlignment.spaceBetween,
                    children: [
                      Text(
                        item.symbol,
                        style: const TextStyle(
                          color: Colors.white,
                          fontWeight: FontWeight.bold,
                          fontSize: 16,
                        ),
                      ),
                      Text(
                        'Volume: ${item.volume}',
                        style: const TextStyle(
                          color: Colors.blueAccent,
                          fontWeight: FontWeight.bold,
                          fontSize: 13,
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 8),
                  Text(
                    'Price: ${item.price != null ? "₹${item.price!.toStringAsFixed(2)}" : "--"} • Signal: ${item.displaySignal} • Sector: ${item.sector}',
                    style: const TextStyle(color: Colors.white, fontSize: 12),
                  ),
                  Text(
                    'AI Score: ${item.score != null ? item.score!.toStringAsFixed(1) : "--"} • Confidence: ${item.confidence != null ? "${item.confidence!.toStringAsFixed(1)}%" : "--"} • R:R: ${item.riskReward}',
                    style: const TextStyle(
                      color: Colors.greenAccent,
                      fontSize: 11,
                    ),
                  ),
                  Text(
                    'Trend: ${item.trend} • Data Timestamp: ${item.timestamp} • Rank: #${i + 1}',
                    style: const TextStyle(color: Colors.white70, fontSize: 10),
                  ),
                ],
              ),
            ),
          ),
        );
      },
    );
  }

  Widget _buildBreakoutTab(List<ScanResultModel> list) {
    if (_isSwingLoading && _swingResponse == null) {
      return const ScannerLoadingShimmer();
    }
    if (_swingError != null && _swingResponse == null) {
      return _buildScannerConnectionNotice(
        error: _swingError!,
        isLoading: _isSwingLoading,
        onRetry: _fetchSwingScans,
      );
    }
    if (list.isEmpty)
      return _emptyState('No qualified opportunities available.');

    return ListView.builder(
      padding: const EdgeInsets.all(16),
      itemCount: list.length,
      itemBuilder: (ctx, i) {
        final item = list[i];
        return Card(
          color: const Color(0xFF161B22),
          margin: const EdgeInsets.only(bottom: 12),
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(14),
            side: BorderSide(color: Colors.orangeAccent.withValues(alpha: 0.3)),
          ),
          child: InkWell(
            borderRadius: BorderRadius.circular(14),
            onTap: () => _openDetail(item),
            child: Padding(
              padding: const EdgeInsets.all(14),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    mainAxisAlignment: MainAxisAlignment.spaceBetween,
                    children: [
                      Text(
                        item.symbol,
                        style: const TextStyle(
                          color: Colors.white,
                          fontWeight: FontWeight.bold,
                          fontSize: 16,
                        ),
                      ),
                      Text(
                        'Trend: ${item.trend}',
                        style: const TextStyle(
                          color: Colors.orangeAccent,
                          fontWeight: FontWeight.bold,
                          fontSize: 13,
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 8),
                  Text(
                    'Entry: ${item.entry != null ? "₹${item.entry!.toStringAsFixed(2)}" : "--"} • Target 1: ${item.target1 != null ? "₹${item.target1!.toStringAsFixed(2)}" : "--"} • Stop Loss: ${item.stopLoss != null ? "₹${item.stopLoss!.toStringAsFixed(2)}" : "--"}',
                    style: const TextStyle(color: Colors.white, fontSize: 12),
                  ),
                  Text(
                    'Signal: ${item.displaySignal} • R:R: ${item.riskReward} • Volume: ${item.volume}',
                    style: const TextStyle(
                      color: Colors.cyanAccent,
                      fontSize: 11,
                    ),
                  ),
                  Text(
                    'AI Score: ${item.score != null ? item.score!.toStringAsFixed(1) : "--"} • Confidence: ${item.confidence != null ? "${item.confidence!.toStringAsFixed(1)}%" : "--"} • Grade: ${item.tradeGrade}',
                    style: const TextStyle(
                      color: Colors.greenAccent,
                      fontSize: 11,
                    ),
                  ),
                ],
              ),
            ),
          ),
        );
      },
    );
  }

  Widget _buildWatchlistOrderRow(OrderBookItemModel order) {
    final isBuy = order.action == 'BUY';
    final isSell = order.action == 'SELL';
    final actionColor = isBuy
        ? Colors.greenAccent
        : (isSell ? Colors.redAccent : Colors.white70);

    final isPartial = order.status == 'PARTIALLY_FILLED';
    final pendingDisplay = isPartial
        ? '${order.pendingQty}'
        : '${order.pendingQty ?? order.quantity}';

    final priceParts = <String>[order.orderType];
    if (order.price > 0) {
      priceParts.add('₹${order.price.toStringAsFixed(2)}');
    }
    if (order.triggerPrice > 0) {
      priceParts.add('Trig ₹${order.triggerPrice.toStringAsFixed(2)}');
    }

    return Padding(
      padding: const EdgeInsets.only(top: 8),
      child: Container(
        padding: const EdgeInsets.all(10),
        decoration: BoxDecoration(
          color: const Color(0xFF0D1117),
          borderRadius: BorderRadius.circular(10),
          border: Border.all(color: Colors.white10),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Container(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 6,
                    vertical: 2,
                  ),
                  decoration: BoxDecoration(
                    color: actionColor.withValues(alpha: 0.16),
                    borderRadius: BorderRadius.circular(4),
                  ),
                  child: Text(
                    order.action,
                    style: TextStyle(
                      color: actionColor,
                      fontWeight: FontWeight.bold,
                      fontSize: 10,
                    ),
                  ),
                ),
                const SizedBox(width: 8),
                Container(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 6,
                    vertical: 2,
                  ),
                  decoration: BoxDecoration(
                    color: Colors.amberAccent.withValues(alpha: 0.14),
                    borderRadius: BorderRadius.circular(4),
                  ),
                  child: Text(
                    order.status,
                    style: const TextStyle(
                      color: Colors.amberAccent,
                      fontWeight: FontWeight.bold,
                      fontSize: 10,
                    ),
                  ),
                ),
                const Spacer(),
                Text(
                  priceParts.join(' • '),
                  style: const TextStyle(color: Colors.white70, fontSize: 11),
                ),
              ],
            ),
            const SizedBox(height: 6),
            Row(
              mainAxisAlignment: MainAxisAlignment.spaceBetween,
              children: [
                Text(
                  isPartial
                      ? 'Pending Qty: $pendingDisplay (Filled: ${order.filledQty ?? 0}/${order.quantity})'
                      : 'Pending Qty: $pendingDisplay',
                  style: const TextStyle(color: Colors.white70, fontSize: 11),
                ),
                if (order.timestamp.isNotEmpty)
                  Text(
                    order.timestamp,
                    style: const TextStyle(color: Colors.white54, fontSize: 10),
                  ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildWatchlistSectionHeader({
    required String title,
    required Color accentColor,
    String? badgeText,
  }) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 10),
      child: Row(
        children: [
          Container(
            width: 3,
            height: 16,
            decoration: BoxDecoration(
              color: accentColor,
              borderRadius: BorderRadius.circular(2),
            ),
          ),
          const SizedBox(width: 8),
          Text(
            title,
            style: TextStyle(
              color: accentColor,
              fontWeight: FontWeight.bold,
              fontSize: 12,
              letterSpacing: 0.8,
            ),
          ),
          if (badgeText != null && badgeText.isNotEmpty) ...[
            const Spacer(),
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
              decoration: BoxDecoration(
                color: accentColor.withValues(alpha: 0.14),
                borderRadius: BorderRadius.circular(8),
                border: Border.all(color: accentColor.withValues(alpha: 0.35)),
              ),
              child: Text(
                badgeText,
                style: TextStyle(
                  color: accentColor,
                  fontWeight: FontWeight.bold,
                  fontSize: 10,
                ),
              ),
            ),
          ],
        ],
      ),
    );
  }

  Widget _buildSectionStatusCard({
    required IconData icon,
    required Color iconColor,
    required String title,
    required String subtitle,
    bool showRetry = false,
    VoidCallback? onRetry,
  }) {
    return Card(
      color: const Color(0xFF161B22),
      margin: const EdgeInsets.only(bottom: 12),
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(14),
        side: const BorderSide(color: Colors.white12),
      ),
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          children: [
            Icon(icon, color: iconColor, size: 32),
            const SizedBox(height: 10),
            Text(
              title,
              textAlign: TextAlign.center,
              style: const TextStyle(
                color: Colors.white,
                fontWeight: FontWeight.bold,
                fontSize: 14,
              ),
            ),
            const SizedBox(height: 6),
            Text(
              subtitle,
              textAlign: TextAlign.center,
              style: const TextStyle(color: Colors.white70, fontSize: 12),
            ),
            if (showRetry && onRetry != null) ...[
              const SizedBox(height: 12),
              ElevatedButton.icon(
                onPressed: onRetry,
                icon: const Icon(Icons.refresh, size: 16),
                label: const Text('Retry'),
              ),
            ],
          ],
        ),
      ),
    );
  }

  Widget _buildLiveHoldingCard(LiveHoldingItemModel holding) {
    final pnl = holding.totalPnl ?? holding.unrealizedPnl;
    final pnlColor = (pnl ?? 0.0) >= 0 ? Colors.greenAccent : Colors.redAccent;
    final pnlSign = (pnl ?? 0.0) >= 0 ? '+' : '';

    return Card(
      color: const Color(0xFF161B22),
      margin: const EdgeInsets.only(bottom: 12),
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(14),
        side: BorderSide(color: Colors.greenAccent.withValues(alpha: 0.3)),
      ),
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                const Icon(
                  Icons.account_balance_wallet_outlined,
                  color: Colors.greenAccent,
                  size: 18,
                ),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    holding.symbol,
                    style: const TextStyle(
                      color: Colors.white,
                      fontWeight: FontWeight.bold,
                      fontSize: 15,
                    ),
                  ),
                ),
                if (holding.exchange != null) ...[
                  Container(
                    padding: const EdgeInsets.symmetric(
                      horizontal: 7,
                      vertical: 3,
                    ),
                    decoration: BoxDecoration(
                      color: Colors.cyanAccent.withValues(alpha: 0.14),
                      borderRadius: BorderRadius.circular(8),
                    ),
                    child: Text(
                      holding.exchange!,
                      style: const TextStyle(
                        color: Colors.cyanAccent,
                        fontWeight: FontWeight.bold,
                        fontSize: 10,
                      ),
                    ),
                  ),
                  const SizedBox(width: 6),
                ],
                Container(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 8,
                    vertical: 3,
                  ),
                  decoration: BoxDecoration(
                    color: Colors.greenAccent.withValues(alpha: 0.14),
                    borderRadius: BorderRadius.circular(8),
                  ),
                  child: const Text(
                    'LIVE HOLDING',
                    style: TextStyle(
                      color: Colors.greenAccent,
                      fontWeight: FontWeight.bold,
                      fontSize: 10,
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 10),
            Row(
              mainAxisAlignment: MainAxisAlignment.spaceBetween,
              children: [
                Text(
                  'Qty: ${holding.qty}',
                  style: const TextStyle(color: Colors.white70, fontSize: 12),
                ),
                Text(
                  'Avg: ₹${holding.avgPrice.toStringAsFixed(2)}',
                  style: const TextStyle(color: Colors.white70, fontSize: 12),
                ),
                Text(
                  'LTP: ₹${holding.ltp.toStringAsFixed(2)}',
                  style: const TextStyle(
                    color: Colors.white,
                    fontWeight: FontWeight.w600,
                    fontSize: 12,
                  ),
                ),
              ],
            ),
            if (pnl != null) ...[
              const SizedBox(height: 6),
              Text(
                'P&L: $pnlSign₹${pnl.toStringAsFixed(2)}',
                style: TextStyle(
                  color: pnlColor,
                  fontWeight: FontWeight.bold,
                  fontSize: 12,
                ),
              ),
            ],
          ],
        ),
      ),
    );
  }

  List<Widget> _buildLiveHoldingsSectionWidgets() {
    final String? badgeText;
    if (_holdingsStatus == LiveHoldingsFetchStatus.loaded) {
      final brokerTag = (_holdingsActiveBroker ?? '').trim().toUpperCase();
      badgeText = brokerTag.isNotEmpty
          ? 'LIVE_BROKER • $brokerTag'
          : 'LIVE_BROKER';
    } else {
      badgeText = null;
    }

    final widgets = <Widget>[
      _buildWatchlistSectionHeader(
        title: 'LIVE HOLDINGS',
        accentColor: Colors.greenAccent,
        badgeText: badgeText,
      ),
    ];

    if (_holdingsStatus == LiveHoldingsFetchStatus.loading &&
        _liveHoldings.isEmpty) {
      widgets.add(
        const Padding(
          padding: EdgeInsets.symmetric(vertical: 20),
          child: Center(
            child: CircularProgressIndicator(color: Colors.greenAccent),
          ),
        ),
      );
      return widgets;
    }

    switch (_holdingsStatus) {
      case LiveHoldingsFetchStatus.brokerUnconfigured:
        widgets.add(
          _buildSectionStatusCard(
            icon: Icons.link_off,
            iconColor: Colors.amberAccent,
            title: 'Holdings Unavailable — Broker Not Configured',
            subtitle:
                _holdingsMessage ??
                'Live broker credentials are not configured.',
            showRetry: true,
            onRetry: _isHoldingsFetching ? null : _fetchWatchlistHoldings,
          ),
        );
        return widgets;
      case LiveHoldingsFetchStatus.brokerUnsupported:
        widgets.add(
          _buildSectionStatusCard(
            icon: Icons.block,
            iconColor: Colors.amberAccent,
            title: 'Live Holdings Unsupported for Active Broker',
            subtitle:
                _holdingsMessage ??
                'Selected broker does not support live holdings.',
            showRetry: true,
            onRetry: _isHoldingsFetching ? null : _fetchWatchlistHoldings,
          ),
        );
        return widgets;
      case LiveHoldingsFetchStatus.brokerAuthError:
        widgets.add(
          _buildSectionStatusCard(
            icon: Icons.lock_outline,
            iconColor: Colors.orangeAccent,
            title: 'Holdings Authentication Required',
            subtitle:
                _holdingsMessage ??
                'Reconnect your broker session to view live holdings.',
            showRetry: true,
            onRetry: _isHoldingsFetching ? null : _fetchWatchlistHoldings,
          ),
        );
        return widgets;
      case LiveHoldingsFetchStatus.brokerUnavailable:
        widgets.add(
          _buildSectionStatusCard(
            icon: Icons.cloud_off,
            iconColor: Colors.redAccent,
            title: 'Live Holdings Provider Unavailable',
            subtitle:
                _holdingsMessage ??
                'Live holdings provider is currently unavailable.',
            showRetry: true,
            onRetry: _isHoldingsFetching ? null : _fetchWatchlistHoldings,
          ),
        );
        return widgets;
      case LiveHoldingsFetchStatus.unknownConnection:
        widgets.add(
          _buildSectionStatusCard(
            icon: Icons.help_outline,
            iconColor: Colors.amberAccent,
            title: 'Holdings Connection Unverified',
            subtitle:
                _holdingsMessage ??
                'Unable to verify live broker holdings status.',
            showRetry: true,
            onRetry: _isHoldingsFetching ? null : _fetchWatchlistHoldings,
          ),
        );
        return widgets;
      case LiveHoldingsFetchStatus.error:
        widgets.add(
          _buildSectionStatusCard(
            icon: Icons.error_outline,
            iconColor: Colors.redAccent,
            title: 'Unable to Load Live Holdings',
            subtitle:
                _holdingsMessage ??
                'Live holdings endpoint unavailable or network error.',
            showRetry: true,
            onRetry: _isHoldingsFetching ? null : _fetchWatchlistHoldings,
          ),
        );
        return widgets;
      case LiveHoldingsFetchStatus.initial:
      case LiveHoldingsFetchStatus.loading:
      case LiveHoldingsFetchStatus.loaded:
        break;
    }

    if (_liveHoldings.isEmpty) {
      widgets.add(
        _buildSectionStatusCard(
          icon: Icons.account_balance_wallet_outlined,
          iconColor: Colors.greenAccent,
          title: 'No live holdings.',
          subtitle: 'No live holdings in your broker account.',
        ),
      );
      return widgets;
    }

    widgets.addAll(_liveHoldings.map(_buildLiveHoldingCard));
    return widgets;
  }

  List<Widget> _buildPendingOrdersSectionWidgets() {
    final widgets = <Widget>[
      _buildWatchlistSectionHeader(
        title: 'PENDING ORDERS',
        accentColor: Colors.amberAccent,
      ),
    ];

    if (_watchlistStatus == WatchlistFetchStatus.loading &&
        _pendingOrders.isEmpty) {
      widgets.add(
        const Padding(
          padding: EdgeInsets.symmetric(vertical: 20),
          child: Center(
            child: CircularProgressIndicator(color: Colors.amberAccent),
          ),
        ),
      );
      return widgets;
    }

    switch (_watchlistStatus) {
      case WatchlistFetchStatus.brokerUnconfigured:
        widgets.add(
          _buildSectionStatusCard(
            icon: Icons.link_off,
            iconColor: Colors.amberAccent,
            title: 'Broker Not Configured',
            subtitle:
                _watchlistMessage ??
                'Live broker credentials are not configured or connected.',
            showRetry: true,
            onRetry: _isWatchlistFetching ? null : _fetchWatchlistOrders,
          ),
        );
        return widgets;
      case WatchlistFetchStatus.brokerAuthError:
        widgets.add(
          _buildSectionStatusCard(
            icon: Icons.lock_outline,
            iconColor: Colors.orangeAccent,
            title: 'Authentication Required',
            subtitle:
                _watchlistMessage ??
                'Reconnect your broker session to view live pending orders.',
            showRetry: true,
            onRetry: _isWatchlistFetching ? null : _fetchWatchlistOrders,
          ),
        );
        return widgets;
      case WatchlistFetchStatus.brokerUnavailable:
        widgets.add(
          _buildSectionStatusCard(
            icon: Icons.cloud_off,
            iconColor: Colors.redAccent,
            title: 'Broker / Provider Unavailable',
            subtitle:
                _watchlistMessage ??
                'Live order book provider is currently unavailable.',
            showRetry: true,
            onRetry: _isWatchlistFetching ? null : _fetchWatchlistOrders,
          ),
        );
        return widgets;
      case WatchlistFetchStatus.unknownConnection:
        widgets.add(
          _buildSectionStatusCard(
            icon: Icons.help_outline,
            iconColor: Colors.amberAccent,
            title: 'Broker Connection Unverified',
            subtitle:
                _watchlistMessage ??
                'Unable to verify live broker connection status.',
            showRetry: true,
            onRetry: _isWatchlistFetching ? null : _fetchWatchlistOrders,
          ),
        );
        return widgets;
      case WatchlistFetchStatus.error:
        widgets.add(
          _buildSectionStatusCard(
            icon: Icons.error_outline,
            iconColor: Colors.redAccent,
            title: 'Unable to Load Pending Orders',
            subtitle: _watchlistMessage ?? 'Network or API error occurred.',
            showRetry: true,
            onRetry: _isWatchlistFetching ? null : _fetchWatchlistOrders,
          ),
        );
        return widgets;
      case WatchlistFetchStatus.initial:
      case WatchlistFetchStatus.loading:
      case WatchlistFetchStatus.loaded:
        break;
    }

    final groups = ScannerScreen.groupPendingOrdersBySymbol(_pendingOrders);
    if (groups.isEmpty) {
      widgets.add(
        _buildSectionStatusCard(
          icon: Icons.hourglass_empty,
          iconColor: Colors.cyanAccent,
          title: 'No active pending orders.',
          subtitle: 'No Live Broker pending orders were found.',
        ),
      );
      return widgets;
    }

    for (final group in groups) {
      widgets.add(
        Card(
          color: const Color(0xFF161B22),
          margin: const EdgeInsets.only(bottom: 12),
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(14),
            side: BorderSide(color: Colors.amberAccent.withValues(alpha: 0.3)),
          ),
          child: Padding(
            padding: const EdgeInsets.all(14),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    const Icon(
                      Icons.pending_actions,
                      color: Colors.amberAccent,
                      size: 18,
                    ),
                    const SizedBox(width: 8),
                    Expanded(
                      child: Text(
                        group.displaySymbol,
                        style: const TextStyle(
                          color: Colors.white,
                          fontWeight: FontWeight.bold,
                          fontSize: 15,
                        ),
                      ),
                    ),
                    Container(
                      padding: const EdgeInsets.symmetric(
                        horizontal: 8,
                        vertical: 3,
                      ),
                      decoration: BoxDecoration(
                        color: Colors.amberAccent.withValues(alpha: 0.14),
                        borderRadius: BorderRadius.circular(8),
                      ),
                      child: const Text(
                        'PENDING ORDER',
                        style: TextStyle(
                          color: Colors.amberAccent,
                          fontWeight: FontWeight.bold,
                          fontSize: 10,
                        ),
                      ),
                    ),
                    if (group.orders.length > 1) ...[
                      const SizedBox(width: 6),
                      Container(
                        padding: const EdgeInsets.symmetric(
                          horizontal: 7,
                          vertical: 3,
                        ),
                        decoration: BoxDecoration(
                          color: Colors.cyanAccent.withValues(alpha: 0.14),
                          borderRadius: BorderRadius.circular(8),
                        ),
                        child: Text(
                          '${group.orders.length} orders',
                          style: const TextStyle(
                            color: Colors.cyanAccent,
                            fontWeight: FontWeight.bold,
                            fontSize: 10,
                          ),
                        ),
                      ),
                    ],
                  ],
                ),
                ...group.orders.map(_buildWatchlistOrderRow),
              ],
            ),
          ),
        ),
      );
    }
    return widgets;
  }

  Widget _buildWatchlistTab() {
    return RefreshIndicator(
      onRefresh: _fetchWatchlistData,
      child: ListView(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.all(16),
        children: [
          ..._buildLiveHoldingsSectionWidgets(),
          const SizedBox(height: 8),
          ..._buildPendingOrdersSectionWidgets(),
        ],
      ),
    );
  }

  Widget _buildTodaysBestTab(List<ScanResultModel> list) {
    if (_isSwingLoading && _swingResponse == null) {
      return const ScannerLoadingShimmer();
    }
    if (_swingError != null && _swingResponse == null) {
      return _buildScannerConnectionNotice(
        error: _swingError!,
        isLoading: _isSwingLoading,
        onRetry: _fetchSwingScans,
      );
    }
    if (list.isEmpty)
      return _emptyState(
        'No qualified BUY/STRONG_BUY opportunities available.',
      );

    return ListView.builder(
      padding: const EdgeInsets.all(16),
      itemCount: list.length,
      itemBuilder: (ctx, i) {
        final item = list[i];
        final entryVal = item.entry;
        final t1Val = item.target1;
        final String t1DistancePct =
            (entryVal != null && t1Val != null && entryVal > 0 && t1Val > 0)
            ? '${((t1Val - entryVal) / entryVal * 100).toStringAsFixed(2)}% to T1'
            : 'T1: N/A';
        final String rationaleText = item.whySelected.isNotEmpty
            ? item.whySelected.join(' • ')
            : (item.reasons.isNotEmpty
                  ? item.reasons.join(' • ')
                  : 'Score: ${item.score != null ? item.score!.toStringAsFixed(1) : "--"} | Trend: ${item.trend} | Vol: ${item.volume}');

        return Card(
          color: const Color(0xFF161B22),
          margin: const EdgeInsets.only(bottom: 12),
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(14),
            side: BorderSide(color: Colors.greenAccent.withValues(alpha: 0.4)),
          ),
          child: InkWell(
            borderRadius: BorderRadius.circular(14),
            onTap: () => _openDetail(item),
            child: Padding(
              padding: const EdgeInsets.all(14),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    mainAxisAlignment: MainAxisAlignment.spaceBetween,
                    children: [
                      Row(
                        children: [
                          CircleAvatar(
                            radius: 14,
                            backgroundColor: Colors.greenAccent,
                            child: Text(
                              '#${i + 1}',
                              style: const TextStyle(
                                color: Colors.black,
                                fontWeight: FontWeight.bold,
                                fontSize: 11,
                              ),
                            ),
                          ),
                          const SizedBox(width: 10),
                          Text(
                            item.symbol,
                            style: const TextStyle(
                              color: Colors.white,
                              fontWeight: FontWeight.bold,
                              fontSize: 16,
                            ),
                          ),
                        ],
                      ),
                      Text(
                        'AI Score: ${item.score != null ? item.score!.toStringAsFixed(1) : "--"}',
                        style: const TextStyle(
                          color: Colors.greenAccent,
                          fontWeight: FontWeight.bold,
                          fontSize: 14,
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 8),
                  Text(
                    'Signal: ${item.displaySignal} • Confidence: ${item.confidence != null ? "${item.confidence!.toStringAsFixed(1)}%" : "--"} • Sector: ${item.sector}',
                    style: const TextStyle(color: Colors.white, fontSize: 12),
                  ),
                  Text(
                    'Entry: ${entryVal != null ? "₹${entryVal.toStringAsFixed(2)}" : "--"} • T1: ${t1Val != null ? "₹${t1Val.toStringAsFixed(2)}" : "--"} ($t1DistancePct) • Risk: ${item.riskGrade}',
                    style: const TextStyle(
                      color: Colors.cyanAccent,
                      fontSize: 11,
                    ),
                  ),
                  const SizedBox(height: 4),
                  Text(
                    'Rationale: $rationaleText',
                    style: const TextStyle(
                      color: Colors.white70,
                      fontSize: 11,
                      fontStyle: FontStyle.italic,
                    ),
                  ),
                ],
              ),
            ),
          ),
        );
      },
    );
  }

  static Widget _emptyState(String text) {
    return Center(
      child: Text(text, style: const TextStyle(color: Colors.grey)),
    );
  }
}
