import 'dart:math' as math;
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import '../../../data/models/scan_result_model.dart';
import '../../../data/repositories/price_alert_repository.dart';
import '../../../data/repositories/stock_news_repository.dart';
import '../fno/fno_screen.dart';

class StockOhlcvCandle {
  final DateTime timestamp;
  final double open;
  final double high;
  final double low;
  final double close;
  final double? volume;

  const StockOhlcvCandle({
    required this.timestamp,
    required this.open,
    required this.high,
    required this.low,
    required this.close,
    this.volume,
  });

  bool get isValid {
    if (!open.isFinite ||
        !high.isFinite ||
        !low.isFinite ||
        !close.isFinite) {
      return false;
    }
    if (open <= 0 || high <= 0 || low <= 0 || close <= 0) return false;
    if (high < low) return false;
    if (high < open || high < close) return false;
    if (low > open || low > close) return false;
    if (volume != null && (!volume!.isFinite || volume! < 0)) return false;
    return true;
  }
}

typedef StockOhlcvLoader = Future<List<StockOhlcvCandle>> Function(
  String symbol,
  String timeframe,
);

typedef WatchlistStatusLoader = Future<bool> Function(String symbol);
typedef WatchlistToggleHandler = Future<bool> Function(String symbol);
typedef StockNewsLoader = Future<List<StockNewsArticle>> Function(String symbol);

class StockDetailScreen extends StatefulWidget {
  final ScanResultModel result;
  final StockOhlcvLoader? ohlcvLoader;
  final List<StockOhlcvCandle>? initialCandles;
  final WatchlistStatusLoader? watchlistStatusLoader;
  final WatchlistToggleHandler? watchlistToggleHandler;
  final PriceAlertRepository? priceAlertRepo;
  final StockNewsLoader? stockNewsLoader;
  final bool enableShare;

  const StockDetailScreen({
    super.key,
    required this.result,
    this.ohlcvLoader,
    this.initialCandles,
    this.watchlistStatusLoader,
    this.watchlistToggleHandler,
    this.priceAlertRepo,
    this.stockNewsLoader,
    this.enableShare = false,
  });

  @override
  State<StockDetailScreen> createState() => _StockDetailScreenState();
}

class _StockDetailScreenState extends State<StockDetailScreen> {
  String _selectedTimeframe = 'Daily';
  final List<String> _timeframes = const [
    '1m',
    '5m',
    '15m',
    '1H',
    'Daily',
    'Weekly',
    'Monthly',
  ];
  String _selectedIndicator = 'EMA + VWAP';
  List<StockOhlcvCandle> _candles = const [];
  bool _isLoadingChart = false;
  String? _chartError;
  bool _hasInvalidCandles = false;
  bool _isWatchlisted = false;
  bool _isUpdatingWatchlist = false;
  List<StockNewsArticle> _stockNews = const [];
  bool _isLoadingNews = false;
  String? _newsError;
  List<PriceAlertItem> _symbolAlerts = const [];

  @override
  void initState() {
    super.initState();
    if (widget.initialCandles != null) {
      _applyCandles(widget.initialCandles!);
    } else if (widget.ohlcvLoader != null) {
      _loadChartData(_selectedTimeframe);
    }
    if (widget.watchlistStatusLoader != null) {
      _loadWatchlistStatus();
    }
    if (widget.stockNewsLoader != null) {
      _loadStockNews();
    }
    if (widget.priceAlertRepo != null) {
      _loadPriceAlerts();
    }
  }

  Future<void> _loadStockNews() async {
    final loader = widget.stockNewsLoader;
    if (loader == null) return;
    setState(() {
      _isLoadingNews = true;
      _newsError = null;
    });
    try {
      final items = await loader(widget.result.symbol);
      if (!mounted) return;
      setState(() {
        _stockNews = items;
        _isLoadingNews = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _newsError = e.toString();
        _isLoadingNews = false;
      });
    }
  }

  Future<void> _loadPriceAlerts() async {
    final repo = widget.priceAlertRepo;
    if (repo == null) return;
    try {
      final items = await repo.fetchAlerts(symbol: widget.result.symbol);
      if (!mounted) return;
      setState(() {
        _symbolAlerts = items;
      });
    } catch (_) {
      // Non-blocking initial load
    }
  }

  Future<void> _openPriceAlertDialog() async {
    final repo = widget.priceAlertRepo;
    if (repo == null) return;
    final ltp = widget.result.price ?? widget.result.entry ?? 0.0;
    final priceCtrl = TextEditingController(
      text: ltp > 0 ? ltp.toStringAsFixed(2) : '',
    );
    var condition = 'ABOVE';
    var notifyTelegram = true;
    var isSaving = false;

    await showDialog<void>(
      context: context,
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setDialogState) => AlertDialog(
          title: Text('Price Alert — ${widget.result.symbol}'),
          content: SingleChildScrollView(
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                DropdownButtonFormField<String>(
                  initialValue: condition,
                  decoration: const InputDecoration(labelText: 'Trigger Condition'),
                  items: const [
                    DropdownMenuItem(value: 'ABOVE', child: Text('Price Above (>=)')),
                    DropdownMenuItem(value: 'BELOW', child: Text('Price Below (<=)')),
                  ],
                  onChanged: (v) {
                    if (v != null) setDialogState(() => condition = v);
                  },
                ),
                const SizedBox(height: 10),
                TextField(
                  controller: priceCtrl,
                  keyboardType: const TextInputType.numberWithOptions(decimal: true),
                  decoration: const InputDecoration(
                    labelText: 'Target Price (₹)',
                    border: OutlineInputBorder(),
                  ),
                ),
                const SizedBox(height: 8),
                SwitchListTile(
                  contentPadding: EdgeInsets.zero,
                  title: const Text('Send Telegram Alert', style: TextStyle(fontSize: 13)),
                  value: notifyTelegram,
                  onChanged: (v) => setDialogState(() => notifyTelegram = v),
                ),
                if (_symbolAlerts.isNotEmpty) ...[
                  const Divider(),
                  const Text(
                    'Existing Alerts',
                    style: TextStyle(fontSize: 12, fontWeight: FontWeight.bold),
                  ),
                  const SizedBox(height: 4),
                  ..._symbolAlerts.map(
                    (a) => ListTile(
                      dense: true,
                      contentPadding: EdgeInsets.zero,
                      title: Text('${a.condition} ₹${a.targetPrice.toStringAsFixed(2)} (${a.status})'),
                      trailing: IconButton(
                        icon: const Icon(Icons.delete_outline, size: 18),
                        onPressed: () async {
                          await repo.deleteAlert(a.id);
                          await _loadPriceAlerts();
                          setDialogState(() {});
                        },
                      ),
                    ),
                  ),
                ],
              ],
            ),
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(ctx),
              child: const Text('Cancel'),
            ),
            ElevatedButton(
              onPressed: isSaving
                  ? null
                  : () async {
                      final parsed = double.tryParse(priceCtrl.text.trim());
                      if (parsed == null || parsed <= 0) return;
                      setDialogState(() => isSaving = true);
                      try {
                        await repo.createAlert(
                          symbol: widget.result.symbol,
                          condition: condition,
                          targetPrice: parsed,
                          notifyTelegram: notifyTelegram,
                        );
                        await _loadPriceAlerts();
                        if (ctx.mounted) Navigator.pop(ctx);
                        if (mounted) {
                          ScaffoldMessenger.of(context).showSnackBar(
                            SnackBar(
                              content: Text(
                                'Alert set for ${widget.result.symbol} ($condition ₹${parsed.toStringAsFixed(2)})',
                              ),
                            ),
                          );
                        }
                      } catch (e) {
                        setDialogState(() => isSaving = false);
                        if (mounted) {
                          ScaffoldMessenger.of(context).showSnackBar(
                            SnackBar(content: Text('Alert failed: $e')),
                          );
                        }
                      }
                    },
              child: const Text('Set Alert'),
            ),
          ],
        ),
      ),
    );
  }

  Future<void> _shareTradeSetup() async {
    final r = widget.result;
    final lines = <String>[
      'RAHUUL RADAR — ${r.symbol}',
      'Signal: ${r.signal ?? "N/A"} | AI Score: ${r.score?.toStringAsFixed(1) ?? "N/A"}/100',
      'LTP: ₹${r.price?.toStringAsFixed(2) ?? "N/A"}',
      'Entry: ₹${r.entry?.toStringAsFixed(2) ?? "N/A"} | SL: ₹${r.stopLoss?.toStringAsFixed(2) ?? "N/A"}',
      'Target: ₹${r.target1?.toStringAsFixed(2) ?? "N/A"}',
    ];
    await Clipboard.setData(ClipboardData(text: lines.join('\n')));
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      const SnackBar(
        content: Text('Trade setup copied to clipboard for sharing!'),
        duration: Duration(seconds: 2),
      ),
    );
  }

  Future<void> _loadWatchlistStatus() async {
    final loader = widget.watchlistStatusLoader;
    if (loader == null) return;
    try {
      final saved = await loader(widget.result.symbol);
      if (!mounted) return;
      setState(() {
        _isWatchlisted = saved;
      });
    } catch (_) {
      // Keep default false silently on initial star-state fetch
    }
  }

  Future<void> _toggleWatchlist() async {
    final handler = widget.watchlistToggleHandler;
    if (handler == null || _isUpdatingWatchlist) return;
    setState(() {
      _isUpdatingWatchlist = true;
    });
    try {
      final nextState = await handler(widget.result.symbol);
      if (!mounted) return;
      setState(() {
        _isWatchlisted = nextState;
        _isUpdatingWatchlist = false;
      });
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(
            nextState
                ? '${widget.result.symbol} added to Watchlist'
                : '${widget.result.symbol} removed from Watchlist',
          ),
          duration: const Duration(seconds: 2),
        ),
      );
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _isUpdatingWatchlist = false;
      });
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text('Watchlist update failed: $e'),
          duration: const Duration(seconds: 3),
        ),
      );
    }
  }

  void _applyCandles(List<StockOhlcvCandle> rawCandles) {
    final valid = rawCandles.where((c) => c.isValid).toList()
      ..sort((a, b) => a.timestamp.compareTo(b.timestamp));
    _candles = valid;
    _hasInvalidCandles = valid.length != rawCandles.length;
  }

  Future<void> _loadChartData(String timeframe) async {
    final loader = widget.ohlcvLoader;
    if (loader == null) return;

    setState(() {
      _selectedTimeframe = timeframe;
      _isLoadingChart = true;
      _chartError = null;
    });

    try {
      final fetched = await loader(widget.result.symbol, timeframe);
      if (!mounted) return;
      setState(() {
        _applyCandles(fetched);
        _isLoadingChart = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _candles = const [];
        _hasInvalidCandles = false;
        _chartError = e.toString();
        _isLoadingChart = false;
      });
    }
  }

  double? _readFiniteNumber(Map<String, dynamic> map, List<String> keys) {
    for (final k in keys) {
      if (!map.containsKey(k)) continue;
      final raw = map[k];
      if (raw is num) {
        final d = raw.toDouble();
        if (d.isFinite) return d;
      } else if (raw is String) {
        final d = double.tryParse(raw.trim());
        if (d != null && d.isFinite) return d;
      }
    }
    return null;
  }

  String _formatIndicator(
    Map<String, dynamic> indicators,
    List<String> keys, {
    int decimals = 1,
    String suffix = '',
  }) {
    final val = _readFiniteNumber(indicators, keys);
    if (val == null) return 'N/A';
    return '${val.toStringAsFixed(decimals)}$suffix';
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final isDark = theme.brightness == Brightness.dark;

    final result = widget.result;
    final sig = result.signal?.trim().toUpperCase() ?? '';
    final isBuy = sig.contains('BUY');
    final isSell = sig.contains('SELL');
    final sigColor = isBuy
        ? (isDark ? Colors.greenAccent : Colors.green.shade700)
        : (isSell
              ? (isDark ? Colors.redAccent : Colors.red.shade700)
              : (isDark ? Colors.amberAccent : Colors.orange.shade800));
    final accentColor = isDark ? Colors.cyanAccent : colors.primary;
    final target3 = result.target3;

    final exchangeLabel = (result.exchange?.trim().isNotEmpty ?? false)
        ? '${result.exchange!.trim()} • EQ'
        : 'EQ';
    final statusUpper = result.status?.trim().toUpperCase() ?? '';
    final hasTimestamp =
        result.timestamp.isNotEmpty && result.timestamp != 'UNAVAILABLE';
    final priceSourceLabel = statusUpper.contains('STALE') ||
            statusUpper.contains('CACHED')
        ? 'Cached Price (${result.exchange ?? "NSE"})'
        : 'Scanner Snapshot Price (${result.exchange ?? "NSE"})';

    return Scaffold(
      backgroundColor: theme.scaffoldBackgroundColor,
      appBar: AppBar(
        backgroundColor: theme.scaffoldBackgroundColor,
        title: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Flexible(
                  child: Text(
                    result.symbol,
                    overflow: TextOverflow.ellipsis,
                    style: const TextStyle(
                      fontWeight: FontWeight.bold,
                      fontSize: 18,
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
                    color: accentColor.withValues(alpha: 0.16),
                    borderRadius: BorderRadius.circular(4),
                  ),
                  child: Text(
                    exchangeLabel,
                    style: TextStyle(
                      color: accentColor,
                      fontSize: 10,
                      fontWeight: FontWeight.bold,
                    ),
                  ),
                ),
              ],
            ),
            Text(
              '${result.company} • ${result.sector}',
              overflow: TextOverflow.ellipsis,
              style: TextStyle(
                fontSize: 11,
                color: colors.onSurface.withValues(alpha: 0.65),
              ),
            ),
          ],
        ),
        actions: [
          IconButton(
            icon: _isUpdatingWatchlist
                ? const SizedBox(
                    width: 18,
                    height: 18,
                    child: CircularProgressIndicator(strokeWidth: 2),
                  )
                : Icon(
                    _isWatchlisted ? Icons.star : Icons.star_border,
                    color: widget.watchlistToggleHandler == null
                        ? colors.onSurface.withValues(alpha: 0.35)
                        : (_isWatchlisted ? Colors.amber : colors.onSurface),
                  ),
            tooltip: widget.watchlistToggleHandler == null
                ? 'Watchlist unavailable (read-only)'
                : (_isWatchlisted
                    ? 'Remove from Watchlist'
                    : 'Add to Watchlist'),
            onPressed: widget.watchlistToggleHandler == null
                ? null
                : _toggleWatchlist,
          ),
          IconButton(
            icon: Icon(
              _symbolAlerts.any((a) => a.status == 'ACTIVE')
                  ? Icons.notifications_active
                  : Icons.notifications_none,
              color: widget.priceAlertRepo == null
                  ? colors.onSurface.withValues(alpha: 0.35)
                  : (_symbolAlerts.any((a) => a.status == 'ACTIVE')
                      ? Colors.amber
                      : colors.onSurface),
            ),
            tooltip: widget.priceAlertRepo == null
                ? 'Price alerts unavailable (read-only)'
                : 'Set Price & Telegram Alert',
            onPressed: widget.priceAlertRepo == null
                ? null
                : _openPriceAlertDialog,
          ),
        ],
      ),
      body: Column(
        children: [
          Expanded(
            child: SingleChildScrollView(
              padding: const EdgeInsets.all(16),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  // Price Header
                  Row(
                    mainAxisAlignment: MainAxisAlignment.spaceBetween,
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              priceSourceLabel,
                              style: TextStyle(
                                color: colors.onSurface.withValues(alpha: 0.65),
                                fontSize: 11,
                              ),
                            ),
                            const SizedBox(height: 2),
                            Row(
                              children: [
                                Text(
                                  result.price != null
                                      ? '₹${result.price!.toStringAsFixed(2)}'
                                      : 'Price Unavailable',
                                  style: TextStyle(
                                    fontSize: 22,
                                    fontWeight: FontWeight.bold,
                                    color: colors.onSurface,
                                  ),
                                ),
                                const SizedBox(width: 8),
                                Container(
                                  padding: const EdgeInsets.symmetric(
                                    horizontal: 6,
                                    vertical: 3,
                                  ),
                                  decoration: BoxDecoration(
                                    color: colors.onSurface.withValues(
                                      alpha: 0.08,
                                    ),
                                    borderRadius: BorderRadius.circular(4),
                                  ),
                                  child: Text(
                                    'Change: N/A',
                                    style: TextStyle(
                                      color: colors.onSurface.withValues(
                                        alpha: 0.65,
                                      ),
                                      fontWeight: FontWeight.w600,
                                      fontSize: 11,
                                    ),
                                  ),
                                ),
                              ],
                            ),
                            if (hasTimestamp) ...[
                              const SizedBox(height: 4),
                              Text(
                                'Snapshot: ${result.timestamp}'
                                '${result.provider != null ? " • ${result.provider}" : ""}',
                                style: TextStyle(
                                  fontSize: 10,
                                  color: colors.onSurface.withValues(
                                    alpha: 0.6,
                                  ),
                                ),
                              ),
                            ],
                          ],
                        ),
                      ),
                      const SizedBox(width: 8),
                      Container(
                        padding: const EdgeInsets.symmetric(
                          horizontal: 10,
                          vertical: 5,
                        ),
                        decoration: BoxDecoration(
                          color: sigColor.withValues(alpha: 0.14),
                          borderRadius: BorderRadius.circular(6),
                          border: Border.all(color: sigColor),
                        ),
                        child: Text(
                          '${sig.isNotEmpty ? sig : "--"} (${result.confidence != null ? "${result.confidence!.toStringAsFixed(0)}%" : "N/A"})',
                          style: TextStyle(
                            color: sigColor,
                            fontWeight: FontWeight.bold,
                            fontSize: 12,
                          ),
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 16),

                  // Verified OHLCV Chart Container
                  _buildChartContainer(theme, colors, accentColor, isDark),
                  const SizedBox(height: 16),

                  // Technical & AI Metric Cards
                  _buildTargetGrid(
                    theme,
                    colors,
                    result,
                    sigColor,
                    target3,
                    isDark,
                  ),
                  const SizedBox(height: 16),

                  // AI Analysis & Breakdown
                  _buildAiAnalysisCard(theme, colors, result, isDark),
                  const SizedBox(height: 16),

                  // Corporate News (Explicitly Unavailable)
                  _buildNewsCard(theme, colors, result),
                  const SizedBox(height: 16),

                  // Sector Peers (Explicitly Unavailable)
                  _buildRelatedStocksCard(theme, colors, result),
                ],
              ),
            ),
          ),

          // Quick Action Bar
          _buildQuickActionBar(theme, colors, accentColor, result),
        ],
      ),
    );
  }

  Widget _buildChartContainer(
    ThemeData theme,
    ColorScheme colors,
    Color accentColor,
    bool isDark,
  ) {
    final hasLoader = widget.ohlcvLoader != null;
    final hasValidCandles = _candles.isNotEmpty;
    final indicators = widget.result.indicators;

    final ema9 = _formatIndicator(indicators, const ['ema_9', 'ema9', 'EMA_9']);
    final ema20 = _formatIndicator(
      indicators,
      const ['ema_20', 'ema20', 'EMA_20'],
    );
    final vwap = _formatIndicator(indicators, const ['vwap', 'VWAP']);
    final rsi = _formatIndicator(indicators, const ['rsi', 'rsi_14', 'RSI']);

    return Container(
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: theme.cardColor,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: theme.dividerColor),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Row(
                children: [
                  Icon(Icons.show_chart, color: accentColor, size: 18),
                  const SizedBox(width: 6),
                  Text(
                    'OHLCV Price Chart',
                    style: TextStyle(
                      color: colors.onSurface,
                      fontWeight: FontWeight.bold,
                      fontSize: 13,
                    ),
                  ),
                ],
              ),
              DropdownButton<String>(
                value: _selectedIndicator,
                dropdownColor: theme.cardColor,
                underline: const SizedBox(),
                items: const ['EMA + VWAP', 'RSI (14)', 'MACD (12,26)', 'None']
                    .map(
                      (ind) => DropdownMenuItem(
                        value: ind,
                        child: Text(
                          ind,
                          style: TextStyle(
                            color: hasValidCandles
                                ? accentColor
                                : colors.onSurface.withValues(alpha: 0.4),
                            fontSize: 11,
                            fontWeight: FontWeight.bold,
                          ),
                        ),
                      ),
                    )
                    .toList(),
                onChanged: hasValidCandles
                    ? (v) {
                        if (v != null) setState(() => _selectedIndicator = v);
                      }
                    : null,
              ),
            ],
          ),
          const SizedBox(height: 8),
          SingleChildScrollView(
            scrollDirection: Axis.horizontal,
            child: Row(
              children: _timeframes.map((tf) {
                final isSel = tf == _selectedTimeframe;
                return Padding(
                  padding: const EdgeInsets.only(right: 6),
                  child: ChoiceChip(
                    label: Text(
                      tf,
                      style: TextStyle(
                        color: !hasLoader
                            ? colors.onSurface.withValues(alpha: 0.35)
                            : (isSel
                                  ? (isDark ? Colors.black : Colors.white)
                                  : colors.onSurface.withValues(alpha: 0.8)),
                        fontSize: 10,
                        fontWeight: FontWeight.bold,
                      ),
                    ),
                    selected: hasLoader && isSel,
                    selectedColor: accentColor,
                    backgroundColor: theme.scaffoldBackgroundColor,
                    onSelected: hasLoader
                        ? (sel) {
                            if (sel) _loadChartData(tf);
                          }
                        : null,
                  ),
                );
              }).toList(),
            ),
          ),
          const SizedBox(height: 12),
          Container(
            height: 160,
            width: double.infinity,
            padding: const EdgeInsets.all(8),
            decoration: BoxDecoration(
              color: theme.scaffoldBackgroundColor,
              borderRadius: BorderRadius.circular(10),
              border: Border.all(color: theme.dividerColor),
            ),
            child: _buildChartBody(colors, accentColor, isDark),
          ),
          const SizedBox(height: 8),
          Wrap(
            spacing: 12,
            runSpacing: 4,
            children: [
              _chartTag('EMA 9: $ema9', colors.onSurface.withValues(alpha: 0.8)),
              _chartTag(
                'EMA 20: $ema20',
                colors.onSurface.withValues(alpha: 0.8),
              ),
              _chartTag('VWAP: $vwap', colors.onSurface.withValues(alpha: 0.8)),
              _chartTag('RSI: $rsi', colors.onSurface.withValues(alpha: 0.8)),
            ],
          ),
        ],
      ),
    );
  }

  Widget _buildChartBody(ColorScheme colors, Color accentColor, bool isDark) {
    if (_isLoadingChart) {
      return Center(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            SizedBox(
              width: 22,
              height: 22,
              child: CircularProgressIndicator(
                strokeWidth: 2,
                color: accentColor,
              ),
            ),
            const SizedBox(height: 8),
            Text(
              'Loading $_selectedTimeframe OHLCV...',
              style: TextStyle(
                fontSize: 11,
                color: colors.onSurface.withValues(alpha: 0.7),
              ),
            ),
          ],
        ),
      );
    }

    if (_chartError != null) {
      return Center(
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 12),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(Icons.error_outline, color: colors.error, size: 22),
              const SizedBox(height: 6),
              Text(
                'OHLCV DATA ERROR',
                style: TextStyle(
                  color: colors.error,
                  fontWeight: FontWeight.bold,
                  fontSize: 12,
                ),
              ),
              const SizedBox(height: 4),
              Text(
                'Unable to load historical candles.',
                textAlign: TextAlign.center,
                style: TextStyle(
                  color: colors.onSurface.withValues(alpha: 0.65),
                  fontSize: 10,
                ),
              ),
            ],
          ),
        ),
      );
    }

    if (_candles.isEmpty) {
      return Center(
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 12),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(
                Icons.candlestick_chart_outlined,
                color: colors.onSurface.withValues(alpha: 0.45),
                size: 24,
              ),
              const SizedBox(height: 6),
              Text(
                'CHART DATA UNAVAILABLE',
                style: TextStyle(
                  color: colors.onSurface,
                  fontWeight: FontWeight.bold,
                  fontSize: 12,
                ),
              ),
              const SizedBox(height: 4),
              Text(
                _hasInvalidCandles
                    ? 'Received candle data failed OHLCV integrity validation.'
                    : 'Historical OHLCV feed is not connected for this view.',
                textAlign: TextAlign.center,
                style: TextStyle(
                  color: colors.onSurface.withValues(alpha: 0.65),
                  fontSize: 10,
                ),
              ),
            ],
          ),
        ),
      );
    }

    return CustomPaint(
      painter: RealOhlcvChartPainter(
        candles: _candles,
        indicator: _selectedIndicator,
        backgroundColor: Theme.of(context).scaffoldBackgroundColor,
        gridColor: colors.onSurface.withValues(alpha: 0.08),
        labelColor: colors.onSurface.withValues(alpha: 0.65),
        bullColor: isDark ? Colors.greenAccent : Colors.green.shade700,
        bearColor: isDark ? Colors.redAccent : Colors.red.shade700,
        overlayColor: accentColor,
      ),
    );
  }

  Widget _chartTag(String text, Color col) {
    return Text(
      text,
      style: TextStyle(color: col, fontSize: 10, fontWeight: FontWeight.w600),
    );
  }

  Widget _buildTargetGrid(
    ThemeData theme,
    ColorScheme colors,
    ScanResultModel result,
    Color sigColor,
    double? target3,
    bool isDark,
  ) {
    final deliveryStr = _formatIndicator(
      result.indicators,
      const ['delivery_pct', 'deliveryPct', 'delivery'],
      decimals: 1,
      suffix: '%',
    );
    final greenColor = isDark ? Colors.greenAccent : Colors.green.shade700;
    final redColor = isDark ? Colors.redAccent : Colors.red.shade700;
    final amberColor = isDark ? Colors.amberAccent : Colors.orange.shade800;

    return Container(
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: theme.cardColor,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: sigColor.withValues(alpha: 0.3)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            'Trade Plan & Targets',
            style: TextStyle(
              color: colors.onSurface,
              fontWeight: FontWeight.bold,
              fontSize: 14,
            ),
          ),
          const SizedBox(height: 10),
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              _metricTile(
                colors,
                'Entry Price',
                result.entry != null
                    ? '₹${result.entry!.toStringAsFixed(2)}'
                    : '--',
                colors.onSurface,
              ),
              _metricTile(
                colors,
                'Stop Loss',
                result.stopLoss != null
                    ? '₹${result.stopLoss!.toStringAsFixed(2)}'
                    : '--',
                redColor,
              ),
              _metricTile(colors, 'Risk Reward', result.riskReward, amberColor),
            ],
          ),
          Divider(color: theme.dividerColor, height: 20),
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              _metricTile(
                colors,
                'Target 1 (T1)',
                result.target1 != null
                    ? '₹${result.target1!.toStringAsFixed(2)}'
                    : '--',
                greenColor,
              ),
              _metricTile(
                colors,
                'Target 2 (T2)',
                result.target2 != null
                    ? '₹${result.target2!.toStringAsFixed(2)}'
                    : '--',
                greenColor,
              ),
              _metricTile(
                colors,
                'Target 3 (T3)',
                target3 != null ? '₹${target3.toStringAsFixed(2)}' : '--',
                greenColor,
              ),
            ],
          ),
          const SizedBox(height: 10),
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Flexible(
                child: Text(
                  'Volume: ${result.volume} • Delivery: $deliveryStr',
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(
                    color: colors.onSurface.withValues(alpha: 0.75),
                    fontSize: 11,
                  ),
                ),
              ),
              const SizedBox(width: 8),
              Text(
                'Trade Grade: ${result.tradeGrade}',
                style: TextStyle(
                  color: amberColor,
                  fontWeight: FontWeight.bold,
                  fontSize: 11,
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _metricTile(
    ColorScheme colors,
    String label,
    String val,
    Color valColor,
  ) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          label,
          style: TextStyle(
            color: colors.onSurface.withValues(alpha: 0.6),
            fontSize: 10,
          ),
        ),
        const SizedBox(height: 2),
        Text(
          val,
          style: TextStyle(
            color: valColor,
            fontWeight: FontWeight.bold,
            fontSize: 13,
          ),
        ),
      ],
    );
  }

  Widget _buildAiAnalysisCard(
    ThemeData theme,
    ColorScheme colors,
    ScanResultModel result,
    bool isDark,
  ) {
    final score = result.score;
    final conf = result.confidence;
    final sig = result.signal?.trim().toUpperCase() ?? '';
    final purpleColor = isDark ? Colors.purpleAccent : Colors.purple.shade700;
    final cyanColor = isDark ? Colors.cyanAccent : colors.primary;
    final greenColor = isDark ? Colors.greenAccent : Colors.green.shade700;

    final grade = score == null
        ? 'N/A'
        : (score >= 80 ? 'A+' : (score >= 70 ? 'A' : 'B+'));

    final parsedBreakdown = _parseBreakdownFromReasons(result.whySelected);

    final breakdownItems = <({String label, double? value, Color color})>[
      (
        label: 'Trend Score',
        value: _readFiniteNumber(result.scores, const ['trend', 'trend_score']) ??
            parsedBreakdown['trend'],
        color: greenColor,
      ),
      (
        label: 'Momentum Score',
        value: _readFiniteNumber(
          result.scores,
          const ['momentum', 'momentum_score'],
        ) ??
            parsedBreakdown['momentum'],
        color: cyanColor,
      ),
      (
        label: 'Volume Score',
        value: _readFiniteNumber(
          result.scores,
          const ['volume', 'volume_score'],
        ) ??
            parsedBreakdown['volume'],
        color: colors.primary,
      ),
      (
        label: 'Structure Score',
        value: _readFiniteNumber(
          result.scores,
          const ['structure', 'structure_score'],
        ) ??
            parsedBreakdown['structure'],
        color: purpleColor,
      ),
      (
        label: 'Relative Strength',
        value: _readFiniteNumber(
          result.scores,
          const ['relative_strength', 'rs', 'rs_score'],
        ) ??
            result.rsScore,
        color: isDark ? Colors.amberAccent : Colors.orange.shade800,
      ),
      (
        label: 'Risk Score',
        value: _readFiniteNumber(result.scores, const ['risk', 'risk_score']),
        color: isDark ? Colors.redAccent : Colors.red.shade700,
      ),
    ];
    final hasAnyBreakdown = breakdownItems.any((e) => e.value != null);

    final reasons = result.whySelected.isNotEmpty
        ? result.whySelected
        : result.reasons;

    return Container(
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: theme.cardColor,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: purpleColor.withValues(alpha: 0.4)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Expanded(
                child: Row(
                  children: [
                    Icon(Icons.psychology, color: purpleColor, size: 20),
                    const SizedBox(width: 6),
                    Flexible(
                      child: Text(
                        'AI EXPLAINABILITY',
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(
                          color: purpleColor,
                          fontWeight: FontWeight.bold,
                          fontSize: 13,
                        ),
                      ),
                    ),
                  ],
                ),
              ),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                decoration: BoxDecoration(
                  color: purpleColor.withValues(alpha: 0.14),
                  borderRadius: BorderRadius.circular(6),
                  border: Border.all(color: purpleColor),
                ),
                child: Text(
                  'GRADE $grade',
                  style: TextStyle(
                    color: purpleColor,
                    fontWeight: FontWeight.w800,
                    fontSize: 11,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 10),
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              _aiMetricBox(
                colors,
                'AI Score',
                score != null ? '${score.toStringAsFixed(1)}/100' : 'N/A',
                cyanColor,
              ),
              _aiMetricBox(
                colors,
                'Confidence',
                conf != null ? '${conf.toStringAsFixed(1)}%' : 'N/A',
                greenColor,
              ),
              _aiMetricBox(
                colors,
                'Trend',
                result.trend.isNotEmpty ? result.trend : 'N/A',
                colors.onSurface,
              ),
              _aiMetricBox(
                colors,
                'Signal',
                sig.isNotEmpty ? sig : 'N/A',
                colors.onSurface,
              ),
            ],
          ),
          Divider(color: theme.dividerColor, height: 20),
          Text(
            'SCORE BREAKDOWN',
            style: TextStyle(
              fontSize: 10,
              fontWeight: FontWeight.bold,
              color: colors.onSurface.withValues(alpha: 0.6),
              letterSpacing: 0.5,
            ),
          ),
          const SizedBox(height: 6),
          if (hasAnyBreakdown)
            ...breakdownItems.map(
              (item) => _scoreBar(
                theme,
                colors,
                item.label,
                item.value,
                item.color,
              ),
            )
          else
            Text(
              'Score breakdown data unavailable.',
              style: TextStyle(
                fontSize: 11,
                color: colors.onSurface.withValues(alpha: 0.65),
              ),
            ),
          Divider(color: theme.dividerColor, height: 20),
          Text(
            'SCANNER RATIONALE',
            style: TextStyle(
              fontSize: 10,
              fontWeight: FontWeight.bold,
              color: greenColor,
              letterSpacing: 0.5,
            ),
          ),
          const SizedBox(height: 4),
          if (reasons.isNotEmpty)
            ...reasons.map(
              (r) {
                final clean = r.trimLeft().replaceFirst(RegExp(r'^[•\-\*]\s*'), '');
                return Padding(
                  padding: const EdgeInsets.only(bottom: 3),
                  child: Text(
                    '• $clean',
                    style: TextStyle(
                      fontSize: 11,
                      color: colors.onSurface.withValues(alpha: 0.8),
                    ),
                  ),
                );
              },
            )
          else
            Text(
              'No detailed rationale provided in scanner snapshot.',
              style: TextStyle(
                fontSize: 11,
                color: colors.onSurface.withValues(alpha: 0.65),
              ),
            ),
        ],
      ),
    );
  }

  Widget _aiMetricBox(
    ColorScheme colors,
    String label,
    String val,
    Color col,
  ) {
    return Column(
      children: [
        Text(
          val,
          style: TextStyle(
            fontSize: 13,
            fontWeight: FontWeight.w800,
            color: col,
          ),
        ),
        Text(
          label,
          style: TextStyle(
            fontSize: 9,
            color: colors.onSurface.withValues(alpha: 0.6),
          ),
        ),
      ],
    );
  }

  static Map<String, double> _parseBreakdownFromReasons(List<String> reasons) {
    final out = <String, double>{};
    final pattern = RegExp(
      r'^(Trend|Momentum|Structure|Volume):\s*([-+]?\d+(?:\.\d+)?)$',
      caseSensitive: false,
    );
    for (final entry in reasons) {
      for (final rawLine in entry.split('\n')) {
        final line = rawLine.trim();
        final m = pattern.firstMatch(line);
        if (m == null) continue;
        final key = m.group(1)!.toLowerCase();
        final val = double.tryParse(m.group(2)!);
        if (val != null && val.isFinite) {
          out[key] = val;
        }
      }
    }
    return out;
  }

  Widget _scoreBar(
    ThemeData theme,
    ColorScheme colors,
    String label,
    double? val,
    Color col,
  ) {
    final normalized = val != null ? (val / 100.0).clamp(0.0, 1.0) : 0.0;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 2),
      child: Row(
        children: [
          SizedBox(
            width: 130,
            child: Text(
              label,
              style: TextStyle(
                fontSize: 10,
                color: colors.onSurface.withValues(alpha: 0.75),
              ),
            ),
          ),
          Expanded(
            child: ClipRRect(
              borderRadius: BorderRadius.circular(4),
              child: LinearProgressIndicator(
                value: normalized,
                minHeight: 6,
                backgroundColor: theme.dividerColor,
                valueColor: AlwaysStoppedAnimation<Color>(col),
              ),
            ),
          ),
          const SizedBox(width: 8),
          SizedBox(
            width: 34,
            child: Text(
              val != null ? val.toStringAsFixed(0) : 'N/A',
              textAlign: TextAlign.end,
              style: TextStyle(
                fontSize: 10,
                fontWeight: FontWeight.bold,
                color: val != null
                    ? col
                    : colors.onSurface.withValues(alpha: 0.5),
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildNewsCard(
    ThemeData theme,
    ColorScheme colors,
    ScanResultModel result,
  ) {
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: theme.cardColor,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: theme.dividerColor),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            'Corporate News & Actions',
            style: TextStyle(
              color: colors.onSurface,
              fontWeight: FontWeight.bold,
              fontSize: 14,
            ),
          ),
          const SizedBox(width: 8),
          if (widget.stockNewsLoader == null)
            Text(
              'Corporate news feed unavailable for ${result.symbol}.',
              style: TextStyle(
                color: colors.onSurface.withValues(alpha: 0.65),
                fontSize: 11,
              ),
            )
          else if (_isLoadingNews)
            const Padding(
              padding: EdgeInsets.symmetric(vertical: 8),
              child: LinearProgressIndicator(minHeight: 3),
            )
          else if (_newsError != null)
            Text(
              'News unavailable: $_newsError',
              style: TextStyle(color: colors.error, fontSize: 11),
            )
          else if (_stockNews.isEmpty)
            Text(
              'No recent corporate news found for ${result.symbol}.',
              style: TextStyle(
                color: colors.onSurface.withValues(alpha: 0.65),
                fontSize: 11,
              ),
            )
          else
            ..._stockNews.take(5).map(
              (n) => Padding(
                padding: const EdgeInsets.only(bottom: 8),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      n.title,
                      style: TextStyle(
                        color: colors.onSurface,
                        fontSize: 12,
                        fontWeight: FontWeight.w500,
                      ),
                    ),
                    const SizedBox(height: 2),
                    Text(
                      n.publisher,
                      style: TextStyle(
                        color: colors.onSurface.withValues(alpha: 0.6),
                        fontSize: 10,
                      ),
                    ),
                  ],
                ),
              ),
            ),
        ],
      ),
    );
  }

  Widget _buildRelatedStocksCard(
    ThemeData theme,
    ColorScheme colors,
    ScanResultModel result,
  ) {
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: theme.cardColor,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: theme.dividerColor),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            'Sector Peers & Related Stocks',
            style: TextStyle(
              color: colors.onSurface,
              fontWeight: FontWeight.bold,
              fontSize: 14,
            ),
          ),
          const SizedBox(height: 8),
          Text(
            'Live sector peer comparison unavailable (${result.sector}).',
            style: TextStyle(
              color: colors.onSurface.withValues(alpha: 0.65),
              fontSize: 11,
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildQuickActionBar(
    ThemeData theme,
    ColorScheme colors,
    Color accentColor,
    ScanResultModel result,
  ) {
    final isDark = theme.brightness == Brightness.dark;
    return Container(
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: theme.cardColor,
        border: Border(top: BorderSide(color: theme.dividerColor)),
      ),
      child: Row(
        children: [
          Expanded(
            child: ElevatedButton.icon(
              style: ElevatedButton.styleFrom(
                backgroundColor: accentColor,
                foregroundColor: isDark ? Colors.black : Colors.white,
                padding: const EdgeInsets.symmetric(vertical: 12),
              ),
              icon: const Icon(Icons.show_chart, size: 16),
              label: const Text(
                'F&O Workspace',
                style: TextStyle(fontWeight: FontWeight.bold, fontSize: 12),
              ),
              onPressed: () {
                Navigator.push(
                  context,
                  MaterialPageRoute(builder: (_) => const FnoScreen()),
                );
              },
            ),
          ),
          const SizedBox(width: 8),
          IconButton(
            icon: Icon(
              Icons.share,
              color: widget.enableShare
                  ? colors.onSurface
                  : colors.onSurface.withValues(alpha: 0.35),
            ),
            tooltip: widget.enableShare
                ? 'Share Trade Setup'
                : 'Share unavailable',
            onPressed: widget.enableShare ? _shareTradeSetup : null,
          ),
        ],
      ),
    );
  }
}

class RealOhlcvChartPainter extends CustomPainter {
  final List<StockOhlcvCandle> candles;
  final String indicator;
  final Color backgroundColor;
  final Color gridColor;
  final Color labelColor;
  final Color bullColor;
  final Color bearColor;
  final Color overlayColor;

  RealOhlcvChartPainter({
    required this.candles,
    required this.indicator,
    required this.backgroundColor,
    required this.gridColor,
    required this.labelColor,
    required this.bullColor,
    required this.bearColor,
    required this.overlayColor,
  });

  @override
  void paint(Canvas canvas, Size size) {
    final bgPaint = Paint()..color = backgroundColor;
    canvas.drawRect(Rect.fromLTWH(0, 0, size.width, size.height), bgPaint);

    final valid = candles.where((c) => c.isValid).toList();
    if (valid.isEmpty) return;

    final h = size.height - 22;
    final w = size.width - 48;
    if (h <= 10 || w <= 10) return;

    double minLow = valid.first.low;
    double maxHigh = valid.first.high;
    for (final c in valid) {
      if (c.low < minLow) minLow = c.low;
      if (c.high > maxHigh) maxHigh = c.high;
    }
    final range = (maxHigh - minLow).abs();
    final safeRange = range > 0 ? range : math.max(maxHigh * 0.01, 1.0);
    final topPrice = maxHigh + safeRange * 0.05;
    final bottomPrice = math.max(0.0, minLow - safeRange * 0.05);
    final span = math.max(topPrice - bottomPrice, 0.01);

    double priceToY(double p) => h * (1.0 - ((p - bottomPrice) / span));

    final gridPaint = Paint()
      ..color = gridColor
      ..strokeWidth = 1.0;
    final textPainter = TextPainter(textDirection: TextDirection.ltr);

    for (int i = 0; i <= 4; i++) {
      final y = (h / 4) * i;
      canvas.drawLine(Offset(0, y), Offset(w, y), gridPaint);
      final pxPrice = topPrice - ((span / 4) * i);
      textPainter.text = TextSpan(
        text: '₹${pxPrice.toStringAsFixed(0)}',
        style: TextStyle(color: labelColor, fontSize: 8),
      );
      textPainter.layout();
      textPainter.paint(canvas, Offset(w + 4, y - 5));
    }

    // Time axis from real candle timestamps (first, middle, last)
    final labelIndices = valid.length == 1
        ? [0]
        : valid.length == 2
        ? [0, 1]
        : [0, valid.length ~/ 2, valid.length - 1];
    final stepW = w / valid.length;
    for (final idx in labelIndices) {
      final ts = valid[idx].timestamp;
      final label =
          '${ts.month.toString().padLeft(2, '0')}/${ts.day.toString().padLeft(2, '0')}';
      textPainter.text = TextSpan(
        text: label,
        style: TextStyle(color: labelColor, fontSize: 8),
      );
      textPainter.layout();
      final x = ((idx + 0.5) * stepW - textPainter.width / 2)
          .clamp(0.0, math.max<double>(0.0, w - textPainter.width))
          .toDouble();
      textPainter.paint(canvas, Offset(x, h + 6));
    }

    final bodyWidth = (stepW * 0.6).clamp(2.0, 10.0);
    final closePoints = <Offset>[];

    for (int i = 0; i < valid.length; i++) {
      final c = valid[i];
      final isUp = c.close >= c.open;
      final col = isUp ? bullColor : bearColor;
      final paint = Paint()
        ..color = col
        ..strokeWidth = 1.4;

      final x = (i + 0.5) * stepW;
      final highY = priceToY(c.high);
      final lowY = priceToY(c.low);
      final openY = priceToY(c.open);
      final closeY = priceToY(c.close);

      canvas.drawLine(Offset(x, highY), Offset(x, lowY), paint);
      final bodyTop = math.min(openY, closeY);
      final bodyHeight = math.max((openY - closeY).abs(), 2.0);
      canvas.drawRect(
        Rect.fromLTWH(x - bodyWidth / 2, bodyTop, bodyWidth, bodyHeight),
        paint,
      );
      closePoints.add(Offset(x, closeY));
    }

    if (indicator != 'None' && closePoints.length >= 2) {
      final overlayPaint = Paint()
        ..color = overlayColor.withValues(alpha: 0.75)
        ..strokeWidth = 1.5
        ..style = PaintingStyle.stroke;
      final path = Path()..moveTo(closePoints[0].dx, closePoints[0].dy);
      for (int i = 1; i < closePoints.length; i++) {
        path.lineTo(closePoints[i].dx, closePoints[i].dy);
      }
      canvas.drawPath(path, overlayPaint);
    }
  }

  @override
  bool shouldRepaint(covariant RealOhlcvChartPainter oldDelegate) {
    return oldDelegate.candles != candles ||
        oldDelegate.indicator != indicator ||
        oldDelegate.backgroundColor != backgroundColor;
  }
}
