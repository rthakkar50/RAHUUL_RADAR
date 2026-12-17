import 'dart:async';
import 'package:flutter/material.dart';
import '../../../core/theme/app_design_system.dart';
import '../../../data/models/dashboard_data_model.dart';
import '../../../data/models/scan_result_model.dart';
import '../../../data/repositories/dashboard_repository.dart';
import '../../../data/repositories/price_alert_repository.dart';
import '../../../data/repositories/stock_news_repository.dart';
import '../../../data/repositories/stock_ohlcv_repository.dart';
import '../../../data/repositories/watchlist_repository.dart';
import '../news/ai_news_screen.dart';
import '../notifications/notification_screen.dart';
import '../profile/user_profile_screen.dart';
import '../sentinel/ai_sentinel_screen.dart';
import '../stock_detail/stock_detail_screen.dart';

class DashboardScreen extends StatefulWidget {
  final Function(int) onNavigate;

  const DashboardScreen({super.key, required this.onNavigate});

  static bool isPaytmProvider(String provider) =>
      provider.trim().toUpperCase().contains('PAYTM');

  static String resolveVerdictLabel(DashboardDataModel d) {
    if (d.isStale) {
      return 'STALE CACHE (NO TRADE)';
    }
    final p = d.provider.trim().toUpperCase();
    if (d.fallbackUsed) {
      if (p.contains('YAHOO') || p.contains('YFINANCE')) {
        return 'YAHOO FALLBACK ONLY';
      }
      if (p.isNotEmpty && p != 'UNKNOWN') {
        return '${d.provider.trim().toUpperCase()} FALLBACK';
      }
      return 'FALLBACK FEED ONLY';
    }
    if (isPaytmProvider(d.provider) && !d.paytmAuthenticated) {
      return 'PAYTM UNAUTHENTICATED';
    }
    if (p.isEmpty || p == 'UNKNOWN') {
      return 'PROVIDER UNKNOWN';
    }
    if (d.marketStatus.toUpperCase() != 'OPEN') {
      return 'MARKET ${d.marketStatus.toUpperCase()}';
    }
    if (d.providerHealth.toUpperCase() == 'DEGRADED') {
      return 'PROVIDER DEGRADED';
    }
    return 'QUALITY: ${d.marketQuality}';
  }

  static Color resolveVerdictColor(DashboardDataModel d) {
    final p = d.provider.trim().toUpperCase();
    final paytmUnauth = isPaytmProvider(d.provider) && !d.paytmAuthenticated;
    if (d.isStale ||
        d.fallbackUsed ||
        paytmUnauth ||
        p.isEmpty ||
        p == 'UNKNOWN' ||
        d.marketStatus.toUpperCase() != 'OPEN' ||
        d.providerHealth.toUpperCase() == 'DEGRADED') {
      return Colors.amberAccent;
    }
    return AppDesignSystem.success;
  }

  @override
  State<DashboardScreen> createState() => _DashboardScreenState();
}

class _DashboardScreenState extends State<DashboardScreen> {
  final DashboardRepository _repository = DashboardRepository();
  DashboardDataModel? _data;
  bool _isLoading = false;
  String? _error;
  Timer? _autoRefreshTimer;

  @override
  void initState() {
    super.initState();
    _fetchDashboard();
    _autoRefreshTimer = Timer.periodic(const Duration(seconds: 30), (_) {
      if (mounted) _fetchDashboard(silent: true);
    });
  }

  @override
  void dispose() {
    _autoRefreshTimer?.cancel();
    super.dispose();
  }

  Future<void> _fetchDashboard({bool silent = false}) async {
    if (!silent) {
      setState(() {
        _isLoading = true;
        _error = null;
      });
    }

    try {
      final data = await _repository.getDashboardData();
      if (!mounted) return;
      setState(() {
        _data = data;
        _error = null;
        _isLoading = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _error = e.toString();
        _isLoading = false;
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colors = theme.colorScheme;

    return Scaffold(
      appBar: AppBar(
        centerTitle: false,
        title: Row(
          children: [
            Text(
              'Rahuul Radar',
              style: TextStyle(
                color: colors.onSurface,
                fontWeight: FontWeight.w600,
                fontSize: 18,
              ),
            ),
            const SizedBox(width: 8),
            _buildStatusDot(context),
          ],
        ),
        actions: [
          IconButton(
            tooltip: 'AI Sentinel',
            icon: Icon(
              Icons.psychology_alt_outlined,
              color: colors.onSurface.withValues(alpha: 0.75),
            ),
            onPressed: () => Navigator.push(
              context,
              MaterialPageRoute(builder: (_) => const AiSentinelScreen()),
            ),
          ),
          IconButton(
            tooltip: 'AI News',
            icon: Icon(
              Icons.newspaper_outlined,
              color: colors.onSurface.withValues(alpha: 0.75),
            ),
            onPressed: () => Navigator.push(
              context,
              MaterialPageRoute(builder: (_) => const AiNewsScreen()),
            ),
          ),
          IconButton(
            icon: Icon(
              Icons.notifications_none_outlined,
              color: colors.onSurface.withValues(alpha: 0.75),
            ),
            onPressed: () => Navigator.push(
              context,
              MaterialPageRoute(builder: (_) => const NotificationScreen()),
            ),
          ),
          IconButton(
            icon: Icon(
              Icons.person_outline,
              color: colors.onSurface.withValues(alpha: 0.75),
            ),
            onPressed: () => Navigator.push(
              context,
              MaterialPageRoute(builder: (_) => const UserProfileScreen()),
            ),
          ),
        ],
      ),
      body: Column(
        children: [
          if (_isLoading && _data != null)
            LinearProgressIndicator(
              minHeight: 2,
              color: colors.primary,
              backgroundColor: colors.surface,
            ),
          Expanded(child: _buildBody(context)),
        ],
      ),
    );
  }

  Widget _buildStatusDot(BuildContext context) {
    final d = _data;
    final bool online = d?.isOnline ?? false;
    final Color dotColor = online
        ? const Color(0xFF10B981)
        : const Color(0xFFF59E0B);

    return Container(
      width: 8,
      height: 8,
      decoration: BoxDecoration(color: dotColor, shape: BoxShape.circle),
    );
  }

  Widget _buildBody(BuildContext context) {
    final colors = Theme.of(context).colorScheme;

    if (_isLoading && _data == null) {
      return Center(
        child: Column(
          mainAxisAlignment: MainAxisAlignment.center,
          children: [
            CircularProgressIndicator(color: colors.primary),
            const SizedBox(height: 14),
            Text(
              'Loading market overview...',
              style: TextStyle(
                color: colors.onSurface.withValues(alpha: 0.6),
                fontSize: 13,
              ),
            ),
          ],
        ),
      );
    }

    if (_error != null && _data == null) {
      return Center(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: Column(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              Icon(
                Icons.cloud_off_outlined,
                color: colors.onSurface.withValues(alpha: 0.5),
                size: 48,
              ),
              const SizedBox(height: 12),
              Text(
                'Unable to reach server',
                style: TextStyle(
                  color: colors.onSurface,
                  fontWeight: FontWeight.w600,
                  fontSize: 16,
                ),
              ),
              const SizedBox(height: 6),
              Text(
                _error!,
                style: TextStyle(
                  color: colors.onSurface.withValues(alpha: 0.6),
                  fontSize: 12,
                ),
                textAlign: TextAlign.center,
                maxLines: 3,
                overflow: TextOverflow.ellipsis,
              ),
              const SizedBox(height: 16),
              FilledButton.icon(
                onPressed: _fetchDashboard,
                icon: const Icon(Icons.refresh, size: 18),
                label: const Text('Retry'),
              ),
            ],
          ),
        ),
      );
    }

    final d = _data!;

    return RefreshIndicator(
      onRefresh: () => _fetchDashboard(),
      color: colors.primary,
      child: ListView(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.fromLTRB(16, 12, 16, 24),
        children: [
          if (_error != null)
            _buildNoticeBanner(
              context,
              color: colors.error,
              text:
                  'Refresh failed — showing cached data from ${d.lastScanTime} (${d.cacheAgeDisplay}).',
            ),
          if (d.isStale ||
              d.fallbackUsed ||
              (DashboardScreen.isPaytmProvider(d.provider) &&
                  !d.paytmAuthenticated))
            _buildNoticeBanner(
              context,
              color: const Color(0xFFD97706),
              text:
                  '${d.isStale ? "Stale cache (${d.cacheAgeDisplay})" : "Scan: ${d.lastScanTime}"} • ${d.provider} • Market: ${d.marketStatus}',
            ),
          _buildMarketStatusCard(context, d),
          const SizedBox(height: 14),
          _buildAccountCard(context, d),
          const SizedBox(height: 14),
          _buildTopSignalsCard(context, d),
        ],
      ),
    );
  }

  Widget _buildNoticeBanner(
    BuildContext context, {
    required Color color,
    required String text,
  }) {
    return Container(
      width: double.infinity,
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.10),
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: color.withValues(alpha: 0.35)),
      ),
      child: Text(
        text,
        style: TextStyle(
          color: color,
          fontSize: 12,
          fontWeight: FontWeight.w500,
        ),
      ),
    );
  }

  Widget _cardContainer(BuildContext context, {required Widget child}) {
    final theme = Theme.of(context);
    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: theme.colorScheme.surface,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: theme.dividerColor),
      ),
      child: child,
    );
  }

  Widget _buildMarketStatusCard(BuildContext context, DashboardDataModel d) {
    final colors = Theme.of(context).colorScheme;
    final isMarketOpen = d.marketStatus.toUpperCase() == 'OPEN';
    final statusColor = isMarketOpen
        ? const Color(0xFF10B981)
        : colors.onSurface.withValues(alpha: 0.65);
    final verdictLabel = DashboardScreen.resolveVerdictLabel(d);
    final verdictColor = DashboardScreen.resolveVerdictColor(d);

    return _cardContainer(
      context,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Text(
                'MARKET STATUS',
                style: TextStyle(
                  color: colors.onSurface.withValues(alpha: 0.55),
                  fontSize: 11,
                  fontWeight: FontWeight.w600,
                  letterSpacing: 0.8,
                ),
              ),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                decoration: BoxDecoration(
                  color: statusColor.withValues(alpha: 0.12),
                  borderRadius: BorderRadius.circular(6),
                ),
                child: Text(
                  d.marketStatus.toUpperCase(),
                  style: TextStyle(
                    color: statusColor,
                    fontSize: 11,
                    fontWeight: FontWeight.w600,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 12),
          Row(
            children: [
              Expanded(
                child: _statBlock(
                  context,
                  label: 'Feed Quality',
                  value: verdictLabel,
                  valueColor: Theme.of(context).brightness == Brightness.light &&
                          verdictColor == Colors.amberAccent
                      ? const Color(0xFFD97706)
                      : verdictColor,
                ),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: _statBlock(
                  context,
                  label: 'Last Scan',
                  value: d.lastScanTime,
                ),
              ),
            ],
          ),
          const SizedBox(height: 12),
          Divider(height: 1, color: Theme.of(context).dividerColor),
          const SizedBox(height: 12),
          Row(
            children: [
              Expanded(
                child: _statBlock(
                  context,
                  label: 'Symbols Scanned',
                  value: '${d.totalScanned}',
                ),
              ),
              Expanded(
                child: _statBlock(
                  context,
                  label: 'Qualified Signals',
                  value: '${d.qualifiedSignals}',
                  valueColor: colors.primary,
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _buildAccountCard(BuildContext context, DashboardDataModel d) {
    final colors = Theme.of(context).colorScheme;
    final bool isBrokerAuth = d.paytmAuthenticated;
    final Color authColor = isBrokerAuth
        ? const Color(0xFF10B981)
        : const Color(0xFFD97706);

    return _cardContainer(
      context,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Text(
                'ACCOUNT & PORTFOLIO',
                style: TextStyle(
                  color: colors.onSurface.withValues(alpha: 0.55),
                  fontSize: 11,
                  fontWeight: FontWeight.w600,
                  letterSpacing: 0.8,
                ),
              ),
              TextButton(
                onPressed: () => widget.onNavigate(3), // Portfolio tab
                style: TextButton.styleFrom(
                  padding: EdgeInsets.zero,
                  minimumSize: const Size(0, 28),
                  tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                ),
                child: const Text(
                  'Open Portfolio',
                  style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600),
                ),
              ),
            ],
          ),
          const SizedBox(height: 10),
          Row(
            children: [
              Expanded(
                child: _statBlock(
                  context,
                  label: 'Broker Funds (Paytm)',
                  value: d.actualBrokerFundsLabel,
                ),
              ),
              const SizedBox(width: 12),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
                decoration: BoxDecoration(
                  color: authColor.withValues(alpha: 0.12),
                  borderRadius: BorderRadius.circular(6),
                ),
                child: Text(
                  isBrokerAuth ? 'Paytm Connected' : 'Paytm Disconnected',
                  style: TextStyle(
                    color: authColor,
                    fontSize: 11,
                    fontWeight: FontWeight.w600,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 12),
          Divider(height: 1, color: Theme.of(context).dividerColor),
          const SizedBox(height: 12),
          Row(
            children: [
              Expanded(
                child: _statBlock(
                  context,
                  label: 'Paper Equity',
                  value: d.paperEquityLabel,
                ),
              ),
              Expanded(
                child: _statBlock(
                  context,
                  label: 'Paper P&L',
                  value: d.paperPnlLabel,
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _buildTopSignalsCard(BuildContext context, DashboardDataModel d) {
    final colors = Theme.of(context).colorScheme;
    final List<ScanResultModel> signals = d.qualifiedResults.isNotEmpty
        ? d.qualifiedResults.take(5).toList()
        : (d.topPick != null ? [d.topPick!] : <ScanResultModel>[]);

    return _cardContainer(
      context,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Text(
                'TOP SIGNALS',
                style: TextStyle(
                  color: colors.onSurface.withValues(alpha: 0.55),
                  fontSize: 11,
                  fontWeight: FontWeight.w600,
                  letterSpacing: 0.8,
                ),
              ),
              TextButton(
                onPressed: () => widget.onNavigate(1), // Scanner tab
                style: TextButton.styleFrom(
                  padding: EdgeInsets.zero,
                  minimumSize: const Size(0, 28),
                  tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                ),
                child: const Text(
                  'View All',
                  style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600),
                ),
              ),
            ],
          ),
          const SizedBox(height: 8),
          if (signals.isEmpty)
            Padding(
              padding: const EdgeInsets.symmetric(vertical: 16),
              child: Center(
                child: Text(
                  'No qualified signals in current scan',
                  style: TextStyle(
                    color: colors.onSurface.withValues(alpha: 0.55),
                    fontSize: 13,
                  ),
                ),
              ),
            )
          else
            Column(
              children: [
                for (int i = 0; i < signals.length; i++) ...[
                  if (i > 0)
                    Divider(height: 1, color: Theme.of(context).dividerColor),
                  _buildSignalRow(context, signals[i]),
                ],
              ],
            ),
        ],
      ),
    );
  }

  Widget _buildSignalRow(BuildContext context, ScanResultModel item) {
    final colors = Theme.of(context).colorScheme;
    final signal = (item.signal ?? 'WATCH').toUpperCase();
    final Color signalColor = signal.contains('BUY')
        ? const Color(0xFF10B981)
        : signal.contains('SELL')
            ? const Color(0xFFEF4444)
            : const Color(0xFFD97706);

    final String priceText =
        item.price != null ? '₹${item.price!.toStringAsFixed(2)}' : '--';
    final String targetText =
        item.target1 != null ? 'T1 ₹${item.target1!.toStringAsFixed(2)}' : 'T1 --';
    final String slText =
        item.stopLoss != null ? 'SL ₹${item.stopLoss!.toStringAsFixed(2)}' : 'SL --';

    return InkWell(
      onTap: () => Navigator.push(
        context,
        MaterialPageRoute(
          builder: (_) => StockDetailScreen(
            result: item,
            ohlcvLoader: StockOhlcvRepository().fetchOhlcv,
            watchlistStatusLoader: WatchlistRepository().isWatchlisted,
            watchlistToggleHandler: WatchlistRepository().toggleSymbol,
            priceAlertRepo: PriceAlertRepository(),
            stockNewsLoader: StockNewsRepository().fetchStockNews,
            enableShare: true,
          ),
        ),
      ),
      child: Padding(
        padding: const EdgeInsets.symmetric(vertical: 11),
        child: Row(
          children: [
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      Text(
                        item.symbol,
                        style: TextStyle(
                          color: colors.onSurface,
                          fontWeight: FontWeight.w600,
                          fontSize: 14,
                        ),
                      ),
                      const SizedBox(width: 8),
                      Container(
                        padding: const EdgeInsets.symmetric(
                          horizontal: 6,
                          vertical: 2,
                        ),
                        decoration: BoxDecoration(
                          color: signalColor.withValues(alpha: 0.12),
                          borderRadius: BorderRadius.circular(4),
                        ),
                        child: Text(
                          signal,
                          style: TextStyle(
                            color: signalColor,
                            fontSize: 10,
                            fontWeight: FontWeight.w600,
                          ),
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 4),
                  Text(
                    '$targetText  •  $slText',
                    style: TextStyle(
                      color: colors.onSurface.withValues(alpha: 0.6),
                      fontSize: 12,
                    ),
                  ),
                ],
              ),
            ),
            Column(
              crossAxisAlignment: CrossAxisAlignment.end,
              children: [
                Text(
                  priceText,
                  style: TextStyle(
                    color: colors.onSurface,
                    fontWeight: FontWeight.w600,
                    fontSize: 14,
                  ),
                ),
                if (item.score != null)
                  Text(
                    'Score ${item.score!.toStringAsFixed(0)}',
                    style: TextStyle(
                      color: colors.onSurface.withValues(alpha: 0.55),
                      fontSize: 11,
                    ),
                  ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  Widget _statBlock(
    BuildContext context, {
    required String label,
    required String value,
    Color? valueColor,
  }) {
    final colors = Theme.of(context).colorScheme;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          label,
          style: TextStyle(
            color: colors.onSurface.withValues(alpha: 0.55),
            fontSize: 11,
          ),
        ),
        const SizedBox(height: 3),
        Text(
          value,
          style: TextStyle(
            color: valueColor ?? colors.onSurface,
            fontSize: 14,
            fontWeight: FontWeight.w600,
          ),
          maxLines: 1,
          overflow: TextOverflow.ellipsis,
        ),
      ],
    );
  }
}
