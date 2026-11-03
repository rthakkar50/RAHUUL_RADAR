import 'dart:async';
import 'package:flutter/material.dart';
import '../../../core/bus/live_data_bus.dart';
import '../../../data/models/scan_response_model.dart';
import '../../../data/models/scan_result_model.dart';
import '../../../data/repositories/scanner_repository.dart';
import '../../widgets/scanner_loading_shimmer.dart';
import '../stock_detail/stock_detail_screen.dart';
import 'widgets/scanner_summary_panel.dart';
import '../../widgets/decision_center_widget.dart';
import '../../widgets/unified_scanner_card.dart';
import '../../widgets/footer_status_widget.dart';

class ScannerScreen extends StatefulWidget {
  const ScannerScreen({super.key});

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

  static bool isSupportedSwingSignal(String rawSignal) {
    return supportedSwingSignals.contains(rawSignal.trim().toUpperCase());
  }

  @override
  State<ScannerScreen> createState() => _ScannerScreenState();
}

class _ScannerScreenState extends State<ScannerScreen> with SingleTickerProviderStateMixin {
  final ScannerRepository _repository = ScannerRepository();
  ScanResponseModel? _swingResponse;
  ScanResponseModel? _intradayResponse;
  bool _isSwingLoading = false;
  bool _isIntradayLoading = false;
  String? _swingError;
  String? _intradayError;
  Timer? _autoRefreshTimer;
  StreamSubscription? _busSubscription;
  late TabController _tabController;

  String _selectedUniverse = 'NIFTY 200';
  final List<String> _universes = ['NIFTY 200', 'F&O Stocks', 'NIFTY 500'];

  String _sortBy = 'AI Score';
  final List<String> _sortOptions = ['AI Score', 'Confidence', 'Volume', 'R:R', 'Risk'];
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
      if (_tabController.index == 0) {
        _selectedUniverse = 'NIFTY 200';
      } else if (_tabController.index == 1) {
        _selectedUniverse = 'F&O Stocks';
        if (_intradayResponse == null) {
          _fetchIntradayScans();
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
      shape: const RoundedRectangleBorder(borderRadius: BorderRadius.vertical(top: Radius.circular(20))),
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
                  const Text('Scanner Setup Comparison', style: TextStyle(color: Colors.white, fontWeight: FontWeight.bold, fontSize: 16)),
                  IconButton(icon: const Icon(Icons.close, color: Colors.grey), onPressed: () => Navigator.pop(context)),
                ],
              ),
              const Divider(color: Colors.white10),
              Table(
                border: TableBorder.all(color: Colors.white10, borderRadius: BorderRadius.circular(8)),
                children: [
                  TableRow(
                    children: [
                      _tableCell('Metric', isHeader: true),
                      _tableCell(a.symbol, isHeader: true, col: Colors.cyanAccent),
                      _tableCell(b.symbol, isHeader: true, col: Colors.amberAccent),
                    ],
                  ),
                  TableRow(children: [_tableCell('AI Score'), _tableCell('${a.score}'), _tableCell('${b.score}')]),
                  TableRow(children: [_tableCell('Confidence'), _tableCell('${a.confidence}%'), _tableCell('${b.confidence}%')]),
                  TableRow(children: [_tableCell('Signal'), _tableCell(a.displaySignal, col: Colors.greenAccent), _tableCell(b.displaySignal, col: Colors.greenAccent)]),
                  TableRow(children: [_tableCell('Risk Reward'), _tableCell(a.riskReward), _tableCell(b.riskReward)]),
                  TableRow(children: [_tableCell('Volume'), _tableCell(a.volume), _tableCell(b.volume)]),
                ],
              ),
            ],
          ),
        );
      },
    );
  }

  Widget _tableCell(String text, {bool isHeader = false, Color col = Colors.white}) {
    return Padding(
      padding: const EdgeInsets.all(8),
      child: Text(
        text,
        style: TextStyle(
          color: isHeader ? (col == Colors.white ? Colors.cyanAccent : col) : col,
          fontWeight: isHeader ? FontWeight.bold : FontWeight.normal,
          fontSize: isHeader ? 12 : 11,
        ),
      ),
    );
  }

  Widget _buildHeaderStatusSubtitle() {
    final bool isIntradayTab = _tabController.index == 1;
    final ScanResponseModel? resp = isIntradayTab ? _intradayResponse : _swingResponse;
    final String? err = isIntradayTab ? _intradayError : _swingError;

    if (err != null && resp != null) {
      return Text(
        'REFRESH FAILED ⚠️ • Cached (${resp.formattedCacheAge} old)',
        overflow: TextOverflow.ellipsis,
        style: const TextStyle(fontSize: 10, color: Colors.redAccent, fontWeight: FontWeight.w600),
      );
    }

    if (resp == null) {
      return Text(
        err != null ? 'OFFLINE • Connection Failed' : 'CONNECTING • Verifying Telemetry...',
        overflow: TextOverflow.ellipsis,
        style: TextStyle(fontSize: 10, color: err != null ? Colors.redAccent : Colors.grey),
      );
    }

    final bool isTrulyLive = !resp.isStale &&
        !resp.fallbackUsed &&
        resp.paytmAuthenticated &&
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
        : (resp.marketStatus.toUpperCase() == 'OPEN' ? 'SNAPSHOT' : 'MARKET ${resp.marketStatus.toUpperCase()}');
    final String providerLabel = resp.fallbackUsed ? 'Yahoo Fallback' : resp.provider;
    final String authLabel = resp.paytmAuthenticated ? 'Paytm Auth' : 'Paytm Unauth';

    return Text(
      '$stateLabel • $providerLabel • $authLabel',
      overflow: TextOverflow.ellipsis,
      style: TextStyle(
        fontSize: 10,
        color: resp.isStale || resp.fallbackUsed || !resp.paytmAuthenticated
            ? Colors.amberAccent
            : Colors.white70,
      ),
    );
  }

  Widget _buildDataIntegrityBanner() {
    final bool isIntradayTab = _tabController.index == 1;
    final ScanResponseModel? resp = isIntradayTab ? _intradayResponse : _swingResponse;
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
              const Icon(Icons.error_outline, color: Colors.redAccent, size: 16),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  'REFRESH FAILED: Showing last cached results from ${resp.timestamp} (Age: ${resp.formattedCacheAge}). Old results are NOT live.',
                  style: const TextStyle(color: Colors.redAccent, fontSize: 10, fontWeight: FontWeight.w700),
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

    final bool needsSafetyBanner = resp.isStale ||
        resp.fallbackUsed ||
        !resp.paytmAuthenticated ||
        resp.marketStatus.toUpperCase() != 'OPEN' ||
        resp.providerHealth.toUpperCase() != 'HEALTHY';

    if (needsSafetyBanner) {
      final List<String> notices = [];
      if (resp.isStale) {
        notices.add('STALE DATA (${resp.formattedCacheAge} old • Scan: ${resp.timestamp}) — Cached signals are NOT actionable live signals.');
      } else {
        notices.add('Scan Time: ${resp.timestamp} (Age: ${resp.formattedCacheAge})');
      }
      if (!resp.paytmAuthenticated) {
        notices.add('Paytm Money: Unauthenticated (401)');
      }
      if (resp.fallbackUsed) {
        notices.add('Provider: ${resp.provider}');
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
            border: Border.all(color: Colors.amberAccent.withValues(alpha: 0.5)),
          ),
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Padding(
                padding: EdgeInsets.only(top: 1),
                child: Icon(Icons.warning_amber_rounded, color: Colors.amberAccent, size: 15),
              ),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  notices.join(' • '),
                  style: const TextStyle(color: Colors.amberAccent, fontSize: 10, fontWeight: FontWeight.w600, height: 1.3),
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
    final ScanResponseModel? activeResponse = isIntradayTab ? _intradayResponse : _swingResponse;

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
          DropdownButton<String>(
            value: _selectedUniverse,
            dropdownColor: const Color(0xFF161B22),
            underline: const SizedBox(),
            items: _universes.map((u) => DropdownMenuItem(value: u, child: Text(u, style: const TextStyle(color: Colors.cyanAccent, fontSize: 11, fontWeight: FontWeight.bold)))).toList(),
            onChanged: (v) {
              if (v != null) setState(() => _selectedUniverse = v);
            },
          ),
          IconButton(
            icon: const Icon(Icons.refresh),
            onPressed: (_isSwingLoading || _isIntradayLoading) ? null : () {
              if (_tabController.index == 1) {
                _fetchIntradayScans();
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
    final buyCount = results.where((r) => ['BUY', 'STRONG_BUY', 'INSTITUTIONAL_BUY'].contains(r.signal.toUpperCase())).length;
    final sellCount = results.where((r) => ['SELL', 'STRONG_SELL', 'INSTITUTIONAL_SELL', 'EARLY SELL'].contains(r.signal.toUpperCase())).length;
    final watchCount = results.where((r) => ['WATCH', 'READY'].contains(r.signal.toUpperCase())).length;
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
                  prefixIcon: const Icon(Icons.search, size: 16, color: Colors.grey),
                  contentPadding: const EdgeInsets.symmetric(vertical: 0),
                  filled: true,
                  fillColor: const Color(0xFF161B22),
                  border: OutlineInputBorder(borderRadius: BorderRadius.circular(8), borderSide: BorderSide.none),
                ),
                onChanged: (v) => setState(() => _searchQuery = v.toUpperCase()),
              ),
            ),
          ),
          const SizedBox(width: 8),
          DropdownButton<String>(
            value: _sortBy,
            dropdownColor: const Color(0xFF161B22),
            underline: const SizedBox(),
            items: _sortOptions.map((s) => DropdownMenuItem(value: s, child: Text('Sort: $s', style: const TextStyle(color: Colors.cyanAccent, fontSize: 11)))).toList(),
            onChanged: (v) {
              if (v != null) setState(() => _sortBy = v);
            },
          ),
        ],
      ),
    );
  }

  Widget _buildBody() {
    final bool isIntradayTab = _tabController.index == 1;
    final bool isLoading = isIntradayTab ? _isIntradayLoading : _isSwingLoading;
    final String? error = isIntradayTab ? _intradayError : _swingError;
    final ScanResponseModel? response = isIntradayTab ? _intradayResponse : _swingResponse;

    if (isLoading && response == null) {
      return const ScannerLoadingShimmer();
    }

    if (error != null && response == null) {
      final isWaking = error.contains('Render is waking up') || error.contains('Starting Cloud Server');
      return Center(
        child: Padding(
          padding: const EdgeInsets.all(24.0),
          child: Container(
            padding: const EdgeInsets.all(20.0),
            decoration: BoxDecoration(
              color: const Color(0xFF161B22),
              borderRadius: BorderRadius.circular(16),
              border: Border.all(color: isWaking ? Colors.amberAccent.withValues(alpha: 0.5) : Colors.redAccent.withValues(alpha: 0.3)),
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
                  style: const TextStyle(color: Colors.white70, fontSize: 12, height: 1.4),
                ),
                const SizedBox(height: 16),
                if (isWaking)
                  const SizedBox(
                    width: 24,
                    height: 24,
                    child: CircularProgressIndicator(strokeWidth: 2.5, color: Colors.amberAccent),
                  )
                else
                  ElevatedButton.icon(
                    onPressed: () {
                      _fetchSwingScans();
                      _fetchIntradayScans();
                    },
                    icon: const Icon(Icons.refresh, size: 16),
                    label: const Text('Retry Connection'),
                    style: ElevatedButton.styleFrom(
                      backgroundColor: Colors.blueAccent,
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                    ),
                  ),
              ],
            ),
          ),
        ),
      );
    }

    final swingAll = _swingResponse?.qualifiedResults ?? [];
    final swingFiltered = swingAll.where((r) => r.symbol.contains(_searchQuery) || r.sector.contains(_searchQuery)).toList();

    final intradayAll = _intradayResponse?.qualifiedResults ?? [];
    final intradayFiltered = intradayAll.where((r) => r.symbol.contains(_searchQuery) || r.sector.contains(_searchQuery)).toList();

    // DATA SOURCE: /api/v1/scanner/swing
    final swingList = swingFiltered.where((r) {
      return ScannerScreen.isSupportedSwingSignal(r.signal);
    }).toList();

    // DATA SOURCE: /api/v1/scanner/intraday
    final intradayList = intradayFiltered;

    // DATA SOURCE: /api/v1/scanner/swing
    final volumeList = swingFiltered.where((r) {
      if (r.volume == 'N/A' || r.volume.isEmpty) return false;
      if (r.volume.contains('+') || r.volume.contains('x') || r.volume.contains('M') || r.volume.contains('K')) return true;
      final volVal = double.tryParse(r.volume.replaceAll(',', '').trim()) ?? 0;
      return volVal > 100000;
    }).toList();

    // DATA SOURCE: /api/v1/scanner/swing
    final breakoutList = swingFiltered.where((r) => r.trend.toUpperCase().contains('BREAKOUT') || r.trend.toUpperCase().contains('BUILDUP') || r.trend.toUpperCase().contains('BULLISH')).toList();

    // DATA SOURCE: /api/v1/scanner/swing
    final watchlistList = swingFiltered.where((r) => _heldSymbols.contains(r.symbol) || _pendingOrderSymbols.contains(r.symbol)).toList();

    // DATA SOURCE: /api/v1/scanner/swing — Filter Today's Best to BUY / STRONG_BUY only
    final buyOnlyList = swingFiltered.where((r) {
      final sig = r.signal.toUpperCase();
      return sig == 'BUY' || sig == 'STRONG_BUY' || sig == 'INSTITUTIONAL_BUY';
    }).toList();
    final sortedList = List<ScanResultModel>.from(buyOnlyList)
      ..sort((a, b) {
        int cmpScore = b.score.compareTo(a.score);
        if (cmpScore != 0) return cmpScore;
        int cmpConf = b.confidence.compareTo(a.confidence);
        if (cmpConf != 0) return cmpConf;
        return b.riskReward.compareTo(a.riskReward);
      });
    final todaysBestList = sortedList.take(10).toList();

    return TabBarView(
      controller: _tabController,
      children: [
        _buildSwingScannerTab(swingList),
        _buildIntradayScannerTab(intradayList),
        _buildHighVolumeTab(volumeList),
        _buildBreakoutTab(breakoutList),
        _buildWatchlistTab(watchlistList),
        _buildTodaysBestTab(todaysBestList),
      ],
    );
  }

  Widget _loadingState(String msg) {
    return Center(
      child: Column(
        mainAxisAlignment: MainAxisAlignment.center,
        children: [
          const CircularProgressIndicator(color: Colors.cyanAccent),
          const SizedBox(height: 12),
          Text(msg, style: const TextStyle(color: Colors.cyanAccent, fontWeight: FontWeight.bold, fontSize: 13)),
        ],
      ),
    );
  }

  Widget _buildSwingScannerTab(List<ScanResultModel> list) {
    if (_isSwingLoading && list.isEmpty) {
      return _loadingState('Loading Scanner...');
    }

    if (!_isSwingLoading && list.isEmpty) {
      return _emptyState('No qualified opportunities available.');
    }

    return ListView.builder(
      padding: const EdgeInsets.all(16),
      itemCount: list.length + 1,
      itemBuilder: (ctx, i) {
        if (i == list.length) {
          return AdvancedDiagnosticsWidget(response: _swingResponse);
        }
        final item = list[i];
        final isHeld = _heldSymbols.contains(item.symbol);
        final isPending = _pendingOrderSymbols.contains(item.symbol);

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
              ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Selected ${selectedItem.symbol} for comparison. Tap another setup to compare.')));
            } else {
              _compareItemB = selectedItem;
              _showCompareModal(_compareItemA!, _compareItemB!);
              _compareItemA = null;
              _compareItemB = null;
            }
          },
        );
      },
    );
  }

  Widget _buildIntradayScannerTab(List<ScanResultModel> list) {
    if (_isIntradayLoading && list.isEmpty) {
      return _loadingState('Loading Scanner...');
    }

    if (!_isIntradayLoading && list.isEmpty) {
      return _emptyState('No qualified opportunities available.');
    }

    return ListView.builder(
      padding: const EdgeInsets.all(16),
      itemCount: list.length + 1,
      itemBuilder: (ctx, i) {
        if (i == list.length) {
          return AdvancedDiagnosticsWidget(response: _intradayResponse);
        }
        final item = list[i];
        final isHeld = _heldSymbols.contains(item.symbol);
        final isPending = _pendingOrderSymbols.contains(item.symbol);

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
              ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Selected ${selectedItem.symbol} for comparison. Tap another setup to compare.')));
            } else {
              _compareItemB = selectedItem;
              _showCompareModal(_compareItemA!, _compareItemB!);
              _compareItemA = null;
              _compareItemB = null;
            }
          },
        );
      },
    );
  }

  Widget _buildHighVolumeTab(List<ScanResultModel> list) {
    if (list.isEmpty) return _emptyState('No qualified opportunities available.');

    return ListView.builder(
      padding: const EdgeInsets.all(16),
      itemCount: list.length,
      itemBuilder: (ctx, i) {
        final item = list[i];
        return Card(
          color: const Color(0xFF161B22),
          margin: const EdgeInsets.only(bottom: 12),
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14), side: BorderSide(color: Colors.blueAccent.withValues(alpha: 0.3))),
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
                      Text(item.symbol, style: const TextStyle(color: Colors.white, fontWeight: FontWeight.bold, fontSize: 16)),
                      Text('Volume: ${item.volume}', style: const TextStyle(color: Colors.blueAccent, fontWeight: FontWeight.bold, fontSize: 13)),
                    ],
                  ),
                  const SizedBox(height: 8),
                  Text('Price: ₹${item.price.toStringAsFixed(2)} • Signal: ${item.displaySignal} • Sector: ${item.sector}', style: const TextStyle(color: Colors.white, fontSize: 12)),
                  Text('AI Score: ${item.score.toStringAsFixed(1)} • Confidence: ${item.confidence.toStringAsFixed(1)}% • R:R: ${item.riskReward}', style: const TextStyle(color: Colors.greenAccent, fontSize: 11)),
                  Text('Trend: ${item.trend} • Data Timestamp: ${item.timestamp} • Rank: #${i + 1}', style: const TextStyle(color: Colors.white70, fontSize: 10)),
                ],
              ),
            ),
          ),
        );
      },
    );
  }

  Widget _buildBreakoutTab(List<ScanResultModel> list) {
    if (list.isEmpty) return _emptyState('No qualified opportunities available.');

    return ListView.builder(
      padding: const EdgeInsets.all(16),
      itemCount: list.length,
      itemBuilder: (ctx, i) {
        final item = list[i];
        return Card(
          color: const Color(0xFF161B22),
          margin: const EdgeInsets.only(bottom: 12),
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14), side: BorderSide(color: Colors.orangeAccent.withValues(alpha: 0.3))),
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
                      Text(item.symbol, style: const TextStyle(color: Colors.white, fontWeight: FontWeight.bold, fontSize: 16)),
                      Text('Trend: ${item.trend}', style: const TextStyle(color: Colors.orangeAccent, fontWeight: FontWeight.bold, fontSize: 13)),
                    ],
                  ),
                  const SizedBox(height: 8),
                  Text('Entry: ₹${item.entry.toStringAsFixed(2)} • Target 1: ₹${item.target1.toStringAsFixed(2)} • Stop Loss: ₹${item.stopLoss.toStringAsFixed(2)}', style: const TextStyle(color: Colors.white, fontSize: 12)),
                  Text('Signal: ${item.displaySignal} • R:R: ${item.riskReward} • Volume: ${item.volume}', style: const TextStyle(color: Colors.cyanAccent, fontSize: 11)),
                  Text('AI Score: ${item.score.toStringAsFixed(1)} • Confidence: ${item.confidence.toStringAsFixed(1)}% • Grade: ${item.tradeGrade}', style: const TextStyle(color: Colors.greenAccent, fontSize: 11)),
                ],
              ),
            ),
          ),
        );
      },
    );
  }

  Widget _buildWatchlistTab(List<ScanResultModel> list) {
    if (list.isEmpty) return _emptyState('Watchlist is empty. Bookmark symbols to monitor.');

    return ListView.builder(
      padding: const EdgeInsets.all(16),
      itemCount: list.length,
      itemBuilder: (ctx, i) {
        final item = list[i];
        return Card(
          color: const Color(0xFF161B22),
          margin: const EdgeInsets.only(bottom: 12),
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14), side: const BorderSide(color: Colors.white10)),
          child: ListTile(
            onTap: () => _openDetail(item),
            leading: const Icon(Icons.star, color: Colors.amberAccent),
            title: Text(item.symbol, style: const TextStyle(color: Colors.white, fontWeight: FontWeight.bold, fontSize: 15)),
            subtitle: Text('Price: ₹${item.price.toStringAsFixed(2)} • Signal: ${item.displaySignal}\nTarget 1: ₹${item.target1.toStringAsFixed(2)} • SL: ₹${item.stopLoss.toStringAsFixed(2)}', style: const TextStyle(color: Colors.white70, fontSize: 11)),
            trailing: const Icon(Icons.notifications_active_outlined, color: Colors.cyanAccent, size: 20),
          ),
        );
      },
    );
  }

  Widget _buildTodaysBestTab(List<ScanResultModel> list) {
    if (list.isEmpty) return _emptyState('No qualified BUY/STRONG_BUY opportunities available.');

    return ListView.builder(
      padding: const EdgeInsets.all(16),
      itemCount: list.length,
      itemBuilder: (ctx, i) {
        final item = list[i];
        final String t1DistancePct = (item.entry > 0 && item.target1 > 0)
            ? '${((item.target1 - item.entry) / item.entry * 100).toStringAsFixed(2)}% to T1'
            : 'T1: N/A';
        final String rationaleText = item.whySelected.isNotEmpty
            ? item.whySelected.join(' • ')
            : (item.reasons.isNotEmpty
                ? item.reasons.join(' • ')
                : 'Score: ${item.score.toStringAsFixed(1)} | Trend: ${item.trend} | Vol: ${item.volume}');

        return Card(
          color: const Color(0xFF161B22),
          margin: const EdgeInsets.only(bottom: 12),
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14), side: BorderSide(color: Colors.greenAccent.withValues(alpha: 0.4))),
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
                            child: Text('#${i + 1}', style: const TextStyle(color: Colors.black, fontWeight: FontWeight.bold, fontSize: 11)),
                          ),
                          const SizedBox(width: 10),
                          Text(item.symbol, style: const TextStyle(color: Colors.white, fontWeight: FontWeight.bold, fontSize: 16)),
                        ],
                      ),
                      Text('AI Score: ${item.score.toStringAsFixed(1)}', style: const TextStyle(color: Colors.greenAccent, fontWeight: FontWeight.bold, fontSize: 14)),
                    ],
                  ),
                  const SizedBox(height: 8),
                  Text('Signal: ${item.displaySignal} • Confidence: ${item.confidence.toStringAsFixed(1)}% • Sector: ${item.sector}', style: const TextStyle(color: Colors.white, fontSize: 12)),
                  Text('Entry: ₹${item.entry.toStringAsFixed(2)} • T1: ₹${item.target1.toStringAsFixed(2)} ($t1DistancePct) • Risk: ${item.riskGrade}', style: const TextStyle(color: Colors.cyanAccent, fontSize: 11)),
                  const SizedBox(height: 4),
                  Text('Rationale: $rationaleText', style: const TextStyle(color: Colors.white70, fontSize: 11, fontStyle: FontStyle.italic)),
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
